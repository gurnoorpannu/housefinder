"""Where text about houses comes from. Every connector does one thing: return Items.

The rest of the system does not care which connector an Item came from, except for its
source_type, which decides whom to believe when facts disagree (see store.SOURCE_RANK).
"""
from datetime import datetime
from typing import NamedTuple, Protocol

from app import db, events, store, web_search


class Item(NamedTuple):
    source_type: str
    text: str
    url: str | None = None
    seen_at: datetime | None = None


class Connector(Protocol):
    def items(self) -> list[Item]: ...


class WebSearch:
    def __init__(self, query: str):
        self.query, self.from_cache = query, False

    def items(self) -> list[Item]:
        results, when, self.from_cache = web_search.search(self.query)
        return [Item("web_search", f"{r['title']}\n{r['description']}", r["url"], when) for r in results]


class PastedText:
    """A broker's WhatsApp message, or listing text the user copied."""

    def __init__(self, source_type: str, text: str, city: str | None = None, url: str | None = None):
        # A city typed by the user becomes part of the text, so it can be quoted as proof like anything else.
        header = f"City (added by the user): {city.strip()}\n" if city and city.strip() else ""
        self.item = Item(source_type, header + text.strip(), url)

    def items(self) -> list[Item]:
        return [self.item]


def queue(connector: Connector, delay: int = 0) -> list[int]:
    """Save a connector's text as documents and let the background worker read them, after `delay` seconds.

    One transaction: a document is never saved without its place in the queue.
    """
    items, ids = connector.items(), []         # the web search happens here, before the transaction opens
    with db.tx() as conn:
        for item in items:
            doc_id = store.save_document_in(conn, *item)["id"]
            events.add(conn, "document", {"document_id": doc_id}, f"document:{doc_id}", delay)
            ids.append(doc_id)
    return ids
