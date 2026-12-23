"""Must-haves, the verifier, the web search connector and the agent loop."""
import time

import pytest

from app import agent, chat, db, retrieve, store, verify, web_search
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


def test_first_search_is_done_by_code_and_the_second_by_the_ai(ai, saved_search):
    queries = saved_search()
    house = {"document": 1, "block": "3 BHK Flat for Sale in Sector 70, Mohali - ₹85 Lakh\n1650 sq ft super built-up, 3rd floor of 6 floors in Palm Heights.",
             "claims": [{"field": "bhk", "value": 3, "quote": "3 BHK"}, {"field": "city", "value": "Mohali", "quote": "Mohali"},
                        {"field": "locality", "value": "Sector 70", "quote": "Sector 70"},
                        {"field": "floor", "value": 3, "quote": "3rd floor"},
                        {"field": "price_inr", "value": 8500000, "quote": "₹85 Lakh"}]}
    fake = ai({"houses": [house]}, ("search_web", {"query": "3 BHK flat for sale Sector 70 Mohali"}))
    assert agent.find_houses(WANT, time.monotonic()) == []
    assert queries == [agent.default_query(WANT), "3 BHK flat for sale Sector 70 Mohali"]
    [found] = retrieve.matching_houses(WANT)
    assert found["price_inr"] == 8500000 and not any(c["status"] != "confirmed" for c in found["checks"])
    # Web text goes to the reader only. The agent sees counts, so a page cannot give it orders.
    assert "Ignore all previous" not in str(fake.sent[1]) and "Shemrock" not in str(fake.sent[1])


def test_agent_stops_at_the_search_limit(ai, saved_search):
    queries = saved_search()
    add("one match", city="Mohali", bhk=3, price_inr=8000000, floor=2)       # few homes, so the AI is asked for ideas
    ai({"houses": []}, *[("search_web", {"query": f"query {i}"}) for i in range(5)])
    agent.find_houses(WANT, time.monotonic())
    assert len(queries) == MAX_WEB_SEARCHES


def test_the_internet_is_searched_even_when_homes_are_saved(saved_search):
    queries = saved_search()
    for i in range(5):
        add(str(i), city="Mohali", bhk=3, price_inr=8000000 + i, floor=2)
    agent.find_houses(WANT, time.monotonic())
    assert queries == [agent.default_query(WANT)]        # one search; no second one is needed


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


# ---------- index pages: several homes in one search result (found with the first real search) ----------

INDEX = {"title": "3 BHK Flats Between 80 Lakhs to 1 Crore in Mohali",
         "text": "3 BHK Flat for Sale in Sector 91, Mohali. Sector 91, Mohali · ₹ 84 L · 1650 · 6th of 11 Floors ; "
                 "3 BHK Flat for Sale in Rose Enclave, Mohali. ... 3 BHK Villa for Sale in Sector 92 Mohali | 90 Sq. Yards. Price"}


def read_web(title, text, url="https://example.com/list"):
    doc = store.save_document("web_search", f"{title}\n{text}", url)
    from app import ingest
    return [db.row("SELECT * FROM listings WHERE id = %s", (i,)) for i in ingest.read_documents([doc["id"]])]


def test_homes_on_an_index_page_are_never_mixed():
    first, second = read_web(INDEX["title"], INDEX["text"])
    assert (first["locality"], first["price_inr"], first["floor"], first["building"]) == ("Sector 91", 8400000, 6, None)
    assert (second["locality"], second["price_inr"], second["area_sqft"]) == ("Sector 92", None, 810)


def test_summary_sentence_of_an_index_page_is_skipped():
    [house] = read_web("3 BHK Flats under 90 Lakhs in Sector 93 Mohali",
                       "Find over 5 3 BHK Flats for sale in Sector 93 Mohali under 90 Lakhs. ₹84.5 Lac 3 BHK. Ready to Move Airport Road. size 1700sqft.")
    assert (house["price_inr"], house["area_sqft"], house["locality"], house["city"]) == (8450000, 1700, "Airport Road", "Mohali")


def test_a_piece_with_two_homes_is_refused_even_if_the_ai_reads_it(ai):
    fake = ai()           # any AI call would fail: code refuses the text first
    assert read_web("3 BHK in Mohali", "3 BHK Sector 91 at 84 lakh, 3 BHK Sector 92 at 88 lakh") == [] and fake.sent == []


def test_two_homes_from_the_same_index_page_do_not_merge():
    read_web("3 BHK Flats in Mohali", "3 BHK Flat Sector 91 Mohali, 1650 sq ft")
    read_web("3 BHK Flats in Mohali", "3 BHK Flat Sector 91 Mohali, ₹ 84 L")
    assert len(db.rows("SELECT 1 FROM listings WHERE merged_into IS NULL")) == 2


def test_styled_letters_are_read_as_normal_ones():
    doc = store.save_document("broker_message", "𝟑 𝐁𝐇𝐊 at 𝟖𝟓 𝐋𝐚𝐤𝐡")
    assert doc["masked_text"] == "3 BHK at 85 Lakh"


def test_empty_result_says_the_internet_was_searched(saved_search):
    saved_search()
    r = chat.results(chat.handle_message("1 BHK in Bengaluru under 1 lakh"))["recommendation"]
    assert r["kind"] == "none" and "searched the internet" in r["text"]
    assert "change your requirements" in r["advice"]


def test_empty_result_does_not_claim_a_search_that_failed():
    r = chat.results(chat.handle_message("1 BHK in Bengaluru under 1 lakh"))["recommendation"]      # no Firecrawl key in tests
    assert "could not search the internet" in r["text"]


# ---------- nothing fits: the closest homes ----------

def close_to(text):
    r = chat.results(chat.handle_message(text))
    assert r["recommendation"]["kind"] == "none" and not r["houses"]
    return [(h["name"], h["changes"]) for h in r["close_matches"]]


def test_closest_homes_say_what_to_change():
    add("a", city="Bengaluru", bhk=1, price_inr=5800000, building="Near Budget", floor=2)
    add("b", city="Bengaluru", bhk=2, price_inr=4900000, building="Other Size", floor=2)
    add("c", city="Bengaluru", bhk=3, price_inr=9000000, building="Two Changes", floor=2)
    add("d", city="Mohali", bhk=1, price_inr=4000000, building="Other City", floor=2)
    add("e", city="Bengaluru", bhk=1, price_inr=5500000, building="Sold", available=False)
    assert close_to("1 BHK in Bengaluru under 50 lakh") == [
        ("1 BHK, Near Budget", ["Raise your budget by ₹8 lakh, to ₹58 lakh"]),
        ("2 BHK, Other Size", ["Choose 2 BHK instead of 1 BHK"]),
        ("3 BHK, Two Changes", ["Choose 3 BHK instead of 1 BHK", "Raise your budget by ₹40 lakh, to ₹90 lakh"])]


def test_no_near_misses_when_something_fits():
    add("fits", city="Mohali", bhk=3, price_inr=8000000, floor=2)
    add("too dear", city="Mohali", bhk=3, price_inr=9900000, floor=2)
    r = chat.results(chat.handle_message("3 BHK in Mohali under 90 lakh"))
    assert len(r["houses"]) == 1 and r["close_matches"] == []


def test_wider_searches_only_when_nothing_fits(saved_search):
    queries = saved_search()
    chat.handle_message("1 BHK in Mohali under 1 lakh")
    assert queries[0] == "1 BHK flat for sale Mohali 1 lakh"
    assert sorted(queries[1:]) == ["1 BHK flat for sale Mohali", "flat for sale Mohali 1 lakh"]


def test_a_listing_links_to_the_page_with_its_price(saved_search):
    saved_search()
    r = chat.results(chat.handle_message("3 BHK in Mohali under 90 lakh"))
    assert r["houses"] and all(h["link"]["url"].startswith("https://") for h in r["houses"])


def test_near_misses_are_also_shown_when_the_best_home_has_no_price():
    """Seen for real: with a 1 lakh budget, a home without a price was "best so far" and nothing else was shown."""
    add("no price", city="Bengaluru", bhk=1, area_sqft=600)
    add("dear", city="Bengaluru", bhk=1, price_inr=5800000)
    r = chat.results(chat.handle_message("1 BHK in Bengaluru under 50 lakh"))
    assert r["recommendation"]["kind"] == "best_so_far" and len(r["houses"]) == 1
    assert [h["changes"] for h in r["close_matches"]] == [["Raise your budget by ₹8 lakh, to ₹58 lakh"]]


# ---------- OLX: ads run together (real texts) ----------

def test_olx_building_does_not_get_the_price_of_the_next_ad():
    assert read_web("53 1 BHK Flats for Sale in Bengaluru",
                    "Flat at TATA NEW HAVEN, Bengaluru. Tata Nagar, Bengaluru5 days ago · 1 BHK flats are available for sale at "
                    "Lingarjapuram. ₹ 57,99,000. 1 BHK - 1 Bathroom - 746 ...") == []


def test_olx_glued_price_is_read():
    [house] = read_web("1 1 BHK Flats for Sale in Whitefield",
                       "42,00,0001 BHK - 1 Bathroom - 625 sqft. FOR SALE - 1 BHK with A Khatha, car parking near Whitefield. "
                       "Belatur, BengaluruOct 25. 1 BHK House near ...")
    assert (house["price_inr"], house["area_sqft"], house["locality"]) == (4200000, 625, "Whitefield")


def test_a_very_expensive_home_is_not_called_close():
    for i, lakh in enumerate((60, 65, 70, 1000)):
        add(str(i), city="Bengaluru", bhk=1, price_inr=lakh * 100_000, building=f"House {i}", floor=2)
    assert [name for name, _ in close_to("1 BHK in Bengaluru under 50 lakh")] == ["1 BHK, House 0", "1 BHK, House 1", "1 BHK, House 2"]
