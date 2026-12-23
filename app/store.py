"""Saves documents, houses and facts, and works out each house's current values."""
import hashlib
import json
import re
import unicodedata
from datetime import datetime

from app import db
from app.config import settings
from app.parse import clean_place
from app.text import find_phone, mask_phones, squash

# When sources disagree, the one closest to the house wins. The others are still kept and shown.
SOURCE_RANK = {"call_transcript": 4, "broker_message": 3, "pasted_listing": 2, "web_search": 1}
SOURCE_NAME = {"call_transcript": "Broker call", "broker_message": "Broker message",
               "pasted_listing": "Pasted listing", "web_search": "Web search"}
COLUMNS = ("city", "locality", "building", "unit", "bhk", "area_sqft", "area_type", "price_inr", "floor", "available",
           "rate_sqft", "bathrooms")


def save_document(source_type: str, text: str, url: str | None = None, seen_at: datetime | None = None) -> dict:
    with db.tx() as conn:
        return save_document_in(conn, source_type, text, url, seen_at)


def save_document_in(conn, source_type: str, text: str, url: str | None = None, seen_at: datetime | None = None) -> dict:
    """Save raw text once. The same text again only updates when it was last seen.

    Phone numbers are cut out here, before anything else (the AI, traces) sees the text.
    """
    text = unicodedata.normalize("NFKC", text)       # styled letters (WhatsApp bold, "𝟗𝟎 𝐋𝐚𝐤𝐡") become normal ones
    text = re.sub(r"(\d{1,2}(?:,\d{2})+,\d{3})(?=\d\s*BHK)", r"\1 ", text)      # OLX glues them: "42,00,0001 BHK"
    phone, masked = find_phone(text), mask_phones(text).strip()
    key = hashlib.sha256("|".join([source_type, url or "", phone or "", squash(masked)]).encode()).hexdigest()
    doc = conn.execute(
        "INSERT INTO documents (source_type, url, masked_text, contact_phone, content_hash, first_seen_at, last_seen_at)"
        " VALUES (%(t)s, %(u)s, %(m)s, %(p)s, %(k)s, coalesce(%(at)s, now()), coalesce(%(at)s, now()))"
        " ON CONFLICT (content_hash) DO UPDATE SET last_seen_at = greatest(documents.last_seen_at, excluded.last_seen_at)"
        " RETURNING *", {"t": source_type, "u": url, "m": masked, "p": phone, "k": key, "at": seen_at}).fetchone()
    conn.execute(
        "UPDATE listings SET last_seen_at = greatest(last_seen_at, %s) WHERE id IN"
        " (SELECT coalesce(l.merged_into, l.id) FROM facts f JOIN listings l ON l.id = f.listing_id WHERE f.document_id = %s)",
        (doc["last_seen_at"], doc["id"]))
    return doc


def add_facts(conn, listing_id: int, doc: dict, facts: list[dict]) -> None:
    for f in facts:
        conn.execute(
            "INSERT INTO facts (listing_id, document_id, field, value, quote, seen_at) VALUES (%s, %s, %s, %s, %s, %s)"
            " ON CONFLICT DO NOTHING",
            (listing_id, doc["id"], f["field"], db.Jsonb(f["value"]), f["quote"], doc["last_seen_at"]))


def save_house(conn, doc: dict, facts: list[dict]) -> int:
    listing_id = conn.execute("INSERT INTO listings (broker_phone, last_seen_at) VALUES (%s, %s) RETURNING id",
                              (doc["contact_phone"], doc["last_seen_at"])).fetchone()["id"]
    add_facts(conn, listing_id, doc, facts)
    rebuild(conn, listing_id)
    return listing_id


FACTS_SQL = """
SELECT f.id, coalesce(l.merged_into, l.id) AS house_id, f.listing_id, f.field, f.value, f.quote, f.seen_at,
       d.id AS document_id, d.source_type, d.url, d.contact_phone, d.masked_text
FROM facts f JOIN listings l ON l.id = f.listing_id JOIN documents d ON d.id = f.document_id
WHERE coalesce(l.merged_into, l.id) = ANY(%s)
  AND (d.source_type <> 'web_search' OR %s = '' OR d.url LIKE '%%://' || %s || '/%%' OR d.url LIKE '%%://%%.' || %s || '/%%') ORDER BY f.seen_at DESC, f.id DESC"""


def facts_for(conn, house_ids: list[int]) -> dict[int, dict[str, list[dict]]]:
    """house id -> field -> facts, newest first, including facts from merged duplicates."""
    out: dict[int, dict[str, list[dict]]] = {i: {} for i in house_ids}
    for f in conn.execute(FACTS_SQL, (house_ids, *[settings.search_site] * 3)).fetchall():
        out[f["house_id"]].setdefault(f["field"], []).append(f)
    return out


def current(facts: list[dict]) -> list[dict]:
    """The facts that count now for one field: best source type, newest per person or page.

    More than one different value left means equal sources disagree.
    """
    if not facts:
        return []
    best = max(SOURCE_RANK[f["source_type"]] for f in facts)
    if best == SOURCE_RANK["call_transcript"]:            # the newest call replaces older calls
        return [max((f for f in facts if f["source_type"] == "call_transcript"), key=lambda f: (f["seen_at"], f["id"]))]
    newest: dict = {}
    for f in facts:
        if SOURCE_RANK[f["source_type"]] == best:
            who = f["contact_phone"] or f["url"] or f["document_id"]
            if who not in newest or (f["seen_at"], f["id"]) > (newest[who]["seen_at"], newest[who]["id"]):
                newest[who] = f
    return list(newest.values())


def agreed(facts: list[dict]):
    """The one value the current facts agree on, or None. Place names may be spelled differently."""
    values = {json.dumps(clean_place(f["value"]) if isinstance(f["value"], str) and f["field"] != "area_type" else f["value"])
              for f in facts}
    return facts[0]["value"] if len(values) == 1 else None


def rebuild(conn, house_id: int) -> None:
    """Recalculate the listings row from its facts. Facts are the truth; this row is a summary."""
    facts = facts_for(conn, [house_id])[house_id]
    values = {c: agreed(current(facts.get(c, []))) for c in COLUMNS}
    sets = ", ".join(f"{c} = %({c})s" for c in COLUMNS)
    conn.execute(f"UPDATE listings SET {sets} WHERE id = %(id)s", {**values, "id": house_id})
