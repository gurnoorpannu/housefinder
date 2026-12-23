"""The pattern readers. If these are wrong, the checks are wrong."""
import pytest

from app import parse
from app.text import find_phone, mask_phones


def values(field, text):
    return [h.value for h in parse.find(field, text)]


@pytest.mark.parametrize("text, expected", [
    ("₹85 lakh", [8500000]), ("85 lac negotiable", [8500000]), ("Rs. 62L", [6200000]), ("₹85,00,000", [8500000]),
    ("1.2 Cr", [12000000]), ("1 cr 20 lakh", [12000000]), ("dedh crore", [15000000]),
    ("75-90 lakh", []), ("from ₹75 lakh", []), ("75 lakh onwards", []), ("75 lakh+", []), ("₹2.07 Cr +brokerage ₹10,998 /sqft", [20700000]), ("₹75.24 L* Onwards", []), ("₹84 L", [8400000]), ("₹5,500 per sqft", []),
    ("booking amount 5 lakh, demand 85 lakh", [8500000]), ("rent 45000", []),
    ("78 lakh + 3 lakh parking", [7800000]),
])
def test_price(text, expected):
    assert values("price_inr", text) == expected


@pytest.mark.parametrize("text, expected", [
    ("ground floor", [0]), ("not ground floor", []), ("ground floor nahi", []), ("2nd floor", [2]), ("4 of 10 floors", [4]), ("6th of 11 Floors", [6]),
    ("teesri manzil", [3]), ("floor no 5", [5]), ("10 floors", []), ("G+3 building", []), ("ground floor parking", []),
])
def test_floor(text, expected):
    assert values("floor", text) == expected


@pytest.mark.parametrize("field, text, expected", [
    ("parking", "lift hai, parking nahi", [False]), ("lift", "lift hai, parking nahi", [True]), ("lift", "no lift", [False]),
    ("near_school", "school 5 min walk", [True]), ("near_school", "old school style", []), ("near_park", "near parking", []),
    ("furnished", "unfurnished", [False]), ("available", "sold out", [False]), ("available", "not available", [False]),
    ("bhk", "2/3 BHK", [2.0, 3.0]), ("bhk", "3+1 BHK", [3.0]), ("area_sqft", "200 gaj", [1800.0]),
    ("area_sqft", "1200-1500 sqft", []), ("city", "SAS Nagar", ["Mohali"]),
])
def test_other_fields(field, text, expected):
    assert values(field, text) == expected


def test_known_area_comes_before_a_phase_number():
    from app.rules import places
    assert places("3 BHK Flat in Phase 1, Whitefield")[0].group(0) == "Whitefield"


def test_places():
    assert parse.same_place("Sec-70", "Sector 70, Mohali")
    assert not parse.same_place("Sector 7", "Sector 70")


def test_phone_numbers_are_masked_but_prices_are_not():
    text = "Call +91-98765 43210, price 8500000"
    assert find_phone(text) == "+919876543210"
    assert "98765" not in mask_phones(text) and "8500000" in mask_phones(text)
