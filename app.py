import csv
import io
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from random import SystemRandom
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
MATERIALS = json.loads((ROOT / "materials.json").read_text(encoding="utf-8"))
WOZ = json.loads((ROOT / "woz_scripts.json").read_text(encoding="utf-8"))
DB = Path(os.environ.get("DB_PATH", ROOT / "experiment_logs.db"))
DB.parent.mkdir(parents=True, exist_ok=True)

MATERIAL_IDS = ["1", "2", "3", "4"]
BLOCK_LABELS = {"pre_test": "前测", "mid_test_1": "中测1", "mid_test_2": "中测2", "post_test": "后测"}
STAGE_LABELS = {"L1": "01 感知", "L2": "02 理解", "L3": "03 预测", "L4": "04 整合"}
BLOCKS = tuple(BLOCK_LABELS)
STAGES = tuple(STAGE_LABELS)
TOTAL_STEPS = len(BLOCKS) * len(STAGES)
AI_STAGES = {"G1": "L1", "G2": "L2", "G3": "L3"}
STAGE_FIELDS = {
    "L1": {"observationArea": "观察区域", "visibleFeatures": "可见特征", "interfaceEvidence": "界面证据"},
    "L2": {"interfaceCues": "界面线索", "problemDefinition": "问题定义",
           "possibleCauses": "可能原因", "evaluationEvidence": "评价依据"},
    "L3": {"possibleUserBehavior": "可能的用户行为", "immediateConsequences": "直接后果",
           "potentialConsequences": "潜在后果", "severityAssessment": "严重程度评估"},
    "L4": {"mainUsabilityProblems": "核心可用性问题", "overallEvaluation": "综合评价",
           "improvementSuggestions": "改进建议"},
}
EXPORT_LABELS = {
    "participant_id": "被试编号",
    "group": "实验组",
    "block": "实验环节",
    "trial_order": "题目顺序",
    "material_id": "材料编号",
    "stage": "评价阶段",
    "pre_ai_draft": "初稿作答",
    "post_ai_final": "终稿作答",
    "woz_script_ids": "提示词编号",
    "woz_texts": "提示词内容",
    "pre_saved_at": "初稿保存时间",
    "final_saved_at": "终稿保存时间",
}


def connect():
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


with closing(connect()) as db:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS experiment_sessions (
            participant_id TEXT PRIMARY KEY,
            group_id TEXT NOT NULL,
            material_order TEXT NOT NULL,
            step INTEGER NOT NULL DEFAULT 0,
            revision INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS experiment_answers (
            participant_id TEXT NOT NULL REFERENCES experiment_sessions(participant_id),
            step INTEGER NOT NULL,
            draft TEXT NOT NULL DEFAULT '{}',
            pre_ai_draft TEXT,
            post_ai_final TEXT,
            pre_saved_at TEXT,
            final_saved_at TEXT,
            PRIMARY KEY (participant_id, step)
        );
        CREATE TABLE IF NOT EXISTS experiment_hints (
            id INTEGER PRIMARY KEY,
            participant_id TEXT NOT NULL,
            step INTEGER NOT NULL,
            request_id TEXT NOT NULL,
            script_id TEXT NOT NULL,
            response_text TEXT NOT NULL,
            UNIQUE (participant_id, request_id),
            FOREIGN KEY (participant_id, step) REFERENCES experiment_answers(participant_id, step)
        );
    """)
    with db:
        db.execute("BEGIN IMMEDIATE")
        columns = {column["name"] for column in db.execute("PRAGMA table_info(experiment_sessions)")}
        if "pid" not in columns:
            # Keep the existing keys referenced by answers and hints.
            db.execute("ALTER TABLE experiment_sessions ADD COLUMN pid TEXT")
            db.execute("UPDATE experiment_sessions SET pid = participant_id")
        db.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS experiment_sessions_pid_group
            ON experiment_sessions(pid, group_id)
        """)

app = FastAPI(title="界面评价实验室")
subscribers: dict[WebSocket, str | None] = {}


Group = Literal["G0", "G1", "G2", "G3"]


class StartRequest(BaseModel):
    pid: str = Field(min_length=1, max_length=64)
    group: Group
    session_id: str | None = None


class StageRequest(BaseModel):
    step: int = Field(ge=0, lt=TOTAL_STEPS)
    fields: dict[str, str]


class DraftRequest(StageRequest):
    pre_submitted: bool


class HintRequest(BaseModel):
    step: int = Field(ge=0, lt=TOTAL_STEPS)
    script_id: str
    request_id: str = Field(min_length=1, max_length=80)


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def session_row(db, pid, group, expected_session=None):
    rows = db.execute(
        "SELECT * FROM experiment_sessions WHERE pid = ? AND (? IS NULL OR group_id = ?)",
        (pid, group, group),
    ).fetchall()
    if expected_session is not None:
        for row in rows:
            if row["participant_id"] == expected_session:
                return row
        raise HTTPException(410, "该实验场次已重置，请重新启动")
    if not rows:
        raise HTTPException(404, "未找到该被试的实验")
    if len(rows) > 1:
        raise HTTPException(409, "请指定要查看的实验组")
    return rows[0]


def stage_position(step, order):
    trial, stage_index = divmod(step, len(STAGES))
    return BLOCKS[trial], trial + 1, order[trial], STAGES[stage_index]


def allows_ai(group, block, stage):
    return block in ("mid_test_1", "mid_test_2") and AI_STAGES.get(group) == stage


def answer_row(db, pid, step):
    return db.execute(
        "SELECT * FROM experiment_answers WHERE participant_id = ? AND step = ?", (pid, step),
    ).fetchone()


def hints_for(db, pid, step):
    return [dict(row) for row in db.execute(
        """SELECT id, script_id, response_text FROM experiment_hints
           WHERE participant_id = ? AND step = ? ORDER BY id""", (pid, step),
    )]


def session_state(db, row):
    session_id, step = row["participant_id"], row["step"]
    order = json.loads(row["material_order"])
    complete = step == TOTAL_STEPS
    block, trial_order, material_id, stage = stage_position(min(step, TOTAL_STEPS - 1), order)
    answer = answer_row(db, session_id, step)
    state = {
        "pid": row["pid"], "session_id": session_id, "group": row["group_id"],
        "block": block, "trial_order": trial_order,
        "material_id": material_id, "stage": None if complete else stage, "step": step,
        "revision": row["revision"], "completed": complete,
        "ai_enabled": not complete and allows_ai(row["group_id"], block, stage),
        "fields": json.loads(answer["draft"]) if answer else {},
        "pre_ai_draft": json.loads(answer["pre_ai_draft"]) if answer and answer["pre_saved_at"] else None,
        "pre_saved_at": answer["pre_saved_at"] if answer else None,
        "hints": hints_for(db, session_id, step) if answer else [],
    }
    return state


def participant_state(db, row, state):
    previous = {}
    if not state["completed"]:
        start = (state["trial_order"] - 1) * len(STAGES)
        for answer in db.execute(
            """SELECT step, post_ai_final FROM experiment_answers
               WHERE participant_id = ? AND step >= ? AND step < ? AND final_saved_at IS NOT NULL
               ORDER BY step""",
            (state["session_id"], start, state["step"]),
        ):
            previous[STAGES[answer["step"] - start]] = json.loads(answer["post_ai_final"])
    return {**state, "material_order": json.loads(row["material_order"]), "previous": previous}


async def publish(state, participant=None):
    for socket, session_id in list(subscribers.items()):
        update = state if session_id is None else participant if session_id == state["session_id"] else None
        if update is None:
            continue
        try:
            await socket.send_json({"event": "subject_update", "subject": update})
        except (RuntimeError, OSError, WebSocketDisconnect):
            subscribers.pop(socket, None)


def advance_revision(db, pid, step_increment=0):
    db.execute(
        "UPDATE experiment_sessions SET revision = revision + 1, step = step + ? WHERE participant_id = ?",
        (step_increment, pid),
    )


def save_fields(db, row, request, action):
    session_id = row["participant_id"]
    existing = answer_row(db, session_id, request.step)
    fields = {key: request.fields[key] for key in STAGE_FIELDS[STAGES[request.step % len(STAGES)]]
              if key in request.fields}
    encoded = json.dumps(fields, ensure_ascii=False)
    saved_column = {"pre": "pre_ai_draft", "final": "post_ai_final"}.get(action)
    if saved_column and existing and existing[saved_column] == encoded:
        return row, False
    if request.step != row["step"]:
        raise HTTPException(409, "实验已进入其他阶段，请刷新后继续")
    block, _, _, stage = stage_position(request.step, json.loads(row["material_order"]))
    ai_enabled = allows_ai(row["group_id"], block, stage)
    pre_submitted = bool(existing and existing["pre_saved_at"])
    if action == "draft":
        if request.pre_submitted != pre_submitted:
            raise HTTPException(409, "当前阶段的初稿状态已更新")
        if ai_enabled and pre_submitted and not hints_for(db, session_id, request.step):
            raise HTTPException(409, "请等待 AI 提示")
        if existing and existing["draft"] == encoded:
            return row, False
    else:
        if not any(value.strip() for value in fields.values()):
            raise HTTPException(422, "请先填写当前阶段的评价内容")
        if action == "pre" and (not ai_enabled or pre_submitted):
            raise HTTPException(409, "当前阶段无法再次提交初稿")
        if action == "final" and ai_enabled and (
            not pre_submitted or not hints_for(db, session_id, request.step)
        ):
            raise HTTPException(409, "请先提交初稿并等待 AI 提示")

    db.execute(
        """INSERT INTO experiment_answers(participant_id, step, draft) VALUES (?, ?, ?)
           ON CONFLICT(participant_id, step) DO UPDATE SET draft = excluded.draft""",
        (session_id, request.step, encoded),
    )
    if action == "pre":
        db.execute(
            """UPDATE experiment_answers SET pre_ai_draft = ?, pre_saved_at = ?
               WHERE participant_id = ? AND step = ?""",
            (encoded, timestamp(), session_id, request.step),
        )
    if action == "final":
        db.execute(
            """UPDATE experiment_answers SET post_ai_final = ?, final_saved_at = ?
               WHERE participant_id = ? AND step = ?""",
            (encoded, timestamp(), session_id, request.step),
        )
    advance_revision(db, session_id, step_increment=int(action == "final"))
    return session_row(db, row["pid"], row["group_id"]), True


async def update_fields(pid, group, session_id, request, action):
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = session_row(db, pid, group, session_id)
        row, changed = save_fields(db, row, request, action)
        state = session_state(db, row)
        participant = participant_state(db, row, state)
    if changed:
        await publish(state, participant if action != "draft" else None)
    return participant


@app.get("/api/materials")
def materials():
    return MATERIALS


@app.get("/api/woz")
def scripts():
    return WOZ


@app.post("/api/sessions")
async def start_session(request: StartRequest):
    pid = request.pid.strip()
    if not pid or any(not (char.isalnum() or char in "-_") for char in pid):
        raise HTTPException(422, "被试编号只能包含字母、数字、短横线或下划线")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT * FROM experiment_sessions WHERE pid = ? AND group_id = ?", (pid, request.group),
        ).fetchone()
        if request.session_id is not None and (
            row is None or row["participant_id"] != request.session_id
        ):
            raise HTTPException(410, "该实验场次已重置，请重新启动")
        if row is None:
            order = SystemRandom().sample(MATERIAL_IDS, len(MATERIAL_IDS))
            db.execute(
                """INSERT INTO experiment_sessions(participant_id, pid, group_id, material_order)
                   VALUES (?, ?, ?, ?)""",
                (f"session:{uuid4().hex}", pid, request.group, json.dumps(order)),
            )
            row = session_row(db, pid, request.group)
        state = session_state(db, row)
        participant = participant_state(db, row, state)
    await publish(state)
    return participant


@app.delete("/api/sessions")
async def reset_sessions():
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        session_ids = [row["participant_id"] for row in db.execute("SELECT participant_id FROM experiment_sessions")]
        db.execute("DELETE FROM experiment_hints")
        db.execute("DELETE FROM experiment_answers")
        db.execute("DELETE FROM experiment_sessions")
    reset = {"event": "experiment_reset", "session_ids": session_ids}
    expired = set(session_ids)
    for socket, session_id in list(subscribers.items()):
        if session_id is not None and session_id not in expired:
            continue
        try:
            await socket.send_json(reset)
        except (RuntimeError, OSError, WebSocketDisconnect):
            subscribers.pop(socket, None)
    return reset


@app.get("/api/sessions/{pid}")
def get_session(pid: str, group: Group | None = None, session_id: str | None = None):
    with closing(connect()) as db:
        db.execute("BEGIN")
        row = session_row(db, pid, group, session_id)
        return participant_state(db, row, session_state(db, row))


@app.put("/api/sessions/{pid}/draft")
async def draft(pid: str, request: DraftRequest, group: Group | None = None, session_id: str | None = None):
    return await update_fields(pid, group, session_id, request, "draft")


@app.post("/api/sessions/{pid}/pre-ai")
async def pre_ai(pid: str, request: StageRequest, group: Group | None = None, session_id: str | None = None):
    return await update_fields(pid, group, session_id, request, "pre")


@app.post("/api/sessions/{pid}/final")
async def final(pid: str, request: StageRequest, group: Group | None = None, session_id: str | None = None):
    return await update_fields(pid, group, session_id, request, "final")


@app.post("/api/sessions/{pid}/woz")
async def send_hint(pid: str, request: HintRequest, group: Group | None = None, session_id: str | None = None):
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = session_row(db, pid, group, session_id)
        session_id = row["participant_id"]
        state = session_state(db, row)
        existing = db.execute(
            "SELECT step, script_id FROM experiment_hints WHERE participant_id = ? AND request_id = ?",
            (session_id, request.request_id),
        ).fetchone()
        if existing and (existing["step"], existing["script_id"]) == (request.step, request.script_id):
            return state
        if request.step != row["step"] or not state["ai_enabled"] or not state["pre_saved_at"]:
            raise HTTPException(409, "仅在该组开放 AI 的中测阶段提交初稿后才能发送 WoZ 提示")
        eligible = [script for script in WOZ["scripts"]
                    if script.get("is_active", True) and str(script["material_id"]) == state["material_id"]
                    and script["stage"] == state["stage"] and script["group"] == state["group"]]
        eligible += WOZ["fallback_scripts"]
        script = next((item for item in eligible if item["script_id"] == request.script_id), None)
        if script is None:
            raise HTTPException(422, "当前阶段不可使用该话术")
        if existing:
            raise HTTPException(409, "该发送请求已用于另一条提示")
        db.execute(
            """INSERT INTO experiment_hints(participant_id, step, request_id, script_id, response_text)
               VALUES (?, ?, ?, ?, ?)""",
            (session_id, request.step, request.request_id, script["script_id"], script["response_text"]),
        )
        advance_revision(db, session_id)
        row = session_row(db, pid, row["group_id"])
        state = session_state(db, row)
        participant = participant_state(db, row, state)
    await publish(state, participant)
    return state


@app.websocket("/ws")
async def websocket(socket: WebSocket):
    pid = socket.query_params.get("pid")
    group = socket.query_params.get("group")
    session_id = None
    await socket.accept()
    try:
        with closing(connect()) as db:
            if pid is None:
                rows = db.execute("SELECT * FROM experiment_sessions ORDER BY pid, group_id").fetchall()
                welcome = {"event": "welcome", "scripts": WOZ,
                           "subjects": [session_state(db, row) for row in rows]}
            else:
                row = session_row(db, pid, group, socket.query_params.get("session_id"))
                session_id = row["participant_id"]
                welcome = {"event": "welcome", "subject": participant_state(db, row, session_state(db, row))}
        subscribers[socket] = session_id
        await socket.send_json(welcome)
        while True:
            await socket.receive_text()
    except HTTPException as error:
        if pid is not None and error.status_code in (404, 410):
            await socket.send_json({"event": "session_expired"})
        await socket.close(code=1008)
    except WebSocketDisconnect:
        pass
    finally:
        subscribers.pop(socket, None)


def export_answers(raw, stage):
    if raw is None:
        return None
    labels = STAGE_FIELDS[stage]
    return {labels.get(key, key): value for key, value in json.loads(raw).items()}


def export_rows(pid, group, session_id):
    rows = []
    with closing(connect()) as db:
        db.execute("BEGIN")
        records = db.execute(
            """SELECT a.*, s.pid, s.group_id, s.material_order
               FROM experiment_answers a JOIN experiment_sessions s USING (participant_id)
               WHERE (a.pre_saved_at IS NOT NULL OR a.final_saved_at IS NOT NULL)
                 AND (? IS NULL OR s.pid = ?) AND (? IS NULL OR s.group_id = ?)
                 AND (? IS NULL OR a.participant_id = ?)
               ORDER BY s.pid, s.group_id, a.step""",
            (pid, pid, group, group, session_id, session_id),
        )
        for record in records:
            session_id, step = record["participant_id"], record["step"]
            block, trial_order, material_id, stage = stage_position(step, json.loads(record["material_order"]))
            hints = hints_for(db, session_id, step)
            pre_answers = export_answers(record["pre_ai_draft"], stage)
            final_answers = export_answers(record["post_ai_final"], stage)
            if pre_answers is not None and final_answers is not None:
                # An untouched input may be absent from one snapshot and empty in the other.
                same_answers = all(
                    pre_answers.get(key, "") == final_answers.get(key, "")
                    for key in pre_answers.keys() | final_answers.keys()
                )
                if same_answers:
                    final_answers = None
            row = {
                "participant_id": record["pid"], "group": record["group_id"], "block": BLOCK_LABELS[block],
                "trial_order": trial_order, "material_id": material_id, "stage": STAGE_LABELS[stage],
                "pre_ai_draft": pre_answers,
                "post_ai_final": final_answers,
                "woz_script_ids": [hint["script_id"] for hint in hints],
                "woz_texts": [hint["response_text"] for hint in hints],
                "pre_saved_at": record["pre_saved_at"], "final_saved_at": record["final_saved_at"],
            }
            rows.append({label: row[key] for key, label in EXPORT_LABELS.items()})
    return rows


@app.get("/api/logs.json")
def logs_json(pid: str | None = None, group: Group | None = None, session_id: str | None = None):
    return JSONResponse(export_rows(pid, group, session_id), headers={
        "Content-Disposition": "attachment; filename=experiment_data.json",
    })


@app.get("/api/logs.csv")
def logs_csv(pid: str | None = None, group: Group | None = None, session_id: str | None = None):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=EXPORT_LABELS.values())
    writer.writeheader()
    for row in export_rows(pid, group, session_id):
        writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict))
                         else value for key, value in row.items()})
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": "attachment; filename=experiment_data.csv",
    })


@app.get("/")
@app.get("/index.html", include_in_schema=False)
def index():
    return FileResponse(ROOT / "index.html")


@app.get("/wizard")
@app.get("/wizard.html", include_in_schema=False)
def wizard():
    return FileResponse(ROOT / "wizard.html")


app.mount("/images", StaticFiles(directory=ROOT / "images"), name="images")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
