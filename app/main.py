"""The web app: pages and a small JSON API. All real work happens in the other modules."""
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from app import ask, calls, chat, connectors, db, providers, resolver, twilio_call
from app.config import settings

STATIC = Path(__file__).parent.parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.apply_schema()
    yield
    db.close()


app = FastAPI(title="House Finder", lifespan=lifespan)


@app.middleware("http")
async def only_this_computer(request: Request, call_next):
    """There is no login, so the app answers only on this computer. A public tunnel reaches just the Twilio address."""
    if request.url.hostname not in ("127.0.0.1", "localhost", "testserver") and not request.url.path.startswith("/twilio/"):
        return JSONResponse({"detail": "Not available here"}, 403)
    return await call_next(request)


def page(name: str) -> FileResponse:
    return FileResponse(STATIC / name, headers={"Cache-Control": "no-store"})


@app.get("/")
def home():
    return page("chat.html")


@app.get("/search")
def filter_search():
    return page("index.html")


@app.get("/common.js")
def common_js():
    return page("common.js")


@app.get("/style.css")
def style():
    return page("style.css")


# ---------- query plane ----------

class Message(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    chat_id: str | None = Field(None, max_length=64)


@app.post("/api/ask")
def new_question(body: Message):
    return ask.answer(body.text, body.chat_id)


@app.post("/api/requests")
def new_request(body: Message):
    return get_request(chat.handle_message(body.text, body.chat_id))


@app.get("/api/requests/{request_id}")
def get_request(request_id: int):
    return (chat.results(request_id) or _missing()) | {"calls": calls.for_request(request_id)}


def _missing():
    raise HTTPException(404, "Not found")


# ---------- data plane ----------

class Paste(BaseModel):
    kind: Literal["broker_message", "pasted_listing"]
    text: str = Field(min_length=10, max_length=10000)
    city: str | None = Field(None, max_length=60)


@app.post("/api/paste")
def paste(body: Paste):
    [doc_id] = connectors.queue(connectors.PastedText(body.kind, body.text, body.city))
    return {"document_id": doc_id}


@app.get("/api/documents/{doc_id}")
def document(doc_id: int):
    """Has the worker read this text yet, and what did it find?"""
    doc = db.row("SELECT id, processed_at IS NOT NULL AS read FROM documents WHERE id = %s", (doc_id,)) or _missing()
    event = db.row("SELECT status, last_error FROM events WHERE dedupe_key = %s", (f"document:{doc_id}",))
    houses = db.rows("SELECT DISTINCT coalesce(l.merged_into, l.id) AS id FROM facts f JOIN listings l ON l.id = f.listing_id"
                     " WHERE f.document_id = %s ORDER BY 1", (doc_id,))
    return doc | {"houses": [h["id"] for h in houses], "failed": bool(event and event["status"] == "failed")}


class Unmerge(BaseModel):
    listing_id: int


@app.post("/api/unmerge")
def unmerge(body: Unmerge):
    return {"ok": resolver.unmerge(body.listing_id)}


# ---------- action plane ----------

class HousesToAsk(BaseModel):
    house_ids: list[int] | None = None


@app.post("/api/requests/{request_id}/calls")
def plan_calls(request_id: int, body: HousesToAsk):
    """Write call plans. This calls nobody."""
    return {"notes": _allowed(calls.prepare, request_id, body.house_ids)}


class Approval(BaseModel):
    questions_seen: list[str]


@app.post("/api/calls/{job_id}/approve")
def approve(job_id: int, body: Approval):
    _allowed(calls.approve, job_id, body.questions_seen)
    return {"ok": True}


@app.post("/api/calls/{job_id}/decline")
def decline(job_id: int, body: dict):
    calls.decline(job_id)
    return {"ok": True}


def _allowed(action, *args):
    try:
        return action(*args)
    except calls.NotAllowed as e:
        raise HTTPException(409, str(e)) from e


# ---------- the simulated broker ----------

@app.get("/broker")
def broker_page():
    return page("broker.html")


@app.get("/api/broker/calls")
def broker_calls():
    found = db.rows("SELECT s.id, s.status, s.job_id, s.created_at FROM simulated_calls s ORDER BY s.id DESC LIMIT 20")
    for c in found:
        c["turns"] = db.rows("SELECT speaker, text FROM call_turns WHERE job_id = %s ORDER BY id", (c["job_id"],))
    return found


class BrokerAction(BaseModel):
    action: Literal["pick_up", "say", "end"]
    text: str = Field("", max_length=1000)


@app.post("/api/broker/calls/{call_id}")
def broker_action(call_id: int, body: BrokerAction):
    phone = providers.SimulatedCall()
    if body.action == "pick_up":
        phone.pick_up(call_id)
    elif body.action == "end":
        phone.end(call_id)
    elif body.text.strip():
        phone.say(call_id, body.text.strip())
    return {"ok": True}


# ---------- traces ----------

@app.get("/trace/{trace_id}")
def trace_page(trace_id: str):
    return page("trace.html")


@app.get("/api/traces")
def traces():
    return db.rows("SELECT t.*, (SELECT count(*) FROM trace_steps s WHERE s.trace_id = t.id AND s.error IS NOT NULL) AS errors"
                   " FROM traces t ORDER BY started_at DESC LIMIT 50")


@app.get("/api/traces/{trace_id}")
def one_trace(trace_id: str):
    found = db.row("SELECT * FROM traces WHERE id = %s", (trace_id,)) or _missing()
    # Steps are saved when they end, so order by start time to show the outer step first.
    return found | {"steps": db.rows("SELECT * FROM trace_steps WHERE trace_id = %s ORDER BY started_at, id", (trace_id,))}


# ---------- Twilio (only used when CALL_PROVIDER=twilio) ----------

@app.post("/twilio/voice/{job_id}")
async def twilio_voice(job_id: int, request: Request, silences: int = 0):
    form = {k: str(v) for k, v in parse_qsl((await request.body()).decode(), keep_blank_values=True)}
    url = settings.public_base_url + request.url.path + (f"?{request.url.query}" if request.url.query else "")
    if not twilio_call.signature_ok(url, form, request.headers.get("X-Twilio-Signature", "")):
        raise HTTPException(403, "Bad signature")
    reply = await run_in_threadpool(twilio_call.voice_reply, job_id, form.get("SpeechResult"), silences)
    return Response(reply, media_type="application/xml")
