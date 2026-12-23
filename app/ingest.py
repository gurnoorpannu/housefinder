"""Saves the houses found in documents. Used by the background worker and by live web search."""
from app import db, embeddings, events, extract, resolver, store


def read_documents(document_ids: list[int], buyer_waiting: bool = False) -> list[int]:
    """Read documents that were not read yet. Returns the ids of the houses saved.

    Safe to call twice for the same document: the row lock plus processed_at make sure
    its houses are saved only once, even if the web app and the worker both try.
    """
    docs = db.rows("SELECT * FROM documents WHERE id = ANY(%s) AND processed_at IS NULL ORDER BY id", (document_ids,))
    if not docs:
        return []
    found, saved = extract.houses_in(docs, buyer_waiting), []       # slow AI call, so no transaction is open here
    for doc in docs:
        with db.tx() as conn:
            claimed = conn.execute(
                "UPDATE documents SET processed_at = now() WHERE id = %s AND processed_at IS NULL RETURNING id",
                (doc["id"],)).fetchone()
            if claimed:
                new = [store.save_house(conn, doc, facts) for facts in found[doc["id"]]]
                saved += [resolver.resolve(conn, house_id) for house_id in new]
                if embeddings.enabled():
                    for house_id in new:
                        events.add(conn, "embed", {"listing_id": house_id}, f"embed:{house_id}")
    return saved
