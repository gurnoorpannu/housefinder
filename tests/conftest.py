"""Tests use a real Postgres (its own database), a scripted AI and saved search results. No API keys."""
import json
import os
from pathlib import Path

import psycopg
import pytest

BASE = os.getenv("TEST_DATABASE_SERVER", "postgresql://housefinder:housefinder@127.0.0.1:5433")
os.environ["DATABASE_URL"] = f"{BASE}/housefinder_test"
for name in ("LLM_API_KEY", "LLM_BACKUP_API_KEY", "FIRECRAWL_API_KEY", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "ALLOWED_TEST_NUMBERS"):
    os.environ[name] = ""          # set before app.config loads .env, so real keys are never used
os.environ["SEARCH_SITE"] = ""       # saved results come from several websites; tests of the limit set it themselves
os.environ["CALL_PROVIDER"] = "simulated"

from app import db, llm, web_search  # noqa: E402
from app.config import settings  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session", autouse=True)
def database():
    with psycopg.connect(f"{BASE}/postgres", autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS housefinder_test WITH (FORCE)")
        conn.execute("CREATE DATABASE housefinder_test")
    db.apply_schema()
    yield
    db.close()


@pytest.fixture(autouse=True)
def clean(database):
    tables = [r["tablename"] for r in db.rows("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
    db.run(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE")
    yield
    llm.use(None)


class ScriptedAI(llm.LLM):
    """Gives prepared replies in the same JSON shape as the real API, so our parsing code runs too."""

    def __init__(self, *replies):
        self.replies, self.sent = list(replies), []

    def _post(self, payload: dict, service: llm.Service) -> dict:
        self.sent.append(payload)
        assert self.replies, "the scripted AI was asked more often than expected"
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, tuple):                   # ("search_web", {"query": ...}) = a tool call
            message = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": reply[0], "arguments": json.dumps(reply[1])}}]}
        else:
            message = {"role": "assistant", "content": reply if isinstance(reply, str) else json.dumps(reply)}
        return {"choices": [{"message": message}], "usage": {"prompt_tokens": 100, "completion_tokens": 20}}


@pytest.fixture
def ai():
    def start(*replies) -> ScriptedAI:
        fake = ScriptedAI(*replies)
        llm.use(fake)
        return fake
    return start


@pytest.fixture
def saved_search(monkeypatch):
    """Web search returns saved results from tests/fixtures. Records the queries."""
    queries = []

    def start(name: str = "search_mohali.json") -> list[str]:
        monkeypatch.setattr(settings, "firecrawl_api_key", "test-only")
        data = json.loads((FIXTURES / name).read_text())
        monkeypatch.setattr(web_search, "_fetch", lambda q: queries.append(q) or data)
        return queries
    return start
