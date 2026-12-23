"""All settings, read once from .env. Nothing here is ever printed."""
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _numbers() -> frozenset[str]:
    raw = os.getenv("ALLOWED_TEST_NUMBERS", "")
    return frozenset(n.strip() for n in raw.split(",") if n.strip())


@dataclass
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL", "postgresql://housefinder:housefinder@127.0.0.1:5433/housefinder")
    # Main AI (Groq) and a backup from another company (Gemini). Both speak the same OpenAI-style API.
    llm_api_key: str = field(default=os.getenv("LLM_API_KEY", ""), repr=False)
    llm_base_url: str = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
    llm_model: str = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")
    llm_second_model: str = os.getenv("LLM_SECOND_MODEL", "openai/gpt-oss-20b")     # same key; Groq limits each model separately. Empty = off
    llm_backup_api_key: str = field(default=os.getenv("LLM_BACKUP_API_KEY", ""), repr=False)     # empty = no backup
    llm_backup_base_url: str = os.getenv("LLM_BACKUP_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")
    llm_backup_model: str = os.getenv("LLM_BACKUP_MODEL", "gemini-3.5-flash-lite")
    llm_reasoning_effort: str = os.getenv("LLM_REASONING_EFFORT", "low")
    embedding_model: str = os.getenv("EMBEDDING_MODEL", "gemini-embedding-001")
    firecrawl_api_key: str = field(default=os.getenv("FIRECRAWL_API_KEY", ""), repr=False)
    search_site: str = os.getenv("SEARCH_SITE", "99acres.com")       # only homes from this website; empty = the whole web
    searches_per_minute: int = int(os.getenv("SEARCHES_PER_MINUTE", "10"))
    call_provider: str = os.getenv("CALL_PROVIDER", "simulated")
    allowed_test_numbers: frozenset[str] = _numbers()
    twilio_account_sid: str = field(default=os.getenv("TWILIO_ACCOUNT_SID", ""), repr=False)
    twilio_auth_token: str = field(default=os.getenv("TWILIO_AUTH_TOKEN", ""), repr=False)
    twilio_from_number: str = os.getenv("TWILIO_FROM_NUMBER", "")
    public_base_url: str = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")


settings = Settings()

# Limits, in one place so they are easy to find and explain.
FRESH_HOURS = 24            # a listing seen in this window counts as fresh
ENOUGH_MATCHES = 5          # fewer matches than this after the first web search = one more search
MAX_AGENT_STEPS = 6
MAX_WEB_SEARCHES = 2
REQUEST_TIME_BUDGET = 6.0   # seconds; after this the agent starts no new step (target total: 15)
