"""Traces: what each request did, how long it took, tokens used and errors."""
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

from app import db
from app.text import mask_phones

_current: ContextVar[str | None] = ContextVar("trace_id", default=None)


class Step:
    def __init__(self) -> None:
        self.detail: dict = {}
        self.tokens_in = 0
        self.tokens_out = 0

    def note(self, **detail) -> None:
        self.detail.update(detail)


@contextmanager
def trace(kind: str):
    trace_id = uuid.uuid4().hex[:12]
    db.run("INSERT INTO traces (id, kind) VALUES (%s, %s)", (trace_id, kind))
    token = _current.set(trace_id)
    try:
        yield trace_id
    finally:
        _current.reset(token)
        db.run("UPDATE traces SET finished_at = now() WHERE id = %s", (trace_id,))


@contextmanager
def step(name: str):
    """Time one step. It is saved even when the step fails."""
    s, start, error = Step(), time.perf_counter(), None
    try:
        yield s
    except Exception as e:
        error = f"{type(e).__name__}: {mask_phones(str(e))}"[:500]
        raise
    finally:
        if trace_id := _current.get():
            ms = int((time.perf_counter() - start) * 1000)
            db.run(
                "INSERT INTO trace_steps (trace_id, name, started_at, duration_ms, tokens_in, tokens_out, error, detail)"
                " VALUES (%s, %s, now() - make_interval(secs => %s), %s, %s, %s, %s, %s)",
                (trace_id, name, ms / 1000, ms, s.tokens_in, s.tokens_out, error, db.Jsonb(s.detail)))
