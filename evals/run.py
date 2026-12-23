"""Evals: uv run python -m evals.run            (20 requests, used while building)
       uv run python -m evals.run holdout    (10 requests, never used to improve the code)

15 made-up houses go through the real pipeline (queue, reader, checks), then 20 requests are asked.
Answers are compared with `truth` in houses.json, written by hand, never with our own database.
Web search is off so that runs can be compared. Each set has its own database, so both can run at the same time.
Without LLM_API_KEY it measures the simple text rules, and says so.
"""
import json
import os
import statistics
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import psycopg

from app import config

HERE = Path(__file__).parent
SERVER = config.settings.database_url.rsplit("/", 1)[0]
DATABASE = "housefinder_eval" + ("_holdout" if "holdout" in sys.argv else "")
config.settings.database_url = f"{SERVER}/{DATABASE}"
config.settings.firecrawl_api_key = ""

from app import chat, connectors, db, events, llm  # noqa: E402
from app.models import Intent  # noqa: E402

AI_CALLS_PER_MINUTE = 6        # free plans allow little; over the limit the rules would answer and the AI would not be measured
EMPTY = Intent().must_have.model_dump()


def truth_allows(must: dict, house: dict) -> bool:
    """Our own simple judge, separate from the app's verifier: does the real house break a must-have?"""
    def bad(field, test):
        return field in house and not test(house[field])
    return not (
        house.get("available") is False
        or bad("city", lambda v: v == must["city"])
        or must.get("localities") and bad("locality", lambda v: v in must["localities"])
        or must.get("bhk") and bad("bhk", lambda v: v in must["bhk"])
        or must.get("max_price_inr") and bad("price_inr", lambda v: v <= must["max_price_inr"])
        or must.get("min_price_inr") and bad("price_inr", lambda v: v >= must["min_price_inr"])
        or must.get("min_area_sqft") and bad("area_sqft", lambda v: v >= must["min_area_sqft"])
        or must.get("not_ground_floor") and bad("floor", lambda v: v != 0)
        or must.get("min_floor") is not None and bad("floor", lambda v: v >= must["min_floor"])
        or any(bad(f, lambda v: v is True) for f in must.get("features", [])))


def load_houses(houses: list[dict]) -> dict[int, dict]:
    """Returns listing id -> the hand-written house."""
    by_doc = {}
    for h in houses:
        [doc] = connectors.queue(connectors.PastedText("broker_message", h["text"]))
        by_doc[doc] = h
    while db.row("SELECT 1 FROM events WHERE status IN ('queued', 'working')"):
        if not events.work_once():
            time.sleep(0.5)                       # an event is waiting to be tried again
    pairs = db.rows("SELECT DISTINCT coalesce(l.merged_into, l.id) AS id, f.document_id FROM facts f JOIN listings l ON l.id = f.listing_id")
    return {p["id"]: by_doc[p["document_id"]] for p in pairs}


class PacedAI(llm.LLM):
    """The real AI, asked no faster than the free plan allows. The waiting is left out of the measured times."""
    waited, _next = 0.0, 0.0

    def _post(self, payload: dict, service: llm.Service) -> dict:
        pause = max(0.0, PacedAI._next - time.monotonic())
        time.sleep(pause)
        PacedAI.waited += pause
        PacedAI._next = time.monotonic() + 60 / AI_CALLS_PER_MINUTE
        return super()._post(payload, service)


def ask_app(ask: dict) -> tuple[dict, list[float]]:
    """Send the messages of one request, in order. Returns the last answer and the time of each message."""
    chat_id, times, result = None, [], {}
    for text in ask["say"]:
        start, waited = time.perf_counter(), PacedAI.waited
        result = chat.results(chat.handle_message(text, chat_id))
        times.append(time.perf_counter() - start - (PacedAI.waited - waited))
        chat_id = result["chat_id"]
    return result, times


def who_answered() -> str:
    """The main model, the backup model or the rules? Counted from the trace of every step that uses the AI."""
    n = db.row("""SELECT count(*) AS steps, count(*) FILTER (WHERE detail ? 'backup_ai') AS backup,
                         count(*) FILTER (WHERE error IS NOT NULL OR detail ? 'ai_failed') AS failed
                  FROM trace_steps WHERE name IN ('understand request', 'read houses from text', 'agent decides')""")
    return (f"{n['steps']} AI steps: {n['steps'] - n['backup'] - n['failed']} by {config.settings.llm_model}, {n['backup']} by the backup"
            f" {config.settings.llm_backup_model}, {n['failed']} failed (then rules or a retry)")


def main() -> None:
    houses = json.loads((HERE / "houses.json").read_text())
    held_out = "holdout" in sys.argv
    asks = json.loads((HERE / ("holdout.json" if held_out else "requests.json")).read_text())
    with psycopg.connect(f"{SERVER}/postgres", autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {DATABASE}")
    db.apply_schema()
    if llm.current():
        llm.use(PacedAI())
    known = load_houses(houses)

    fields_right = fields_all = pairs_right = pairs_all = violations = shown_all = claims = unsourced = asked_right = asked_all = 0
    times, failures = [], []
    answers = [ask_app(ask) for ask in asks]
    for ask, (result, took) in zip(asks, answers):
        times += took
        got = result["intent"]
        problems = []
        if "ask" in ask:
            asked_all += 1
            if result["status"] == "needs_answer" and got["missing_info"] == ask["ask"]:
                asked_right += 1
            else:
                problems.append(f"should ask for {ask['ask']}, got {got['missing_info']}")
            if problems:
                failures.append((ask, problems))
            continue

        want = EMPTY | ask["must"]
        for field in EMPTY:                       # every must-have field, so an invented one is caught too
            a, b = want[field], got["must_have"][field]
            same = sorted(map(str.lower, a)) == sorted(map(str.lower, b)) if field in ("localities", "features") else a == b
            if a or b:                            # fields that are rightly empty would only flatter the score
                fields_all += 1
                fields_right += same
            if not same:
                problems.append(f"{field}: wanted {a}, got {b}")
        if sorted(ask.get("nice", [])) != sorted(got["nice_to_have"]["features"]):
            problems.append(f"nice_to_have: wanted {ask.get('nice', [])}, got {got['nice_to_have']['features']}")

        shown = {h["id"]: h for h in result.get("houses", []) if not h["dropped"]}
        for house_id, house in known.items():     # was each house rightly shown or rightly hidden?
            right = truth_allows(ask["must"], house["truth"])
            pairs_all += 1
            pairs_right += right == (house_id in shown)
            if right != (house_id in shown):
                problems.append(f"{house['key']} should be {'shown' if right else 'hidden'}")
        for house_id, h in shown.items():
            shown_all += 1
            violations += not truth_allows(ask["must"], known[house_id]["truth"])
            for f in h["fields"]:
                claims += 1
                sources = [db.row("SELECT masked_text FROM documents d JOIN facts f ON f.document_id = d.id"
                                  " WHERE f.quote = %s AND f.field = %s", (p["quote"], f["field"])) for p in f["proof"]]
                unsourced += not sources or any(not s or p["quote"].lower() not in s["masked_text"].lower()
                                                for s, p in zip(sources, f["proof"]))
        if problems:
            failures.append((ask, problems))

    wrong_facts = [(h["key"], f["field"], f["value"]) for i, h in known.items() for f in db.rows(
        "SELECT field, value FROM facts WHERE listing_id = %s", (i,))
        if f["field"] in h["truth"] and f["value"] != h["truth"][f["field"]]]
    reader = f"AI ({config.settings.llm_model})" if llm.current() else "simple text rules (no LLM_API_KEY, so the AI was NOT measured)"
    slow = sum(t > 15 for t in times)
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=HERE).stdout.strip()
    lines = [
        f"# Eval report, {date.today()}" + (" (held-out requests)" if held_out else ""), "",
        f"- Read by: **{reader}**", *([f"- {who_answered()}"] if llm.current() else []), f"- Code: after commit {commit or 'unknown'}",
        f"- Data: {len(houses)} made-up houses, {len(asks)} requests. Web search was off.", "",
        "| Measure | Result | Target |", "|---|---|---|",
        f"| Houses rightly shown or hidden (filter accuracy) | {pairs_right}/{pairs_all} = {pairs_right / pairs_all:.1%} | |",
        f"| Must-have fields understood | {fields_right}/{fields_all} = {fields_right / fields_all:.1%} | |",
        f"| Asked for missing city or budget | {asked_right}/{asked_all} | {asked_all}/{asked_all} |",
        f"| Must-have violations among {shown_all} shown houses | {violations} | 0 |",
        f"| Claims without a source, of {claims} | {unsourced} | 0 |",
        f"| Houses read from the texts | {len(known)}/{len(houses)} | |",
        f"| Wrong facts saved | {len(wrong_facts)} | 0 |",
        f"| Median time per message | {statistics.median(times) * 1000:.0f} ms | |",
        f"| Requests over 15 seconds | {slow} | 0 |", "",
        "## What went wrong", ""]
    for ask, problems in failures:
        lines += [f"- Request {ask['id']}, \"{' / '.join(ask['say'])}\""] + [f"  - {p}" for p in problems]
    lines += [f"- Wrong fact: {w}" for w in wrong_facts] or ([] if failures else ["Nothing."])
    report = "\n".join(lines) + "\n"
    out = HERE / "results" / (("ai" if llm.current() else "rules") + ("_holdout" if held_out else "") + ".md")
    out.parent.mkdir(exist_ok=True)
    out.write_text(report)
    print(report + f"\nSaved to {os.path.relpath(out)}")
    db.close()
    sys.exit(1 if violations or unsourced else 0)


if __name__ == "__main__":
    main()
