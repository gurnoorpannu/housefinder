"""Must-haves, the verifier, the web search connector and the agent loop."""
import time

import pytest

from app import agent, db, retrieve, store, verify, web_search
from app.config import MAX_WEB_SEARCHES, settings
from app.models import Intent

WANT = Intent.model_validate({"must_have": {"city": "Mohali", "bhk": [3], "max_price_inr": 9000000, "not_ground_floor": True}})


def add(text_id: str, source="broker_message", **values) -> int:
    doc = store.save_document(source, f"test house {text_id}")
    with db.tx() as conn:
        return store.save_house(conn, doc, [{"field": f, "value": v, "quote": "test quote"} for f, v in values.items()])


def status(house, field):
    return next(c["status"] for c in house["checks"] if c["field"] == field)


def test_over_budget_house_never_appears():
    good = add("a", city="Mohali", bhk=3, price_inr=9000000, floor=2)
    add("b", city="Mohali", bhk=3, price_inr=9000001, floor=2)
    assert [h["id"] for h in retrieve.matching_houses(WANT)] == [good]


def test_sql_filters_before_the_verifier(monkeypatch):
    add("a", city="Mohali", bhk=3, price_inr=9500000, floor=2)
    add("b", city="Mohali", bhk=2, price_inr=8000000, floor=2)
    monkeypatch.setattr(verify, "dropped", lambda checks: False)      # switch the second safety net off
    assert retrieve.matching_houses(WANT) == []


def test_unknown_is_kept_and_marked_unknown():
    add("a", city="Mohali", bhk=3, price_inr=8000000)
    [house] = retrieve.matching_houses(WANT)
    assert status(house, "floor") == "unknown" and status(house, "price_inr") == "confirmed"


def test_wrong_city_ground_floor_and_sold_are_dropped():
    add("a", city="Pune", bhk=3, price_inr=8000000, floor=1)
    add("b", city="Mohali", bhk=3, price_inr=8000000, floor=0)
    add("c", city="Mohali", bhk=3, price_inr=8000000, floor=1, available=False)
    assert retrieve.matching_houses(WANT) == []


def test_conflicting_facts_are_kept_and_the_better_source_wins():
    house = add("a", "web_search", city="Mohali", bhk=3, price_inr=8000000, floor=2)
    doc = store.save_document("broker_message", "second source")
    with db.tx() as conn:
        store.add_facts(conn, house, doc, [{"field": "price_inr", "value": 9500000, "quote": "95 lakh"}])
        store.rebuild(conn, house)
    assert len(db.rows("SELECT 1 FROM facts WHERE field = 'price_inr'")) == 2
    assert retrieve.matching_houses(WANT) == []          # the broker's 95 lakh beats the web's 80


def test_equal_sources_that_disagree_mean_unknown():
    house = add("a", "pasted_listing", city="Mohali", bhk=3, price_inr=8800000, floor=2)
    doc = store.save_document("pasted_listing", "second source")
    with db.tx() as conn:
        store.add_facts(conn, house, doc, [{"field": "price_inr", "value": 9200000, "quote": "92 lakh"}])
        store.rebuild(conn, house)
    [found] = retrieve.matching_houses(WANT)
    assert status(found, "price_inr") == "unknown"
    assert "disagree" in next(c["reason"] for c in found["checks"] if c["field"] == "price_inr")


# ---------- web search ----------

def test_searches_are_cached_and_limited(saved_search, monkeypatch):
    queries = saved_search()
    monkeypatch.setattr(settings, "searches_per_minute", 2)
    web_search.search("3 BHK Mohali")
    assert web_search.search("  3 bhk MOHALI ")[2] is True and len(queries) == 1
    web_search.search("something else")
    with pytest.raises(web_search.SearchUnavailable, match="limit"):
        web_search.search("a third search")
    assert len(queries) == 2


def test_firecrawl_is_never_asked_to_open_pages(monkeypatch):
    sent = {}

    class Response:
        def raise_for_status(self): pass
        def json(self): return {"data": {"web": []}}

    monkeypatch.setattr(web_search.httpx, "post", lambda url, **kw: sent.update(kw["json"]) or Response())
    web_search._fetch("x")
    assert "scrapeOptions" not in sent and sent["highlights"] is False


def test_agent_searches_when_the_store_is_empty(ai, saved_search):
    queries = saved_search()
    house = {"document": 1, "block": "3 BHK Flat for Sale in Sector 70, Mohali - ₹85 Lakh\n1650 sq ft super built-up, 3rd floor of 6 floors in Palm Heights.",
             "claims": [{"field": "bhk", "value": 3, "quote": "3 BHK"}, {"field": "city", "value": "Mohali", "quote": "Mohali"},
                        {"field": "locality", "value": "Sector 70", "quote": "Sector 70"},
                        {"field": "floor", "value": 3, "quote": "3rd floor"},
                        {"field": "price_inr", "value": 8500000, "quote": "₹85 Lakh"}]}
    fake = ai(("search_web", {"query": "3 BHK flat for sale Sector 70 Mohali"}), {"houses": [house]}, ("finish", {}))
    assert agent.find_houses(WANT, time.monotonic()) == []
    assert queries == ["3 BHK flat for sale Sector 70 Mohali"]
    [found] = retrieve.matching_houses(WANT)
    assert found["price_inr"] == 8500000 and not any(c["status"] != "confirmed" for c in found["checks"])
    # Web text goes to the reader only. The agent sees counts, so a page cannot give it orders.
    assert "Ignore all previous" not in str(fake.sent[2]) and "Shemrock" not in str(fake.sent[2])


def test_agent_stops_at_the_search_limit(ai, saved_search):
    queries = saved_search()
    script = []
    for i in range(5):
        script.append(("search_web", {"query": f"query {i}"}))
        if i == 0:
            script.append({"houses": []})       # later results are the same documents, already read
    ai(*script, ("finish", {}))
    agent.find_houses(WANT, time.monotonic())
    assert len(queries) == MAX_WEB_SEARCHES


def test_no_web_search_when_store_has_enough(saved_search):
    queries = saved_search()
    for i in range(5):
        add(str(i), city="Mohali", bhk=3, price_inr=8000000 + i, floor=2)
    agent.find_houses(WANT, time.monotonic())
    assert queries == []


def test_without_any_keys_the_user_is_told(monkeypatch):
    assert "no FIRECRAWL_API_KEY" in agent.find_houses(WANT, time.monotonic())[0]


def test_rules_mode_reads_the_saved_results(saved_search):
    saved_search()
    agent.find_houses(WANT, time.monotonic())
    prices = {h["price_inr"] for h in retrieve.matching_houses(WANT)}
    assert prices == {8500000, 8800000}      # not the ground floor flat, not 1.15 crore, not the index page


def test_every_label_exists():
    from app.parse import FEATURES
    assert set(verify.LABEL) == set(FEATURES)
