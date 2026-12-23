"""Small text helpers used everywhere."""
import re

# Indian mobile numbers: 10 digits starting 6-9, with optional +91 / 0 and spaces or dashes.
PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?([6-9]\d{4}[\s-]?\d{5}|[6-9]\d{2}[\s-]\d{3}[\s-]\d{4})(?!\d)")
MASK = "[phone hidden]"


def mask_phones(text: str) -> str:
    return PHONE.sub(MASK, text)


def find_phone(text: str) -> str | None:
    """The phone number in a text, as +91XXXXXXXXXX. None if there are zero or several."""
    found = {"+91" + re.sub(r"\D", "", m.group(1)) for m in PHONE.finditer(text)}
    return found.pop() if len(found) == 1 else None


def squash(text: str) -> str:
    """Lower case with single spaces, so quotes still match when only spacing differs."""
    return re.sub(r"\s+", " ", text).strip().lower()


def contains(text: str, quote: str) -> bool:
    return bool(squash(quote)) and squash(quote) in squash(text)
