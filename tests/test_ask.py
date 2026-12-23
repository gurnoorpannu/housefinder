"""The chat: a scripted AI plans and writes, real code filters, calculates, sorts and checks."""
import pytest

from app import ask, connectors, db, ingest, meanings, web_search
from app import plan as planner
from app.config import settings
from app.plan import Filter, Meaning, Plan

HOMES = [   # (BHK, area name, price in lakh, sq ft, extra text)
    (2, "Rohini", 40, 1000, "4 big bathrooms"), (2, "Rohini", 60, 1000, "2 bathrooms"), (3, "Rohini", 80, 1000, ""),
    (2, "Dwarka", 90, 900, "spacious washroom"), (1, "Palam", 15, 500, "Ground floor, park nearby")]


def add(bhk, area, lakh, sqft, extra, kind="broker_message", url=None):
    text = f"{bhk} BHK flat, {area}, Delhi. ₹{lakh} lakh. {sqft} sqft. {extra}"
    [doc] = connectors.queue(connectors.PastedText(kind, text, url=url))
    quotes = {"bhk": (bhk, f"{bhk} BHK"), "city": ("Delhi", "Delhi"), "locality": (area, area), "price_inr": (lakh * 100_000, f"₹{lakh} lakh"),
              "area_sqft": (sqft, f"{sqft} sqft")}
    return {"houses": [{"document": 1, "block": text, "claims": [{"field": f, "value": v, "quote": q} for f, (v, q) in quotes.items()]}]}, doc


@pytest.fixture
def delhi(ai):
    for h in HOMES:
        reply, doc = add(*h)
        ai(reply)
        ingest.read_documents([doc])


def names(r):
    return [c["name"] for c in r["cards"]]


def test_cheap_rate_and_big_washroom(delhi, ai):
    fake = ai({"city": "Delhi", "number": "rate_sqft", "meanings": [{"wish": "big washroom", "words": ["bathroom", "washroom"]}]},
              {"found": [{"home": n, "wish": 1, "verdict": "yes", "quote": q} for n in (1, 2, 3) for q in ("4 big bathrooms", "2 bathrooms", "marble bathtub")]},
              {"answer": "Number 1 is best: ₹4,000 per sq ft, and the listing says “4 big bathrooms”."})
    r = ask.answer("I am in Delhi, I need a cheap sq ft rate and a big washroom")
    verdicts = {c["name"]: c["wishes"][0]["verdict"] for c in r["cards"]}
    assert len(fake.sent) == 3
    assert r["cards"][0]["facts"][:2] == ["₹40 lakh", "₹4,000 per sq ft (price ÷ area)"]
    assert "4 big bathrooms" in r["answer"]
    assert "not_mentioned" in verdicts.values()                      # Palam says nothing, and the made-up bathtub quote was refused
    assert [w["verdict"] for c in r["cards"] for w in c["wishes"] if w["quote"] == "2 bathrooms"] == ["hint"]     # a count is not a size


def test_which_area_is_cheapest(delhi, ai):
    ai({"city": "Delhi", "group_by": "locality", "number": "rate_sqft"}, {"answer": "Rohini."})
    r = ask.answer("which area in Delhi has a cheap sq ft rate?")
    assert names(r) == ["Rohini", "Palam", "Dwarka"]                 # Palam is cheaper, but one home is a weak guess
    assert r["cards"][0]["facts"] == ["₹6,000 per sq ft", "from 3 homes"] and "weak guess" in r["cards"][1]["facts"][1]


def test_other_kinds_of_questions_need_no_new_code(delhi, ai):
    ai({"city": "Delhi", "group_by": "bhk", "number": "count", "order": "highest"}, {"answer": "2 BHK."})
    assert names(ask.answer("Which BHK is most common in Delhi?"))[0] == "2 BHK"
    ai({"city": "Delhi", "number": "area_sqft", "order": "highest", "filters": [{"field": "price_inr", "op": "<=", "value": 5000000}]}, {"answer": "Rohini."})
    assert names(ask.answer("the most spacious home in Delhi under 50 lakh")) == ["2 BHK, Rohini", "1 BHK, Palam"]


def test_a_follow_up_uses_the_homes_already_shown(delhi, ai):
    ai({"city": "Delhi", "number": "price_inr"}, {"answer": "Palam."}, {"city": "Delhi", "about_shown_homes": True, "shown": [1, 2]}, {"answer": "Number 1 costs less."})
    first = ask.answer("cheapest flat in Delhi")
    second = ask.answer("compare the first two", first["chat_id"])
    assert names(second) == names(first)[:2] and second["answer"] == "Number 1 costs less."


def test_an_answer_with_an_invented_number_is_replaced(delhi, ai):
    ai({"city": "Delhi", "number": "price_inr"}, {"answer": "Number 1 costs only ₹11 lakh."})
    answer = ask.answer("cheapest flat in Delhi")["answer"]
    assert "11" not in answer and "₹15 lakh" in answer


def test_limits_the_buyer_never_said_are_removed():
    p = Plan(city="Mumbai", filters=[Filter(field="price_inr", op="<=", value=5000000), Filter(field="bhk", op="=", value=2)])
    planner.check(p, "2 bhk in Delhi")
    assert p.city == "Delhi" and [f.field for f in p.filters] == ["bhk"]


def test_no_city_is_asked_for(ai):
    ai({"number": "rate_sqft"})
    assert ask.answer("cheap sq ft rate")["answer"] == "Which city are you looking in?"


def test_area_average_written_by_99acres(ai, monkeypatch):
    monkeypatch.setattr(settings, "search_site", "99acres.com")
    for url, area in (("https://www.99acres.com/x", "Saidul Ajaib"), ("https://other.com/x", "Fake Nagar")):
        connectors.queue(connectors.PastedText("web_search", f"Flats\nThere are 7 flats available for sale in {area}, Delhi on 99acres, averaging ₹5,800 per sq ft.", url=url))
    assert {a["name"]: a["rate"] for a in ask.stated_averages("Delhi").values()} == {"Saidul Ajaib": 5800}


def test_search_failure_is_not_called_a_search(ai, monkeypatch):
    def down(q):
        raise web_search.SearchUnavailable("Web search could not be reached.")
    monkeypatch.setattr(web_search, "search", down)
    ai({"city": "Delhi", "number": "price_inr"})
    assert "could not search" in ask.answer("cheapest flat in Delhi")["answer"]


def test_only_99acres_homes_are_searched_and_shown(ai, monkeypatch):
    for url in ("https://www.99acres.com/a", "https://www.olx.in/b"):
        reply, doc = add(2, "Rohini" if "99" in url else "Dwarka", 40, 1000, "", kind="web_search", url=url)
        ai(reply)
        ingest.read_documents([doc])
    monkeypatch.setattr(settings, "search_site", "99acres.com")
    ai({"city": "Delhi", "number": "price_inr"}, {"answer": "Rohini."})
    assert names(ask.answer("cheapest flat in Delhi")) == ["2 BHK, Rohini"]
    assert not web_search.from_site("https://fake99acres.com/a") and web_search.from_site("https://www.99acres.com/a")


def test_two_homes_glued_together_are_not_read_as_one():
    from app import extract
    title = "2 BHK Flats in Delhi"
    assert extract.web_parts(f"{title}\nThe 2 BHK flat is over 1400 sq.Ft. ₹38 Lac ₹6,909 /sqft 550 sqft(51 sqm)") == []
    assert len(extract.web_parts(f"{title}\n2 BHK Flat in Palam, Delhi. ₹20 Lac. ₹4,444 /sqft. 450 sqft(42 sqm).")) == 1


def test_the_best_wish_match_is_not_pushed_out_by_cheap_homes():
    empty = {"price_inr": None, "area_sqft": None, "unknown": []}
    homes = [empty | {"id": i, "rate_sqft": 1000 * i, "wishes": [{"verdict": "not_mentioned"}]} for i in range(1, 9)]
    homes.append(empty | {"id": 9, "rate_sqft": None, "wishes": [{"verdict": "hint"}]})
    p = Plan(city="Delhi", number="rate_sqft", meanings=[Meaning(wish="big washroom", words=["bathroom"])])
    assert [h["id"] for h in ask.best_homes(homes, p)] == [1, 2, 3, 4, 5, 9]


def test_a_home_the_ai_skipped_is_read_by_the_rules(ai, monkeypatch):
    monkeypatch.setattr(settings, "search_site", "99acres.com")
    [doc] = connectors.queue(connectors.PastedText("web_search", "Luxury Apartments in Golf Links, Delhi\nThis property has 4 spacious bedrooms with "
                                                   "5 attached washrooms, a modular kitchen", url="https://www.99acres.com/golf"))
    ai({"houses": []})
    [house] = ingest.read_documents([doc])
    row = db.row("SELECT bhk, bathrooms, city, locality FROM listings WHERE id = %s", (house,))
    assert (row["bhk"], row["bathrooms"], row["city"], row["locality"]) == (4, 5, "Delhi", None)


def test_unread_texts_are_not_called_not_mentioned(delhi, ai):
    import httpx
    down = httpx.ConnectError("down")
    ai({"city": "Delhi", "number": "rate_sqft", "meanings": [{"wish": "big washroom", "words": ["bathroom", "washroom"]}]}, *[down] * 2,
       {"answer": "Rohini."})
    r = ask.answer("cheap rate in Delhi and a big washroom")
    verdicts = [c["wishes"][0]["verdict"] for c in r["cards"]]
    assert verdicts.count("not_checked") == 3 and "not checked" in " ".join(r["notes"])


def test_a_count_is_only_a_hint_unless_the_wish_asks_for_it():
    text = "4 BHK with 5 attached washrooms and 2 large bathrooms"
    found = lambda q: meanings.Found(home=1, wish=1, verdict="yes", quote=q)
    assert meanings._checked(found("5 attached washrooms"), text, "big washroom")[0] == "hint"
    assert meanings._checked(found("5 attached washrooms"), text, "attached washroom")[0] == "yes"
    assert meanings._checked(found("2 large bathrooms"), text, "big washroom")[0] == "yes"


def test_an_answer_that_says_nothing_is_replaced(delhi, ai):
    ai({"city": "Delhi", "number": "rate_sqft", "meanings": [{"wish": "big washroom", "words": ["washroom"]}]},
       {"found": [{"home": 1, "wish": 1, "verdict": "yes", "quote": "spacious washroom"}]}, {"answer": "number 2"})
    answer = ask.answer("cheap rate in Delhi and a big washroom")["answer"]
    assert "lowest" in answer and "“spacious washroom”" in answer


def test_a_wrong_winner_is_refused(delhi, ai):
    """Seen for real: the AI gave "the lowest price per sq ft" to a home whose listing states no rate."""
    ai({"city": "Delhi", "number": "price_inr"}, {"answer": "Number 2. It has the lowest price of the homes I found."})
    answer = ask.answer("cheapest flat in Delhi")["answer"]
    assert "number 1 (1 BHK, Palam) has the lowest price: ₹15 lakh" in answer


def test_findings_when_no_home_has_everything():
    card = {"name": "x", "facts": [], "compared_by": "rate per sq ft"}
    cards = [card | {"number": 1, "raw": 2069, "compared": "₹2,069 per sq ft", "wishes": [{"wish": "big washroom", "verdict": "not_mentioned", "quote": ""}]},
             card | {"number": 2, "raw": None, "compared": "", "wishes": [{"wish": "big washroom", "verdict": "yes", "quote": "5 large attached bathrooms"}]}]
    said = ask.findings(cards, "lowest")
    assert "number 1 (x) has the lowest rate per sq ft: ₹2,069" in said and "5 large attached bathrooms" in said and "no single one here has both" in said


def test_no_winner_is_named_when_nothing_was_compared(delhi, ai):
    ai({"city": "Delhi"}, {"answer": "Number 1 is the most affordable of the homes I found."})
    assert "affordable" not in ask.answer("homes in Delhi for a family")["answer"]


def test_an_impossible_rate_is_not_used():
    home = {"price_inr": 2500000, "area_sqft": None, "rate_sqft": 50000}
    assert ask.value(home, "rate_sqft") is None and ask.value(home | {"rate_sqft": 5000}, "rate_sqft") == 5000
