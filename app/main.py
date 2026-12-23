"""The web app: pages and a small JSON API. All real work happens in the other modules."""
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app import chat, connectors, db, resolver

STATIC = Path(__file__).parent.parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.apply_schema()
    yield
    db.close()


app = FastAPI(title="House Finder", lifespan=lifespan)


def page(name: str) -> FileResponse:
    return FileResponse(STATIC / name, headers={"Cache-Control": "no-store"})


@app.get("/")
def home():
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


@app.post("/api/requests")
def new_request(body: Message):
    return chat.results(chat.handle_message(body.text, body.chat_id))


@app.get("/api/requests/{request_id}")
def get_request(request_id: int):
    return chat.results(request_id) or _missing()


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
