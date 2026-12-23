"""The orchestrator: one small loop that decides how to find more houses.

The AI chooses only what to search for. Code decides everything that must be right:
when a search is allowed, the limits, the must-have filter, the checks and the ranking.
Tool results sent back to the AI hold our own counts, never text from the web, so a web
page cannot talk to the agent.
"""
import json
import time

from app import connectors, ingest, llm, retrieve, web_search
from app.config import ENOUGH_MATCHES, MAX_AGENT_STEPS, MAX_WEB_SEARCHES, REQUEST_TIME_BUDGET
from app.models import Intent
from app.trace import step

PROMPT = f"""You find homes for sale in India by choosing web searches. You have at most {MAX_WEB_SEARCHES} searches.
Results are only titles and short descriptions, so aim for single flats, not index pages. Good queries name the BHK,
the locality or city, "flat for sale", and a price or floor. Call finish when there are enough houses."""


def _tool(name: str, about: str, **params) -> dict:
    return {"type": "function", "function": {"name": name, "description": about, "parameters": {
        "type": "object", "properties": params, "required": list(params)}}}


TOOLS = [
    _tool("search_store", "Count houses in our own database that match the buyer's must-haves."),
    _tool("search_web", "Search the web and add any single houses found to the database.",
          query={"type": "string", "description": "A short web search query"}),
    _tool("finish", "Stop searching."),
]


def fresh_count(intent: Intent) -> int:
    return sum(h["fresh"] for h in retrieve.matching_houses(intent))


def default_query(intent: Intent) -> str:
    m = intent.must_have
    parts = [f"{m.bhk[0]:g} BHK" if m.bhk else "", "flat for sale", m.localities[0] if m.localities else "", m.city or "",
             f"{m.max_price_inr / 100_000:g} lakh" if m.max_price_inr else ""]
    return " ".join(p for p in parts if p)


def search_web(query: str) -> dict:
    with step("search web") as s:
        s.note(query=query)
        source = connectors.WebSearch(query)
        ids = connectors.queue(source, delay=30)     # a safety net: if reading fails now, the worker does it later
        s.note(results=len(ids), from_cache=source.from_cache)
    saved = ingest.read_documents(ids)       # read now, because the buyer is waiting
    return {"results": len(ids), "single_houses_added": len(set(saved))}


def find_houses(intent: Intent, started: float) -> list[str]:
    """Make sure the store has enough fresh matches. Returns notes for the user."""
    with step("search our store") as s:
        count = fresh_count(intent)
        s.note(fresh_matches=count, enough=count >= ENOUGH_MATCHES)
    if count >= ENOUGH_MATCHES:
        return []

    searches, notes, ai = 0, [], llm.current()
    messages = [{"role": "system", "content": PROMPT},
                {"role": "user", "content": f"Requirements: {intent.model_dump_json()}\nFresh matches in our database: {count}"}]

    def out_of_time() -> bool:
        return time.monotonic() - started > REQUEST_TIME_BUDGET

    def web(query: str) -> dict:
        nonlocal searches
        if searches >= MAX_WEB_SEARCHES:
            return {"error": "search limit reached"}
        if fresh_count(intent) >= ENOUGH_MATCHES:
            return {"error": "there are already enough matches"}
        searches += 1
        try:
            return search_web(query) | {"fresh_matches_now": fresh_count(intent)}
        except (web_search.SearchUnavailable, llm.LLMError) as e:
            if str(e) not in notes:
                notes.append(str(e))
            return {"error": "search is not available"}

    if ai:
        for _ in range(MAX_AGENT_STEPS):
            if out_of_time() or notes:
                break
            try:
                with step("agent decides") as s:
                    reply = ai.chat(messages, s, tools=TOOLS)
                    s.note(tools=[c["name"] for c in reply.tool_calls])
            except llm.LLMError as e:
                notes.append(f"The AI could not choose searches ({e}), so a standard search was used.")
                break
            if not reply.tool_calls or any(c["name"] == "finish" for c in reply.tool_calls):
                break
            messages.append(reply.message)
            for c in reply.tool_calls:
                if c["name"] == "search_web":
                    result = web(str(c["args"].get("query", ""))[:300] or default_query(intent))
                elif c["name"] == "search_store":
                    result = {"fresh_matches": fresh_count(intent)}
                else:
                    result = {"error": "unknown tool"}
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(result)})
    if searches == 0 and not out_of_time():       # the "fewer than 5 = search the web" rule is not up to the AI
        web(default_query(intent))
    if out_of_time():
        notes.append("Stopped searching to answer quickly. There may be more houses.")
    return notes
