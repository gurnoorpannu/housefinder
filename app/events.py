"""The background queue: a Postgres table read with FOR UPDATE SKIP LOCKED.

SKIP LOCKED lets several workers read the table together: each takes a different row
instead of waiting. A worker borrows a row for LEASE_SECONDS. If it crashes, the time
runs out and another worker picks the row up, so handlers must be safe to run twice.
"""
from app import db, embeddings, resolver, store, trace

MAX_ATTEMPTS = 4
LEASE_SECONDS = 90


def add(conn, kind: str, payload: dict, dedupe_key: str, delay: int = 0) -> None:
    """Call this inside the transaction that saves the data, so both happen or neither does."""
    conn.execute("INSERT INTO events (kind, payload, dedupe_key, run_after)"
                 " VALUES (%s, %s, %s, now() + make_interval(secs => %s)) ON CONFLICT (dedupe_key) DO NOTHING",
                 (kind, db.Jsonb(payload), dedupe_key, delay))


def claim() -> dict | None:
    return db.row(
        """UPDATE events SET status = 'working', attempts = attempts + 1,
                  locked_until = now() + make_interval(secs => %s)
           WHERE id = (SELECT id FROM events
                       WHERE (status = 'queued' AND run_after <= now()) OR (status = 'working' AND locked_until < now())
                       ORDER BY run_after, id FOR UPDATE SKIP LOCKED LIMIT 1)
           RETURNING *""", (LEASE_SECONDS,))


def handle_document(payload: dict) -> None:
    from app import ingest          # here, because ingest also adds events
    ingest.read_documents([payload["document_id"]])


def handle_facts(payload: dict) -> None:
    """New facts about a known house, for example from a broker call."""
    with db.tx() as conn:
        doc = conn.execute("SELECT * FROM documents WHERE id = %s", (payload["document_id"],)).fetchone()
        for listing_id, facts in payload["houses"].items():
            store.add_facts(conn, int(listing_id), doc, facts)
            house = conn.execute("SELECT coalesce(merged_into, id) AS id FROM listings WHERE id = %s", (int(listing_id),)).fetchone()
            conn.execute("UPDATE listings SET last_seen_at = greatest(last_seen_at, %s) WHERE id = %s",
                         (doc["last_seen_at"], house["id"]))
            store.rebuild(conn, house["id"])
            resolver.resolve(conn, house["id"])


def handle_embed(payload: dict) -> None:
    embeddings.embed_listing(payload["listing_id"])


HANDLERS = {"document": handle_document, "facts": handle_facts, "embed": handle_embed}


def work_once() -> bool:
    """Handle one event. Returns False when there is nothing to do."""
    event = claim()
    if not event:
        return False
    try:
        with trace.trace(f"event: {event['kind']}"):
            with trace.step(f"handle {event['kind']}") as s:
                s.note(event_id=event["id"], attempt=event["attempts"])
                HANDLERS[event["kind"]](event["payload"])
        db.run("UPDATE events SET status = 'done', locked_until = NULL, last_error = NULL WHERE id = %s", (event["id"],))
    except Exception as e:           # keep the worker alive whatever one event does
        last = event["attempts"] >= MAX_ATTEMPTS
        db.run("UPDATE events SET status = %s, locked_until = NULL, last_error = %s,"
               " run_after = now() + make_interval(secs => %s) WHERE id = %s",
               ("failed" if last else "queued", f"{type(e).__name__}: {e}"[:300], 2 ** event["attempts"], event["id"]))
    return True
