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
WOZ_BY_ID = {script["script_id"]: script for script in WOZ["scripts"]}
DB = Path(os.environ.get("DB_PATH", ROOT / "experiment_logs.db"))
DB.parent.mkdir(parents=True, exist_ok=True)

MATERIAL_IDS = ["1", "2", "3", "4"]
BLOCK_LABELS = {"pre_test": "前测", "mid_test": "中测", "mid_test_1": "中测1", "mid_test_2": "中测2", "post_test": "后测"}
STAGE_LABELS = {"L1": "01 感知", "L2": "02 理解", "L3": "03 预测", "L4": "04 综合回顾与补充"}
BLOCKS = ("pre_test", "mid_test_1", "mid_test_2", "post_test")
CURRENT_BLOCKS = ("pre_test", "mid_test", "post_test")
BLOCKS_BY_TRIAL_COUNT = {1: ("mid_test_1",), len(CURRENT_BLOCKS): CURRENT_BLOCKS, len(BLOCKS): BLOCKS}
STAGES = tuple(STAGE_LABELS)
TOTAL_STEPS = len(BLOCKS) * len(STAGES)
AI_STAGES = {"G1": "L1", "G2": "L2", "G3": "L3"}
AI_QUESTION_TEXT = "请帮助我学习ui评价相关内容并检查截图中是否还有遗漏的元素或可见特征。"
AI_QUESTIONS = {
    stage: [{"id": f"{stage}-method", "text": AI_QUESTION_TEXT}]
    for stage in ("L1", "L2", "L3")
}
STAGE_FIELDS = {
    "L1": {"observationArea": "观察区域", "visibleFeatures": "可见特征", "interfaceEvidence": "界面证据"},
    "L2": {"interfaceCues": "界面线索", "problemDefinition": "问题定义",
           "possibleCauses": "可能原因", "evaluationEvidence": "评价依据"},
    "L3": {"possibleUserBehavior": "可能的用户行为", "immediateConsequences": "直接后果",
           "potentialConsequences": "潜在后果", "severityAssessment": "严重程度评估"},
    "L4": {"mainUsabilityProblems": "核心可用性问题", "overallEvaluation": "综合评价",
           "improvementSuggestions": "改进建议", "reviewChoice": "回顾选择", "reviewSupplement": "自主补充与修正"},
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
    "ai_questions": "被试询问内容",
    "ai_question_times": "询问发送时间",
    "ai_question_status": "询问回复状态",
    "intro_completed_at": "前测前说明或学习完成时间",
    "eligible_script_ids": "已满足资格的提示IDs",
    "woz_count": "实发提示数量",
    "operator_id": "主试ID",
    "withheld_reason": "未发原因",
    "qualification_saved_at": "资格核对保存时间",
    "draft_to_final_seconds": "初稿到终稿耗时（秒）",
    "final_status": "终稿状态",
    "pre_saved_at": "初稿保存时间",
    "final_saved_at": "终稿保存时间",
    "review_no_supplement": "主动选择无需补充",
    "review_started_at": "回顾开始时间",
    "review_submitted_at": "回顾提交时间",
    "review_duration_seconds": "回顾作答时长（秒）",
    "evaluation_report": "最终评价报告",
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
        CREATE TABLE IF NOT EXISTS experiment_ai_requests (
            id INTEGER PRIMARY KEY,
            participant_id TEXT NOT NULL,
            step INTEGER NOT NULL,
            request_id TEXT NOT NULL,
            question_id TEXT NOT NULL,
            question_text TEXT NOT NULL,
            sent_at TEXT NOT NULL,
            UNIQUE (participant_id, request_id),
            FOREIGN KEY (participant_id, step) REFERENCES experiment_answers(participant_id, step)
        );
        CREATE TABLE IF NOT EXISTS experiment_woz_reviews (
            participant_id TEXT NOT NULL REFERENCES experiment_sessions(participant_id),
            step INTEGER NOT NULL,
            operator_id TEXT NOT NULL,
            eligible_script_ids TEXT NOT NULL DEFAULT '[]',
            withheld_reason TEXT NOT NULL DEFAULT '',
            saved_at TEXT NOT NULL,
            PRIMARY KEY (participant_id, step)
        );
    """)
    with db:
        db.execute("BEGIN IMMEDIATE")
        columns = {column["name"] for column in db.execute("PRAGMA table_info(experiment_sessions)")}
        if "pid" not in columns:
            # Keep the existing keys referenced by answers and hints.
            db.execute("ALTER TABLE experiment_sessions ADD COLUMN pid TEXT")
            db.execute("UPDATE experiment_sessions SET pid = participant_id")
        if "intro_completed_at" not in columns:
            db.execute("ALTER TABLE experiment_sessions ADD COLUMN intro_completed_at TEXT")
            # Existing experiments retain their place and original answers.
            db.execute("""UPDATE experiment_sessions SET intro_completed_at = 'legacy'
                          WHERE step > 0 OR EXISTS (
                              SELECT 1 FROM experiment_answers a
                              WHERE a.participant_id = experiment_sessions.participant_id)""")
        answer_columns = {column["name"] for column in db.execute("PRAGMA table_info(experiment_answers)")}
        if "review_started_at" not in answer_columns:
            db.execute("ALTER TABLE experiment_answers ADD COLUMN review_started_at TEXT")
        hint_columns = {column["name"] for column in db.execute("PRAGMA table_info(experiment_hints)")}
        if "ai_request_id" not in hint_columns:
            db.execute("ALTER TABLE experiment_hints ADD COLUMN ai_request_id INTEGER REFERENCES experiment_ai_requests(id)")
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
    ai_request_id: int | None = Field(default=None, ge=1)


class AIQuestionRequest(BaseModel):
    step: int = Field(ge=0, lt=TOTAL_STEPS)
    question_id: str = Field(min_length=1, max_length=40)
    request_id: str = Field(min_length=1, max_length=80)


class QualificationRequest(BaseModel):
    step: int = Field(ge=0, lt=TOTAL_STEPS)
    operator_id: str = Field(min_length=1, max_length=64)
    eligible_script_ids: list[str] = Field(default_factory=list, max_length=4)
    withheld_reason: str = Field(default="", max_length=2000)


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
    return BLOCKS_BY_TRIAL_COUNT[len(order)][trial], trial + 1, order[trial], STAGES[stage_index]


def allows_ai(group, block, stage):
    return block in ("mid_test", "mid_test_1", "mid_test_2") and AI_STAGES.get(group) == stage


def answer_row(db, pid, step):
    return db.execute(
        "SELECT * FROM experiment_answers WHERE participant_id = ? AND step = ?", (pid, step),
    ).fetchone()


def hints_for(db, pid, step):
    hints = [dict(row) for row in db.execute(
        """SELECT id, script_id, response_text, ai_request_id FROM experiment_hints
           WHERE participant_id = ? AND step = ? ORDER BY id""", (pid, step),
    )]
    for hint in hints:
        script = WOZ_BY_ID.get(hint["script_id"])
        # Add presentation metadata only to the matching revision. Historical
        # hints retain their saved wording and are never relabeled as new ones.
        if script and script["response_text"] == hint["response_text"] and script.get("method_name"):
            hint["method_name"] = script["method_name"]
    return hints


def ai_requests_for(db, pid, step):
    return [dict(row) for row in db.execute(
        """SELECT q.id, q.question_id, q.question_text, q.sent_at,
                  EXISTS (SELECT 1 FROM experiment_hints h WHERE h.ai_request_id = q.id) AS answered
           FROM experiment_ai_requests q WHERE q.participant_id = ? AND q.step = ? ORDER BY q.id""",
        (pid, step),
    )]


def qualification_for(db, pid, step):
    row = db.execute("SELECT * FROM experiment_woz_reviews WHERE participant_id = ? AND step = ?", (pid, step)).fetchone()
    if row is None:
        return None
    return {"operator_id": row["operator_id"], "eligible_script_ids": json.loads(row["eligible_script_ids"]),
            "withheld_reason": row["withheld_reason"], "saved_at": row["saved_at"]}


def session_state(db, row):
    session_id, step = row["participant_id"], row["step"]
    order = json.loads(row["material_order"])
    total_steps = len(order) * len(STAGES)
    complete = step == total_steps
    block, trial_order, material_id, stage = stage_position(min(step, total_steps - 1), order)
    answer = answer_row(db, session_id, step)
    questions = ai_requests_for(db, session_id, step)
    state = {
        "pid": row["pid"], "session_id": session_id, "group": row["group_id"],
        "block": block, "trial_order": trial_order, "trial_count": len(order), "total_steps": total_steps,
        "material_id": material_id, "stage": None if complete else stage, "step": step,
        "revision": row["revision"], "completed": complete,
        "ai_enabled": not complete and allows_ai(row["group_id"], block, stage),
        "fields": json.loads(answer["draft"]) if answer else {},
        "pre_ai_draft": json.loads(answer["pre_ai_draft"]) if answer and answer["pre_saved_at"] else None,
        "pre_saved_at": answer["pre_saved_at"] if answer else None,
        "hints": hints_for(db, session_id, step) if answer else [],
        "ai_questions": AI_QUESTIONS.get(stage, []) if not complete and allows_ai(row["group_id"], block, stage) else [],
        "ai_requests": questions,
        "pending_ai_request_id": next((item["id"] for item in questions if not item["answered"]), None),
        "intro_completed_at": row["intro_completed_at"],
        "intro_required": not complete and step == 0 and block == "pre_test" and not row["intro_completed_at"],
        "qualification": qualification_for(db, session_id, step),
        "qualification_previous": {
            STAGES[item["step"] % len(STAGES)]: json.loads(item["post_ai_final"])
            for item in prior_answers(db, session_id, step)
        } if not complete else {},
    }
    return state


def prior_answers(db, session_id, step):
    start = step - step % len(STAGES)
    return db.execute(
        """SELECT step, pre_ai_draft, post_ai_final FROM experiment_answers
           WHERE participant_id = ? AND step >= ? AND step < ? AND final_saved_at IS NOT NULL
           ORDER BY step""",
        (session_id, start, step),
    ).fetchall()


def review_answers(db, session_id, step):
    return {
        STAGES[answer["step"] % len(STAGES)]: {
            "before_ai": json.loads(answer["pre_ai_draft"]) if answer["pre_ai_draft"] is not None else None,
            "answer": json.loads(answer["post_ai_final"]),
        }
        for answer in prior_answers(db, session_id, step)
    }


def participant_state(db, row, state):
    previous = {}
    review = None
    if not state["completed"]:
        if state["stage"] == "L4":
            review = review_answers(db, state["session_id"], state["step"])
        else:
            for answer in prior_answers(db, state["session_id"], state["step"]):
                previous[STAGES[answer["step"] % len(STAGES)]] = json.loads(answer["post_ai_final"])
    public = {key: value for key, value in state.items() if key not in ("qualification", "qualification_previous")}
    return {**public, "material_order": json.loads(row["material_order"]), "previous": previous, "review": review}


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
    order = json.loads(row["material_order"])
    if request.step >= len(order) * len(STAGES):
        raise HTTPException(409, "该实验没有这个阶段")
    block, _, _, stage = stage_position(request.step, order)
    if request.step == 0 and block == "pre_test" and not row["intro_completed_at"]:
        raise HTTPException(409, "请先完成前测前学习，再进入前测材料")
    existing = answer_row(db, session_id, request.step)
    allowed_fields = ("reviewChoice", "reviewSupplement") if stage == "L4" else STAGE_FIELDS[stage]
    fields = {key: request.fields[key] for key in allowed_fields
              if key in request.fields}
    if stage == "L4" and action == "final" and fields.get("reviewChoice") == "none":
        fields.pop("reviewSupplement", None)
    encoded = json.dumps(fields, ensure_ascii=False)
    saved_column = {"pre": "pre_ai_draft", "final": "post_ai_final"}.get(action)
    if saved_column and existing and existing[saved_column] == encoded:
        return row, False
    if request.step != row["step"]:
        raise HTTPException(409, "实验已进入其他阶段，请刷新后继续")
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
        if stage == "L4" and action == "final":
            if fields.get("reviewChoice") not in ("supplement", "none"):
                raise HTTPException(422, "请先选择是否需要补充")
            if fields["reviewChoice"] == "supplement" and not fields.get("reviewSupplement", "").strip():
                raise HTTPException(422, "请填写补充或修正内容")
        elif not any(value.strip() for value in fields.values()):
            raise HTTPException(422, "请先填写当前阶段的评价内容")
        if action == "pre" and (not ai_enabled or pre_submitted):
            raise HTTPException(409, "当前阶段无法再次提交初稿")
        if action == "final" and ai_enabled and (
            not pre_submitted or not hints_for(db, session_id, request.step)
            or any(not item["answered"] for item in ai_requests_for(db, session_id, request.step))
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
        saved_at = timestamp()
        db.execute(
            """UPDATE experiment_answers SET post_ai_final = ?, final_saved_at = ?
               WHERE participant_id = ? AND step = ?""",
            (encoded, saved_at, session_id, request.step),
        )
        if stage == "L3":
            db.execute(
                """INSERT INTO experiment_answers(participant_id, step, review_started_at)
                   VALUES (?, ?, ?) ON CONFLICT(participant_id, step) DO NOTHING""",
                (session_id, request.step + 1, saved_at),
            )
        elif stage == "L4":
            db.execute(
                """UPDATE experiment_answers SET review_started_at = COALESCE(review_started_at, (
                       SELECT final_saved_at FROM experiment_answers WHERE participant_id = ? AND step = ?
                   ), ?) WHERE participant_id = ? AND step = ?""",
                (session_id, request.step - 1, saved_at, session_id, request.step),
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
            order = SystemRandom().sample(MATERIAL_IDS, len(CURRENT_BLOCKS))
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
        db.execute("DELETE FROM experiment_woz_reviews")
        db.execute("DELETE FROM experiment_hints")
        db.execute("DELETE FROM experiment_ai_requests")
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


@app.post("/api/sessions/{pid}/intro")
async def complete_intro(pid: str, group: Group | None = None, session_id: str | None = None):
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = session_row(db, pid, group, session_id)
        if session_state(db, row)["intro_required"]:
            db.execute("UPDATE experiment_sessions SET intro_completed_at = ? WHERE participant_id = ?", (timestamp(), row["participant_id"]))
            advance_revision(db, row["participant_id"])
            row = session_row(db, pid, row["group_id"])
        state = session_state(db, row)
        participant = participant_state(db, row, state)
    await publish(state, participant)
    return participant


@app.put("/api/sessions/{pid}/qualification")
async def save_qualification(pid: str, request: QualificationRequest, group: Group | None = None, session_id: str | None = None):
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = session_row(db, pid, group, session_id)
        state = session_state(db, row)
        if request.step != row["step"] or not state["ai_enabled"] or not state["pre_saved_at"]:
            raise HTTPException(409, "请在指定 AI 阶段提交初稿后核对资格")
        allowed = {item["script_id"] for item in WOZ["scripts"] if str(item["material_id"]) == state["material_id"] and item["stage"] == state["stage"]}
        ids = sorted(set(request.eligible_script_ids))
        if not set(ids) <= allowed:
            raise HTTPException(422, "资格记录包含当前材料或阶段以外的提示")
        operator = request.operator_id.strip()
        if not operator:
            raise HTTPException(422, "请填写主试编号")
        sent_ids = {item["script_id"] for item in state["hints"] if item["script_id"] in allowed}
        if not sent_ids <= set(ids):
            raise HTTPException(409, "已发送的提示须保留其资格核对记录")
        db.execute("""INSERT INTO experiment_woz_reviews
                      (participant_id, step, operator_id, eligible_script_ids, withheld_reason, saved_at)
                      VALUES (?, ?, ?, ?, ?, ?)
                      ON CONFLICT(participant_id, step) DO UPDATE SET operator_id=excluded.operator_id,
                      eligible_script_ids=excluded.eligible_script_ids, withheld_reason=excluded.withheld_reason,
                      saved_at=excluded.saved_at""",
                   (row["participant_id"], request.step, operator, json.dumps(ids), request.withheld_reason.strip(), timestamp()))
        advance_revision(db, row["participant_id"])
        state = session_state(db, session_row(db, pid, row["group_id"]))
    await publish(state)
    return state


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
        reply_question = state["pending_ai_request_id"] or (
            state["ai_requests"][-1]["id"] if state["ai_requests"] else None
        )
        if reply_question is None:
            raise HTTPException(409, "请等待被试选择并发送询问后再回复")
        if request.ai_request_id is not None and request.ai_request_id != reply_question:
            raise HTTPException(409, "待回复的询问已更新，请刷新后再发送")
        eligible = [script for script in WOZ["scripts"]
                    if script.get("is_active", True) and str(script["material_id"]) == state["material_id"]
                    and script["stage"] == state["stage"] and script["group"] == state["group"]]
        eligible += WOZ["fallback_scripts"]
        script = next((item for item in eligible if item["script_id"] == request.script_id), None)
        if script is None:
            raise HTTPException(422, "当前阶段不可使用该话术")
        review = qualification_for(db, session_id, request.step)
        if not review:
            raise HTTPException(409, "请先填写主试编号并保存资格核对记录")
        if request.script_id in WOZ_BY_ID and request.script_id not in review["eligible_script_ids"]:
            raise HTTPException(409, "请先核对该提示的全部资格条件；部分符合时应跳过，不发送整条")
        if existing:
            raise HTTPException(409, "该发送请求已用于另一条提示")
        db.execute(
            """INSERT INTO experiment_hints(participant_id, step, request_id, script_id, response_text, ai_request_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (session_id, request.step, request.request_id, script["script_id"], script["response_text"], reply_question),
        )
        advance_revision(db, session_id)
        row = session_row(db, pid, row["group_id"])
        state = session_state(db, row)
        participant = participant_state(db, row, state)
    await publish(state, participant)
    return state


@app.post("/api/sessions/{pid}/ai-question")
async def ask_ai(pid: str, request: AIQuestionRequest, group: Group | None = None, session_id: str | None = None):
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = session_row(db, pid, group, session_id)
        current = session_state(db, row)
        existing = db.execute(
            "SELECT step, question_id FROM experiment_ai_requests WHERE participant_id = ? AND request_id = ?",
            (row["participant_id"], request.request_id),
        ).fetchone()
        if existing:
            if (existing["step"], existing["question_id"]) != (request.step, request.question_id):
                raise HTTPException(409, "该发送请求已用于另一条询问")
            return participant_state(db, row, current)
        if request.step != row["step"] or not current["ai_enabled"] or not current["pre_saved_at"]:
            raise HTTPException(409, "请先在开放 AI 的中测阶段保存初稿，再发送询问")
        if current["pending_ai_request_id"] is not None:
            raise HTTPException(409, "当前询问正在等待回复，请勿重复发送")
        question = next((item for item in current["ai_questions"] if item["id"] == request.question_id), None)
        if question is None:
            raise HTTPException(422, "发送内容已更新，请刷新页面后重试")
        db.execute(
            """INSERT INTO experiment_ai_requests(participant_id, step, request_id, question_id, question_text, sent_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (row["participant_id"], request.step, request.request_id, question["id"], question["text"], timestamp()),
        )
        advance_revision(db, row["participant_id"])
        row = session_row(db, pid, row["group_id"], row["participant_id"])
        current = session_state(db, row)
        participant = participant_state(db, row, current)
    await publish(current, participant)
    return participant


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
            """SELECT a.*, s.pid, s.group_id, s.material_order, s.intro_completed_at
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
            questions = ai_requests_for(db, session_id, step)
            qualification = qualification_for(db, session_id, step) or {}
            pre_answers = export_answers(record["pre_ai_draft"], stage)
            final_answers = export_answers(record["post_ai_final"], stage)
            review_choice = (final_answers or {}).get("回顾选择") if stage == "L4" else None
            review_start = record["review_started_at"] if review_choice else None
            review_end = record["final_saved_at"] if review_choice else None
            report = None
            if review_choice:
                report = {
                    STAGE_LABELS[key]: {
                        "AI介入前作答": item["before_ai"],
                        "最终作答": item["answer"],
                    }
                    for key, item in review_answers(db, session_id, step).items()
                }
                report["自主补充与修正"] = final_answers.get("自主补充与修正", "")
            row = {
                "participant_id": record["pid"], "group": record["group_id"], "block": BLOCK_LABELS[block],
                "trial_order": trial_order, "material_id": material_id, "stage": STAGE_LABELS[stage],
                "pre_ai_draft": pre_answers,
                "post_ai_final": final_answers,
                "woz_script_ids": [hint["script_id"] for hint in hints],
                "woz_texts": [hint["response_text"] for hint in hints],
                "ai_questions": [question["question_text"] for question in questions],
                "ai_question_times": [question["sent_at"] for question in questions],
                "ai_question_status": ["已回复" if question["answered"] else "待回复" for question in questions],
                "intro_completed_at": None if record["intro_completed_at"] == "legacy" else record["intro_completed_at"],
                "eligible_script_ids": qualification.get("eligible_script_ids", []),
                "woz_count": len(hints),
                "operator_id": qualification.get("operator_id"),
                "withheld_reason": qualification.get("withheld_reason"),
                "qualification_saved_at": qualification.get("saved_at"),
                "draft_to_final_seconds": (
                    (datetime.fromisoformat(record["final_saved_at"]) - datetime.fromisoformat(record["pre_saved_at"])).total_seconds()
                    if record["pre_saved_at"] and record["final_saved_at"] else None
                ),
                "final_status": "已提交" if record["final_saved_at"] else "待提交",
                "pre_saved_at": record["pre_saved_at"], "final_saved_at": record["final_saved_at"],
                "review_no_supplement": review_choice == "none" if review_choice else None,
                "review_started_at": review_start,
                "review_submitted_at": review_end,
                "review_duration_seconds": (
                    (datetime.fromisoformat(review_end) - datetime.fromisoformat(review_start)).total_seconds()
                    if review_start and review_end else None
                ),
                "evaluation_report": report,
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
@app.get("/learning", include_in_schema=False)
def index():
    return FileResponse(ROOT / "index.html")


@app.get("/wizard")
@app.get("/wizard.html", include_in_schema=False)
def wizard():
    return FileResponse(ROOT / "wizard.html")


app.mount("/images", StaticFiles(directory=ROOT / "images"), name="images")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
