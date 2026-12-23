"""The main rule: the AI proposes, this file verifies.

An AI claim becomes a fact only if
  1. its quote is really in the source text, and
  2. our own pattern code reads the same value at that exact place in the text.

Reading in place matters. If the text says "booking amount 5 lakh" and the AI quotes
only "5 lakh", we still see the word "booking" in front of it and reject the claim.
"""
import re

from app import parse
from app.models import Claim
from app.text import contains, squash

# These differ from house to house, so the quote must come from this house's own part of the text.
OWN_BLOCK_FIELDS = {"bhk", "price_inr", "area_sqft", "floor", "unit", "available"}
LOWEST_PRICE = 5 * parse.LAKH         # a smaller "price" is a booking amount or a typing mistake
SMALLEST_AREA = 100          # sq ft. A real listing said "14 sqft" for a 6 BHK house


def spans(text: str, quote: str) -> list[tuple[int, int]]:
    """Every place the quote appears in the text, ignoring case and extra spaces."""
    pattern = r"\s+".join(re.escape(w) for w in quote.split())
    return [m.span() for m in re.finditer(pattern, text, re.I)] if pattern else []


def read_at(field: str, text: str, quote: str) -> set:
    """What our own code reads in `text` at the place where the quote is."""
    places = spans(text, quote)
    return {h.value for h in parse.find(field, text) if any(h.start < e and s < h.end for s, e in places)}


def to_value(field: str, raw):
    """Turn what the AI sent into the right type, or None."""
    if field in parse.NUMBER_FINDERS:
        if isinstance(raw, bool):
            return None
        if isinstance(raw, (int, float)):
            return float(raw)
        found = {h.value for h in parse.find(field, raw)}
        if len(found) == 1:
            return float(found.pop())
        try:
            return float(raw.replace(",", ""))
        except ValueError:
            return None
    if field in parse.PLACE_FIELDS:
        return str(raw).strip() or None
    if isinstance(raw, str):
        return {"true": True, "yes": True, "false": False, "no": False}.get(raw.strip().lower())
    return bool(raw)


def _same(field: str, a, b) -> bool:
    if field == "area_sqft":
        return abs(a - b) <= 1
    if field in parse.NUMBER_FINDERS:
        return float(a) == float(b)
    return a == b


def tidy(field: str, value):
    """The stored form: whole numbers for money and floors, one spelling for cities."""
    if field in ("price_inr", "floor"):
        return int(value)
    if field == "locality" and re.fullmatch(r"(sector|phase) \d+\w?", parse.clean_place(value)):
        return parse.clean_place(value).title()           # "sec-70" -> "Sector 70"
    if field in ("locality", "building") and value.islower():
        return value.title()                              # "palm heights" -> "Palm Heights"
    return parse.clean_city(value) if field == "city" else value


def check(claim: Claim, document: str, block: str) -> tuple[object, str | None]:
    """Returns (value, None) when proved, or (None, reason) when rejected."""
    field, quote = claim.field, claim.quote.strip()
    text = block if field in OWN_BLOCK_FIELDS else document
    if len(squash(quote)) < 2 or not contains(text, quote):
        return None, "the quote is not in the source text"
    value = to_value(field, claim.value)
    if value is None:
        return None, "the value has the wrong type"

    if field in ("locality", "building", "unit"):
        if f" {parse.clean_place(value)} " not in f" {parse.clean_place(quote)} ":
            return None, "the name is not in the quote"
        if field == "locality" and squash(value) in parse.CITY_ALIAS:
            return None, "this is a city, not a locality"
        return tidy(field, value), None
    if field == "city" and squash(value) not in parse.CITY_ALIAS:      # a town that is not in our list
        return (tidy(field, value), None) if contains(quote, value) else (None, "the city is not in the quote")

    found = read_at(field, text, quote)
    if field == "city":
        value = parse.clean_city(value)
    if field in ("bhk", "floor") and len(found) > 1:
        return None, f"the text gives several values here: {sorted(found)}"
    if not any(_same(field, value, f) for f in found):
        return None, f"the text does not say this (code read {sorted(map(str, found)) or 'nothing'})"
    if field == "price_inr" and value < LOWEST_PRICE:
        return None, "too small to be the price of a house"
    if field == "area_sqft" and value < SMALLEST_AREA:
        return None, "too small to be the area of a house"
    return tidy(field, value), None
