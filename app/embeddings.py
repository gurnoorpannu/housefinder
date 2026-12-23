"""Optional: compares vague wishes ("peaceful area") with listing texts by meaning.

This only moves a house up or down the list. A similar meaning is never proof, so it can
never confirm a must-have or appear as a fact.
"""
import httpx

from app import db, llm
from app.config import settings
from app.trace import step


def _fetch(text: str) -> list[float]:
    service = llm.services()[-1]           # the backup if there is one: Groq has no embeddings
    r = httpx.post(service.base_url.rstrip("/") + "/embeddings", timeout=8,
                   headers={"Authorization": f"Bearer {service.api_key}"},
                   json={"model": settings.embedding_model, "input": text})
    r.raise_for_status()
    return r.json()["data"][0]["embedding"]


def enabled() -> bool:
    return bool(settings.llm_api_key and settings.embedding_model)


def embed_listing(listing_id: int) -> None:
    """Run by the worker after a house was saved."""
    if not enabled():
        return
    house = db.row("SELECT coalesce(merged_into, id) AS id FROM listings WHERE id = %s", (listing_id,))["id"]
    texts = db.rows("SELECT DISTINCT d.masked_text FROM documents d JOIN facts f ON f.document_id = d.id"
                    " JOIN listings l ON l.id = f.listing_id WHERE coalesce(l.merged_into, l.id) = %s", (house,))
    with step("embed listing"):
        vector = _fetch("\n".join(t["masked_text"] for t in texts)[:6000])
    db.run("INSERT INTO listing_vectors (listing_id, model, embedding) VALUES (%s, %s, %s::vector)"
           " ON CONFLICT (listing_id) DO UPDATE SET model = excluded.model, embedding = excluded.embedding",
           (house, settings.embedding_model, str(vector)))


def save_wishes(request_id: int, wishes: list[str]) -> str | None:
    """Embed the wishes once per request. Returns a note for the user if that was not possible."""
    if not wishes:
        return None
    said = " and ".join(f'"{w}"' for w in wishes)
    if not enabled():
        return f"I could not use {said}: comparing vague wishes needs an AI key."
    try:
        with step("embed wishes"):
            vector = _fetch(", ".join(wishes))
    except httpx.HTTPError:
        return f"I could not use {said} this time: the AI service did not answer."
    db.run("UPDATE requests SET wish_vector = %s::vector WHERE id = %s", (str(vector), request_id))
    return None


def matches(request_id: int, listing_ids: list[int]) -> dict[int, float]:
    """listing id -> similarity from 0 to 1. Empty when there are no wishes."""
    found = db.rows(
        "SELECT v.listing_id, 1 - (v.embedding <=> r.wish_vector) AS likeness FROM listing_vectors v, requests r"
        " WHERE r.id = %s AND r.wish_vector IS NOT NULL AND v.listing_id = ANY(%s) AND v.model = %s"
        " AND vector_dims(v.embedding) = vector_dims(r.wish_vector)", (request_id, listing_ids, settings.embedding_model))
    return {f["listing_id"]: min(1.0, max(0.0, f["likeness"])) for f in found}
