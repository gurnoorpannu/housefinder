"""Finds homes on the internet for one request.

Code always does the first web search itself, for every request. If that gives too few homes, a small
loop lets the AI choose one more, different search. If it gives none, code searches once without the budget
and once without the BHK, so that the page can show the closest homes. Code decides everything that must be right:
the limits, the must-have filter, the checks and the ranking.
The AI in the loop sees only our own counts, never text from the web, so a web page cannot talk to it.
"""
import contextvars
import json
import time
from concurrent.futures import ThreadPoolExecutor

from app import connectors, ingest, llm, retrieve, web_search
from app.config import ENOUGH_MATCHES, MAX_AGENT_STEPS, MAX_WEB_SEARCHES, REQUEST_TIME_BUDGET
from app.models import Intent
from app.trace import step

PROMPT = """You find homes for sale in India by choosing web searches. One search was done and gave too few homes.
Choose a different one. Results are only titles and short descriptions, so aim for single flats, not index pages.
Good queries name the BHK, a locality in the city, "flat for sale", and a price or floor. Call finish when it is not worth another try."""


def _tool(name: str, about: str, **params) -> dict:
    return {"type": "function", "function": {"name": name, "description": about, "parameters": {
        "type": "object", "properties": params, "required": list(params)}}}


TOOLS = [
    _tool("search_web", "Search the web and add any single houses found to the database.",
          query={"type": "string", "description": "A short web search query"}),
    _tool("finish", "Stop searching."),
]


def fresh_count(intent: Intent) -> int:
    """Homes seen in the last 24 hours that break no must-have."""
    return sum(h["fresh"] for h in retrieve.matching_houses(intent))


def default_query(intent: Intent) -> str:
    m = intent.must_have
    parts = [f"{m.bhk[0]:g} BHK" if m.bhk else "", "flat for sale", m.localities[0] if m.localities else "", m.city or "",
             f"{m.max_price_inr / 100_000:g} lakh" if m.max_price_inr else ""]
    return " ".join(p for p in parts if p)


def wider_queries(intent: Intent) -> list[str]:
    """For when nothing fits: once without the budget, once without the BHK. This finds near misses worth showing."""
    out = []
    for forget in ("max_price_inr", "bhk"):
        wider = intent.model_copy(deep=True)
        setattr(wider.must_have, forget, [] if forget == "bhk" else None)
        out.append(default_query(wider))
    return [q for q in dict.fromkeys(out) if q != default_query(intent)]


def _fetch(query: str) -> list[int]:
    with step("search web") as s:
        s.note(query=query)
        source = connectors.WebSearch(query)
        ids = connectors.queue(source, delay=30)     # a safety net: if reading fails now, the worker does it later
        s.note(results=len(ids), from_cache=source.from_cache)
    return ids


def search_web(*queries: str) -> dict:
    """Several queries are searched at the same time and read together."""
    with ThreadPoolExecutor(len(queries)) as pool:       # copy_context: so that the threads write to this request's trace
        found = [pool.submit(contextvars.copy_context().run, _fetch, q) for q in queries]
    failed = [f.exception() for f in found if f.exception()]
    if len(failed) == len(found):
        raise failed[0]
    ids = sorted({i for f in found if not f.exception() for i in f.result()})      # one slow search must not lose the other
    saved = ingest.read_documents(ids, buyer_waiting=True)       # read now, because the buyer is waiting
    return {"results": len(ids), "single_houses_added": len(set(saved))} | ({"searches_failed": len(failed)} if failed else {})


def find_houses(intent: Intent, started: float) -> list[str]:
    """Search the internet for this request. Returns notes for the user."""
    searches, notes = 0, []

    def web(*queries: str) -> dict:
        nonlocal searches
        if searches >= MAX_WEB_SEARCHES:
            return {"error": "search limit reached"}
        searches += len(queries)
        try:
            return search_web(*queries) | {"matching_homes_now": fresh_count(intent)}
        except (web_search.SearchUnavailable, llm.LLMError) as e:
            notes.append(str(e))
            return {"error": "search is not available"}

    def out_of_time() -> bool:
        return time.monotonic() - started > REQUEST_TIME_BUDGET

    first = default_query(intent)
    found = web(first)                       # always, whatever is already saved
    if not notes and not retrieve.matching_houses(intent):
        web(*wider_queries(intent))          # nothing fits: look for near misses instead of asking the AI for ideas
        return notes
    ai = llm.current()
    messages = [{"role": "system", "content": PROMPT},
                {"role": "user", "content": f"Requirements: {intent.model_dump_json()}\nSearch done: {first}\nResult: {json.dumps(found)}"}]
    for _ in range(MAX_AGENT_STEPS if ai else 0):
        if notes or searches >= MAX_WEB_SEARCHES or fresh_count(intent) >= ENOUGH_MATCHES:
            break
        if out_of_time():
            break
        try:
            with step("agent decides") as s:
                reply = ai.chat(messages, s, tools=TOOLS)
                s.note(tools=[c["name"] for c in reply.tool_calls])
        except llm.LLMError:
            break                            # the first search is already done, so the buyer still gets homes
        if not reply.tool_calls or any(c["name"] == "finish" for c in reply.tool_calls):
            break
        if out_of_time():                    # choosing took long; a second search would keep the buyer waiting
            break
        messages.append(reply.message)
        for c in reply.tool_calls:
            result = web(str(c["args"].get("query", ""))[:300] or first) if c["name"] == "search_web" else {"error": "unknown tool"}
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(result)})
    if ai and not notes and searches < MAX_WEB_SEARCHES and out_of_time():
        notes.append("Stopped after one search to answer quickly. There may be more homes.")
    return notes
