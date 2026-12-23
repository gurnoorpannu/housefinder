"""The AI proposes, code verifies."""
import psycopg
import pytest

from app import db, extract, ingest, intent, proof, store
from app.models import Claim, Intent

TEXT = "3 BHK in Palm Heights, Sector 70 Mohali. 1650 sq ft super, 3rd floor. Booking amount 5 lakh, price ₹85 lakh. Not on main road."


def claims(**changes) -> dict:
    """One house as the AI would return it, with some claims changed. None removes a claim."""
    base = {"bhk": (3, "3 BHK"), "locality": ("Sector 70", "Sector 70 Mohali"), "building": ("Palm Heights", "Palm Heights"),
            "city": ("Mohali", "Sector 70 Mohali"), "area_sqft": (1650, "1650 sq ft super"),
            "floor": (3, "3rd floor"), "price_inr": (8500000, "price ₹85 lakh")} | changes
    return {"document": 1, "block": TEXT, "claims": [
        {"field": f, "value": v[0], "quote": v[1]} for f, v in base.items() if v]}


def read(ai, house, text=TEXT):
    ai({"houses": [house]})
    doc = store.save_document("pasted_listing", text)
    ids = ingest.read_documents([doc["id"]])
    return db.row("SELECT * FROM listings WHERE id = %s", (ids[0],)) if ids else None


def test_proved_facts_are_saved_with_quote_and_source(ai):
    house = read(ai, claims())
    assert (house["price_inr"], house["floor"], house["area_type"]) == (8500000, 3, "super_built_up")
    fact = db.row("SELECT f.*, d.source_type FROM facts f JOIN documents d ON d.id = f.document_id WHERE field = 'price_inr'")
    assert fact["quote"] == "price ₹85 lakh" and fact["source_type"] == "pasted_listing"


@pytest.mark.parametrize("price", [
    (7500000, "price ₹75 lakh"),     # a made-up quote
    (7500000, "price ₹85 lakh"),     # a real quote, a made-up number
    (500000, "5 lakh"),              # a real number that is only the booking amount
])
def test_made_up_price_is_rejected(ai, price):
    house = read(ai, claims(price_inr=price))
    assert house["price_inr"] is None
    assert not db.rows("SELECT 1 FROM facts WHERE field = 'price_inr'")


def test_quote_is_read_in_place(ai):
    """Quoting "ground floor" out of "not ground floor" must not work."""
    text = TEXT.replace("3rd floor", "not ground floor")
    assert read(ai, claims(floor=(0, "ground floor")) | {"block": text}, text)["floor"] is None


def test_value_from_another_place_in_the_text_is_rejected(ai):
    """95 lakh is really in the text, but not where the quote points."""
    text = TEXT + " Neighbour flat asks 95 lakh."
    house = read(ai, claims(price_inr=(9500000, "price ₹85 lakh")) | {"block": text}, text)
    assert house["price_inr"] is None


def test_mixed_houses_are_refused(ai):
    text = "Sector 70 Mohali 3 BHK 85 lakh\nSector 88 Mohali 2 BHK 55 lakh"
    house = {"document": 1, "block": text, "claims": [
        {"field": "bhk", "value": 3, "quote": "3 BHK"}, {"field": "locality", "value": "Sector 70", "quote": "Sector 70"},
        {"field": "price_inr", "value": 5500000, "quote": "55 lakh"}]}
    assert read(ai, house, text) is None


def test_index_pages_never_become_houses():
    assert extract.many_homes("120+ Flats for Sale in Mohali")
    assert extract.many_homes("2, 3 & 4 BHK in Sector 70")
    assert not extract.many_homes("3 BHK Flat for Sale in Sector 70, Mohali")


def test_database_refuses_a_fact_without_a_quote(ai):
    house = read(ai, claims())
    with pytest.raises(psycopg.errors.CheckViolation):
        db.run("INSERT INTO facts (listing_id, document_id, field, value, quote) VALUES (%s, 1, 'floor', '1', '')", (house["id"],))


def test_phone_number_never_reaches_the_ai(ai):
    fake = ai({"houses": []})
    doc = store.save_document("broker_message", "3 BHK Sector 70 Mohali 85 lakh call 98765 43210")
    ingest.read_documents([doc["id"]])
    assert doc["contact_phone"] == "+919876543210"
    assert "43210" not in str(fake.sent)


# ---------- the same rule for the buyer's request ----------

def test_invented_budget_is_removed_and_asked_for(ai):
    ai({"must_have": {"city": "Mohali", "bhk": [3], "max_price_inr": 9000000}})
    got, _ = intent.understand("3BHK in Mohali", [], None)
    assert got.must_have.max_price_inr is None and got.missing_info == ["budget"]
    assert intent.question_for(got.missing_info) .startswith("What is your maximum budget")


def test_example_request(ai):
    ai({"must_have": {"city": "Mohali", "bhk": [3], "max_price_inr": 9000000, "not_ground_floor": True},
        "nice_to_have": {"features": ["near_school"]}})
    got, _ = intent.understand("3BHK in Mohali under 90 lakh, not ground floor, near a school", [], None)
    assert got.missing_info == [] and got.must_have.not_ground_floor and got.nice_to_have.features == ["near_school"]


def test_ai_gets_one_chance_to_fix_a_wrong_shape(ai):
    fake = ai({"must_have": {"bhk": "three"}}, {"must_have": {"city": "Pune", "max_price_inr": 8000000}})
    got, notes = intent.understand("flat in Pune under 80 lakh", [], None)
    assert got.must_have.city == "Pune" and len(fake.sent) == 2 and notes == []


def test_rules_take_over_when_the_ai_is_down(ai):
    import httpx
    down = httpx.ConnectError("down")
    ai(down, down)            # the main model and the backup
    got, notes = intent.understand("3bhk mohali 90 lakh tak, ground floor nahi chahiye", [], None)
    assert got.must_have == Intent.model_validate({"must_have": {
        "city": "Mohali", "bhk": [3], "max_price_inr": 9000000, "not_ground_floor": True}}).must_have
    assert "simple text rules" in notes[0]


def test_a_sold_house_is_kept_as_sold(ai):
    """The first real AI run left out a house marked SOLD OUT, so the app would never learn that it is gone."""
    assert "sold" in extract.PROMPT
    text = "Daisy Court Sector 82 Mohali 3 BHK 80 lakh. SOLD OUT"
    ai({"houses": [{"document": 1, "block": text, "claims": [
        {"field": "bhk", "value": 3, "quote": "3 BHK"}, {"field": "price_inr", "value": 8000000, "quote": "80 lakh"},
        {"field": "building", "value": "Daisy Court", "quote": "Daisy Court"}, {"field": "available", "value": False, "quote": "SOLD OUT"}]}]})
    [facts] = extract.houses_in([{"id": 1, "source_type": "broker_message", "masked_text": text}])[1]
    assert {"field": "available", "value": False, "quote": "SOLD OUT"} in facts


def test_city_joined_to_the_locality_is_separated(ai):
    """Seen in the first Groq eval: with no city, a Mohali home was shown to a buyer in Pune."""
    text = "Palm Heights Sector 70 Mohali 3 BHK 88 lakh"
    ai({"houses": [{"document": 1, "block": text, "claims": [
        {"field": "bhk", "value": 3, "quote": "3 BHK"}, {"field": "price_inr", "value": 8800000, "quote": "88 lakh"},
        {"field": "locality", "value": "Sector 70 Mohali", "quote": "Sector 70 Mohali"}]}]})
    [facts] = extract.houses_in([{"id": 1, "source_type": "broker_message", "masked_text": text}])[1]
    assert {f["field"]: f["value"] for f in facts if f["field"] in ("city", "locality")} == {"city": "Mohali", "locality": "Sector 70"}


def test_an_impossible_area_is_rejected():
    text = "6 BHK House for Sale in Sector 57 Mohali. Carpet Area. 14 sqft."
    assert proof.check(Claim(field="area_sqft", value=14, quote="14 sqft"), text, text)[0] is None
