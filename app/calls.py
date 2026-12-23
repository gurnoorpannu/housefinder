"""The call workflow: a small state machine saved in Postgres.

  needs_approval -> queued -> calling -> extracting -> done
         |             ^________|  (busy or no answer: wait, then retry)
         +-----------------------------------------------> failed

Each step saves its result before the next one starts, so after a crash a worker reads the
row and carries on. The one dangerous moment is dialling: we save "calling" BEFORE we dial.
If we crash right there, we ask the provider whether the call went out. We never just redial.
"""
from app import answers, chat, db, events, providers, questions, trace, verify
from app.config import settings

MAX_DIALS = 3
MAX_FAILURES = 8          # waits 2, 4, 8 ... seconds: about 4 minutes of trouble before giving up
LEASE_SECONDS = 60
MAX_HOUSES = 5


class NotAllowed(Exception):
    """The message is shown to the user."""


# ---------- before the call: nothing here contacts anyone ----------

def prepare(request_id: int, house_ids: list[int] | None = None) -> list[str]:
    """Write one call plan per broker for the user to approve. Returns notes about houses left out."""
    request = db.row("SELECT * FROM requests WHERE id = %s", (request_id,))
    if not request or request["status"] != "ready":
        raise NotAllowed("This request has no results yet.")
    _, houses, _ = chat.ranked(request)
    houses = [h for h in houses if not verify.dropped(h["checks"]) and (house_ids is None or h["id"] in house_ids)][:MAX_HOUSES]
    provider, notes, by_broker = providers.get(settings.call_provider), [], {}
    for h in houses:
        if reason := provider.allowed(h["broker_phone"]):
            notes.append(f"House {h['id']}: {reason}")
        elif ask := questions.for_house(h):
            by_broker.setdefault(h["broker_phone"] or f"listing:{h['id']}", []).extend(ask)
    for broker, ask in by_broker.items():
        db.run("INSERT INTO call_jobs (request_id, broker_key, provider, questions, idempotency_key)"
               " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (idempotency_key) DO NOTHING",
               (request_id, broker, settings.call_provider, db.Jsonb(ask), f"{request_id}:{broker}"))
    return notes


def approve(job_id: int, questions_seen: list[str]) -> None:
    """The only way into the queue. The browser sends back the questions it showed; they must match."""
    job = db.row("SELECT * FROM call_jobs WHERE id = %s", (job_id,))
    if not job or [q["text"] for q in job["questions"]] != questions_seen:
        raise NotAllowed("These are not the questions of this call. Reload the page.")
    if not db.row("UPDATE call_jobs SET state = 'queued', approved_at = now(), run_after = now(), updated_at = now()"
                  " WHERE id = %s AND state = 'needs_approval' RETURNING id", (job_id,)):
        raise NotAllowed("This call was already decided.")


def decline(job_id: int) -> None:
    db.run("UPDATE call_jobs SET state = 'failed', last_error = 'You declined this call.', updated_at = now()"
           " WHERE id = %s AND state = 'needs_approval'", (job_id,))


def for_request(request_id: int) -> list[dict]:
    jobs = db.rows("SELECT id, provider, questions, state, attempts, last_error, run_after, broker_key LIKE 'listing:%%' AS no_number"
                   " FROM call_jobs WHERE request_id = %s ORDER BY id", (request_id,))
    for j in jobs:
        j["turns"] = db.rows("SELECT speaker, text FROM call_turns WHERE job_id = %s ORDER BY id", (j["id"],))
    return jobs


# ---------- the state machine ----------

def _set(job: dict, state: str, wait: float = 0, **columns) -> None:
    columns = {"state": state, "locked_until": None, **columns}
    sets = ", ".join(f"{c} = %({c})s" for c in columns)
    db.run(f"UPDATE call_jobs SET {sets}, run_after = now() + make_interval(secs => %(wait)s), updated_at = now() WHERE id = %(id)s",
           {**columns, "wait": wait, "id": job["id"]})


def claim() -> dict | None:
    return db.row(
        """UPDATE call_jobs SET locked_until = now() + make_interval(secs => %s)
           WHERE id = (SELECT id FROM call_jobs
                       WHERE state IN ('queued', 'calling', 'extracting') AND approved_at IS NOT NULL
                         AND run_after <= now() AND (locked_until IS NULL OR locked_until < now())
                       ORDER BY run_after, id FOR UPDATE SKIP LOCKED LIMIT 1)
           RETURNING *""", (LEASE_SECONDS,))


def _retry_dial(job: dict, why: str) -> None:
    if job["attempts"] >= MAX_DIALS:
        _set(job, "failed", last_error=f"{why} Gave up after {MAX_DIALS} tries.")
    else:
        _set(job, "queued", wait=30 * 2 ** (job["attempts"] - 1), last_error=why, provider_call_id=None)


def _dial(job: dict, provider) -> None:
    key = f"{job['idempotency_key']}:{job['attempts']}"
    try:
        call_id = provider.start(job, key)
    except providers.NotSent as e:
        return _retry_dial(job, f"The call could not be placed ({e}).")
    _set(job, "calling", wait=1, provider_call_id=call_id, last_error=None)


def step_queued(job: dict, provider) -> None:
    job = db.row("UPDATE call_jobs SET state = 'calling', attempts = attempts + 1, provider_call_id = NULL, updated_at = now()"
                 " WHERE id = %s RETURNING *", (job["id"],))          # saved first, then dial
    _dial(job, provider)


def step_calling(job: dict, provider) -> None:
    if not job["provider_call_id"]:                                   # we stopped somewhere around dialling
        call_id = provider.find(f"{job['idempotency_key']}:{job['attempts']}")
        return _set(job, "calling", provider_call_id=call_id) if call_id else _dial(job, provider)
    status = provider.status(job["provider_call_id"])
    if status == "active":
        _set(job, "calling", wait=1)
    elif status == "ended":
        _set(job, "extracting", failures=0)
    else:
        _retry_dial(job, "Nobody answered.")


def step_extracting(job: dict, _provider) -> None:
    doc_id, houses = answers.read(job)
    with db.tx() as conn:            # the facts event and "done" are saved together
        if houses:
            events.add(conn, "facts", {"document_id": doc_id, "houses": houses}, f"facts:{job['id']}")
        conn.execute("UPDATE call_jobs SET state = 'done', locked_until = NULL, last_error = NULL, updated_at = now() WHERE id = %s",
                     (job["id"],))


STEPS = {"queued": step_queued, "calling": step_calling, "extracting": step_extracting}


def work_once() -> bool:
    """Move one call forward by one step. Returns False when there is nothing to do."""
    job = claim()
    if not job:
        return False
    waiting = job["state"] == "calling" and job["provider_call_id"]   # do not write a trace every second while waiting
    provider = providers.get(job["provider"])
    try:
        if waiting:
            STEPS[job["state"]](job, provider)
        else:
            with trace.trace("call"):
                with trace.step(f"call: {job['state']}") as s:
                    s.note(call_job=job["id"], request=job["request_id"], simulated=job["provider"] == "simulated")
                    STEPS[job["state"]](job, provider)
    except providers.Unsure as e:
        _set(job, "failed", last_error=f"We cannot tell whether this call went out ({e}). Please check before trying again.")
    except Exception as e:
        why = f"{type(e).__name__}: {e}"[:300]
        state = db.row("SELECT state FROM call_jobs WHERE id = %s", (job["id"],))["state"]
        if job["failures"] + 1 >= MAX_FAILURES:
            _set(job, "failed", last_error=why)
        else:
            _set(job, state, wait=2 ** (job["failures"] + 1), failures=job["failures"] + 1, last_error=why)
    return True
