"""Firecrawl web search: result titles and descriptions only.

We never open the result pages. Property portals do not allow scraping, so:
  - "scrapeOptions" is never sent (sending it makes Firecrawl open every page), and
  - "highlights" is false. It is on by default and returns excerpts of the page itself.
"""
from datetime import datetime
from urllib.parse import urlsplit

import httpx

from app import db
from app.config import FRESH_HOURS, settings
from app.text import mask_phones, squash

TIMEOUT = 12       # seconds; on a slow day a search takes 8
URL = "https://api.firecrawl.dev/v2/search"


class SearchUnavailable(Exception):
    """No key, over the limit, or the service failed. The message is safe to show."""


def _fetch(query: str) -> list[dict]:
    r = httpx.post(URL, timeout=TIMEOUT, headers={"Authorization": f"Bearer {settings.firecrawl_api_key}"},
                   json={"query": query, "limit": 10, "sources": ["web"], "country": "IN", "highlights": False})
    r.raise_for_status()
    return [{"url": x["url"], "title": x.get("title") or "", "description": x.get("description") or ""}
            for x in (r.json().get("data") or {}).get("web") or [] if x.get("url")]


def from_site(url: str) -> bool:
    host, site = urlsplit(url).hostname or "", settings.search_site
    return not site or host == site or host.endswith("." + site)


def search(query: str) -> tuple[list[dict], datetime, bool]:
    """Returns (results, when the search really ran, whether it came from the cache)."""
    query = (f"site:{settings.search_site} " if settings.search_site else "") + mask_phones(query)[:300]
    key = squash(query)
    with db.tx() as conn:
        # The lock makes "count, then insert" safe when the web app and worker search together.
        conn.execute("SELECT pg_advisory_xact_lock(43)")
        hit = conn.execute(
            "SELECT results, requested_at FROM searches WHERE query_key = %s AND results IS NOT NULL"
            " AND requested_at > now() - make_interval(hours => %s) ORDER BY requested_at DESC LIMIT 1",
            (key, FRESH_HOURS)).fetchone()
        if hit:
            return hit["results"], hit["requested_at"], True
        if not settings.firecrawl_api_key:
            raise SearchUnavailable("Web search is off: there is no FIRECRAWL_API_KEY in .env.")
        used = conn.execute(
            "SELECT count(*) AS n FROM searches WHERE requested_at > now() - interval '1 minute'").fetchone()["n"]
        if used >= settings.searches_per_minute:
            raise SearchUnavailable("Web search limit reached for this minute. Try again shortly.")
        saved = conn.execute(
            "INSERT INTO searches (query_key) VALUES (%s) RETURNING id, requested_at", (key,)).fetchone()
    try:
        results = [r for r in _fetch(query) if from_site(r["url"])]      # do not rely on "site:" alone
    except httpx.HTTPStatusError as e:
        raise SearchUnavailable(f"Web search failed (error {e.response.status_code}).") from e
    except httpx.HTTPError as e:
        raise SearchUnavailable("Web search could not be reached.") from e
    db.run("UPDATE searches SET results = %s WHERE id = %s", (db.Jsonb(results), saved["id"]))
    return results, saved["requested_at"], False
