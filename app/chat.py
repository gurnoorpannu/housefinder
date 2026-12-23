"""One buyer message from start to finish, and the results page data."""
import time
import uuid

from app import agent, closest, db, embeddings, intent, llm, rank, retrieve, store, trace, verify
from app.extract import is_index
from app.models import Intent

SHOW_AT_MOST = 10
FIELD_ORDER = ["price_inr", "rate_sqft", "bhk", "area_sqft", "area_type", "bathrooms", "floor", "city", "locality", "building", "unit", "available"]
FIELD_LABEL = {"price_inr": "Price", "rate_sqft": "Rate", "bathrooms": "Bathrooms", "bhk": "BHK", "area_sqft": "Area", "area_type": "Area type", "floor": "Floor",
               "city": "City", "locality": "Locality", "building": "Building", "unit": "Unit", "available": "For sale"}


def handle_message(text: str, chat_id: str | None = None) -> int:
    """Understand the message, search, and save the request. Returns the request id."""
    started = time.monotonic()
    chat_id = chat_id or uuid.uuid4().hex
    earlier = db.rows("SELECT * FROM requests WHERE chat_id = %s AND intent IS NOT NULL ORDER BY id", (chat_id,))
    previous = Intent.model_validate(earlier[-1]["intent"]) if earlier else None
    with trace.trace("request") as trace_id:
        request_id = db.row(
            "INSERT INTO requests (chat_id, parent_id, text, trace_id) VALUES (%s, %s, %s, %s) RETURNING id",
            (chat_id, earlier[-1]["id"] if earlier else None, text, trace_id))["id"]
        try:
            wants, notes = intent.understand(text, [r["text"] for r in earlier], previous)
            question = intent.question_for(wants.missing_info)
            if not question:
                notes += agent.find_houses(wants, started)
                if note := embeddings.save_wishes(request_id, wants.nice_to_have.wishes):
                    notes.append(note)
            if not llm.current():
                notes.insert(0, "No-AI mode: there is no LLM_API_KEY in .env, so simple text rules are used instead of the AI.")
            db.run("UPDATE requests SET intent = %s, status = %s, question = %s, notes = %s WHERE id = %s",
                   (db.Jsonb(wants.model_dump()), "needs_answer" if question else "ready", question, db.Jsonb(notes), request_id))
        except Exception:
            db.run("UPDATE requests SET status = 'failed' WHERE id = %s", (request_id,))
            raise
    return request_id


def ranked(request: dict) -> tuple[Intent, list[dict], int]:
    """Houses for a request, best first, computed from the facts as they are right now.

    A house shown earlier that has since been ruled out (say, by a broker's answer) stays in the
    list with its reason, so it does not vanish silently. Others that break a must-have never appear.
    """
    wants = Intent.model_validate(request["intent"])
    houses = retrieve.matching_houses(wants)
    likeness = embeddings.matches(request["id"], [h["id"] for h in houses]) if wants.nice_to_have.wishes else {}
    for h in houses:
        h["wish_match"] = likeness.get(h["id"])
    ordered = rank.order(houses, wants)
    total, ordered = len(ordered), ordered[:SHOW_AT_MOST]
    gone = set(request["shown_ids"]) - {h["id"] for h in houses}
    out = [h for h in retrieve.by_ids(list(gone), wants) if not h["merged_into"] and verify.dropped(h["checks"])]
    return wants, ordered + rank.order(out, wants), total


def nothing_found(trace_id: str, close: bool) -> dict:
    """What to say when no home fits. It claims a search only if the trace shows one that worked."""
    web = db.row("SELECT count(*) AS searches, coalesce(sum((detail->>'results')::int), 0) AS results FROM trace_steps"
                 " WHERE trace_id = %s AND name = 'search web' AND error IS NULL", (trace_id,))
    if not web["searches"]:
        return {"kind": "none", "text": "I could not search the internet this time, so I found no home.",
                "advice": "Please try again in a minute."}
    ask = "The closest homes are below. Each one says what you would have to change to get it." if close \
        else "Please change your requirements, for example a higher budget, another area or a different BHK."
    return {"kind": "none", "text": "I searched the internet and found no home that matches.",
            "advice": f"I checked {web['results']} search results. {ask}"}


def results(request_id: int) -> dict | None:
    request = db.row("SELECT * FROM requests WHERE id = %s", (request_id,))
    if not request:
        return None
    out = {k: request[k] for k in ("id", "chat_id", "text", "status", "question", "notes", "trace_id", "intent")}
    if request["status"] != "ready":
        return out
    wants, houses, total = ranked(request)
    alive = [h for h in houses if not verify.dropped(h["checks"])]
    shown = set(request["shown_ids"]) | {h["id"] for h in alive}
    if shown != set(request["shown_ids"]):
        db.run("UPDATE requests SET shown_ids = %s WHERE id = %s", (sorted(shown), request_id))
    pairs = db.rows("SELECT kept_id, other_id, decision, reasons FROM merge_log WHERE kept_id = ANY(%(i)s) OR other_id = ANY(%(i)s)"
                    " ORDER BY id", {"i": [h["id"] for h in houses]})
    pick = rank.recommend(alive, wants)
    # A home that is only "best so far" (say, its price is not stated) may not fit in the end, so near misses help there too.
    close = [] if pick["kind"] == "recommended" else closest.find(wants, leave_out={h["id"] for h in houses})
    if pick["kind"] == "none":
        pick = nothing_found(request["trace_id"], bool(close))
    return out | {
        "must_have": [r.label for r in verify.rules_for(wants)],
        "nice_to_have": [verify.LABEL[f] for f in wants.nice_to_have.features] + wants.nice_to_have.wishes,
        "total": total, "recommendation": pick,
        "houses": [as_json(h, alive[0] if alive else None, pairs) for h in houses],
        "close_matches": [as_json(h, None, []) | {"changes": h["changes"]} for h in close]}


def link_to(h: dict) -> dict | None:
    """The web page this home was found on, the page with its price first. None for a pasted message."""
    pages = [f for field in ("price_inr", *h["facts"]) for f in h["facts"].get(field, []) if f["url"]]
    return {"url": pages[0]["url"], "many_homes": is_index(pages[0]["masked_text"])} if pages else None


def as_json(h: dict, winner: dict | None, pairs: list[dict]) -> dict:
    fields = []
    for field in sorted(h["facts"].keys() - {"description"}, key=lambda f: (FIELD_ORDER.index(f) if f in FIELD_ORDER else 99, f)):
        facts = h["facts"][field]
        now = store.current(facts)
        value = store.agreed(now)
        in_use = {f["id"] for f in now}
        fields.append({
            "field": field, "label": FIELD_LABEL.get(field) or verify.LABEL[field].capitalize(),
            "value": (" or ".join(sorted({verify.show(field, f["value"]) for f in now})) if value is None
                      else verify.show(field, value)).replace("_", " "),
            "conflict": len({str(f["value"]).lower() for f in facts}) > 1,
            "proof": [{"value": verify.show(field, f["value"]).replace("_", " "), "quote": f["quote"],
                       "source": store.SOURCE_NAME[f["source_type"]], "url": f["url"], "seen_at": f["seen_at"],
                       "in_use": f["id"] in in_use} for f in facts]})
    lost = [] if winner is None or h["id"] == winner["id"] else rank.why_lost(h, winner)
    return {"id": h["id"], "name": rank.name(h), "city": h["city"], "fresh": h["fresh"], "last_seen_at": h["last_seen_at"],
            "score": h["score"], "wish_match": h.get("wish_match"), "checks": h["checks"], "nice": h["nice"], "fields": fields, "lost_because": lost,
            "dropped": verify.dropped(h["checks"]), "has_broker_number": bool(h["broker_phone"]), "link": link_to(h),
            "merged": [{"other": p["other_id"], "reasons": p["reasons"]} for p in _live_merges(h["id"], pairs)],
            "maybe_same_as": sorted({p["other_id"] if p["kept_id"] == h["id"] else p["kept_id"] for p in pairs
                                     if p["decision"] == "possible_duplicate" and h["id"] in (p["kept_id"], p["other_id"])})}


def _live_merges(house_id: int, pairs: list[dict]) -> list[dict]:
    live = {}
    for p in pairs:
        if p["kept_id"] == house_id and p["decision"] != "possible_duplicate":
            live[p["other_id"]] = p
    return [p for p in live.values() if p["decision"] == "merged"]
