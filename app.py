import asyncio, csv, io, json, os, sqlite3
from datetime import datetime, timezone
from pathlib import Path
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).parent
MATERIALS = json.loads((ROOT / "materials.json").read_text(encoding="utf-8"))
WOZ = json.loads((ROOT / "woz_scripts.json").read_text(encoding="utf-8"))
DB = Path(os.environ.get("DB_PATH", ROOT / "experiment_logs.db"))
DB.parent.mkdir(parents=True, exist_ok=True)
db = sqlite3.connect(DB, check_same_thread=False)
db.execute("CREATE TABLE IF NOT EXISTS logs (id INTEGER PRIMARY KEY, ts TEXT, event TEXT, pid TEXT, group_id TEXT, material_id TEXT, stage TEXT, payload TEXT)")
db.commit()
app = FastAPI(title="界面评价实验室")
clients, subjects = set(), {}

def log(event, state, payload=None):
    timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    db.execute("INSERT INTO logs(ts,event,pid,group_id,material_id,stage,payload) VALUES(?,?,?,?,?,?,?)", (timestamp, event, state.get("pid"), state.get("group"), state.get("material_id"), state.get("stage"), json.dumps(payload or {}, ensure_ascii=False)))
    db.commit()
    return timestamp

async def broadcast(msg):
    for ws in list(clients):
        try: await ws.send_json(msg)
        except Exception: clients.discard(ws)

@app.get("/api/materials")
def materials(): return MATERIALS

@app.get("/api/woz")
def scripts(): return WOZ

@app.websocket("/ws")
async def websocket(ws: WebSocket):
    await ws.accept(); clients.add(ws); state={"pid":"?","group":"G0","material_id":"1","stage":"perception","fields":{},"hint_requested":False}
    try:
        await ws.send_json({"event":"welcome","materials":MATERIALS,"scripts":WOZ})
        while True:
            msg=await ws.receive_json(); event=msg.get("event")
            if event == "hello":
                state.update({k:msg.get(k,state.get(k)) for k in ("pid","group","material_id","stage")}); subjects[state["pid"]]=state; log("session_start",state); await broadcast({"event":"subject_update","subject":state})
            elif event == "draft_update":
                state.update({k:msg.get(k,state.get(k)) for k in ("pid","group","material_id","stage","fields")}); subjects[state["pid"]]=state; log(event,state,{"fields":state.get("fields",{})}); await broadcast({"event":"subject_update","subject":state})
            elif event in ("material_change","stage_enter","hint_requested","stage_submit"):
                state.update({k:msg.get(k,state.get(k)) for k in ("pid","group","material_id","stage")});
                if event=="hint_requested": state["hint_requested"]=True
                if event=="stage_enter": state["hint_requested"]=False
                timestamp=log(event,state,msg)
                if event=="stage_submit": state["last_submit_at"]=timestamp
                subjects[state["pid"]]=state; await broadcast({"event":"subject_update","subject":state})
            elif event == "woz_hint_sent":
                target=msg.get("pid"); log(event,subjects.get(target,state),msg)
                for peer in list(clients):
                    try: await peer.send_json({"event":"woz_hint","pid":target,"response_text":msg.get("response_text","")})
                    except Exception: pass
    except WebSocketDisconnect: clients.discard(ws)

@app.get("/wizard", response_class=HTMLResponse)
def wizard(): return (ROOT/"wizard.html").read_text(encoding="utf-8")

@app.get("/api/logs.csv")
def logs_csv():
    rows=db.execute("SELECT ts,event,pid,group_id,material_id,stage,payload FROM logs ORDER BY id").fetchall(); out=io.StringIO(); w=csv.writer(out); w.writerow(["timestamp","event","pid","group","material_id","stage","payload"]); w.writerows(rows); out.seek(0)
    return StreamingResponse(iter([out.getvalue()]),media_type="text/csv; charset=utf-8",headers={"Content-Disposition":"attachment; filename=experiment_logs.csv"})

app.mount("/", StaticFiles(directory=ROOT, html=True), name="static")
