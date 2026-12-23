"""Reads prices, floors, areas and so on out of Indian property text, using only patterns.

This is the "code verifies" half of the project's main rule. When the AI says a
house costs 85 lakh and quotes some text, these functions read that quote again,
without the AI, and the two answers must match.

Every find_* function returns a list of Hit(value, start, end).
"""
import re
from typing import NamedTuple

from app.text import squash


class Hit(NamedTuple):
    value: object
    start: int
    end: int


NUM = r"\d+(?:,\d{2,3})*(?:\.\d+)?"
LAKH, CRORE = 100_000, 10_000_000


def _num(s: str) -> float:
    return float(s.replace(",", ""))


def _clause_before(text: str, start: int, size: int = 30) -> str:
    """The words just before a match, stopping at a comma, full stop or new line."""
    return re.split(r"[,;|\n]|\.\s", text[max(0, start - size):start].lower())[-1]


def _clause_after(text: str, end: int, size: int = 30) -> str:
    return re.split(r"[,;|\n]|\.(?:\s|$)", text[end:end + size].lower())[0]


# ---------- price ----------

_UNIT = {"l": LAKH, "c": CRORE, "k": CRORE}          # lakh/lac, crore/cr, karod
_MONEY = re.compile(
    rf"(?P<cr>{NUM})\s*(?:crores?|cr)\s*(?:and\s*)?(?P<lk>\d{{1,2}})\s*(?:lakhs?|lacs?)\b"
    rf"|(?P<n>{NUM})\s*-?\s*(?P<unit>lakhs?|lacs?|lkhs?|l|crores?|karod|cr)\b"
    rf"|(?P<word>ek|sawa|sava|dedh|dhai|do|teen)\s+(?:crores?|karod|cr)\b"
    rf"|(?:₹|\brs\.?|\binr)\s*(?P<rs>\d[\d,]{{5,}})"
    rf"|(?<![\d,])(?P<bare>\d{{1,2}}(?:,\d{{2}}){{2,3}}(?:,\d{{3}})|\d{{1,2}},\d{{2}},\d{{3}}|\d{{7,9}})(?![\d,])",
    re.I)
_WORDS = {"ek": 1, "sawa": 1.25, "sava": 1.25, "dedh": 1.5, "do": 2, "dhai": 2.5, "teen": 3}
_NOT_PRICE_BEFORE = re.compile(
    r"booking|token|\bavg|average|maintenance|emi|loan|deposit|rent|down\s*payment|registry|stamp|brokerage|commission|charges|discount")
_NOT_PRICE_AFTER = re.compile(
    r"^\s*/?-?\s*(?:per|/|a)\s*(?:sq|gaj|yd|yard|month)"
    r"|^\s*(?:booking|token|maintenance|emi|loan|deposit|rent|discount|down\s*payment|extra|(?:for\s+)?(?:car\s+)?parking)")
_RANGE_BEFORE = re.compile(r"(?:\d\s*(?:l|lakhs?|lacs?|cr|crores?)?\s*(?:-|–|to|se)\s*(?:₹|rs\.?)?\s*)$")
_RANGE_AFTER = re.compile(r"^\s*(?:-|–|to|se)\s*(?:₹|rs\.?\s*)?\d")
_OPEN_ENDED = re.compile(r"(?:from|starting|starts?(?:\s+at)?|onwards?|above|below|under|up\s*to|upto|within|less than)\W*(?:₹|rs\.?|inr)?\s*$")


def find_price(text: str, asking_only: bool = True) -> list[Hit]:
    """Amounts of money in rupees.

    asking_only=True keeps only what can be one flat's price: it skips ranges
    ("75-90 lakh"), "from 75 lakh", per-sq-ft rates, booking amounts and rent.
    """
    hits = []
    for m in _MONEY.finditer(text):
        g = m.groupdict()
        if g["cr"]:
            value = _num(g["cr"]) * CRORE + _num(g["lk"]) * LAKH
        elif g["n"]:
            value = _num(g["n"]) * _UNIT[g["unit"][0].lower()]
        elif g["word"]:
            value = _WORDS[g["word"].lower()] * CRORE
        else:
            value = _num(g["rs"] or g["bare"])
        before, after = _clause_before(text, m.start()), _clause_after(text, m.end())
        if asking_only and (
                _NOT_PRICE_BEFORE.search(before) or _NOT_PRICE_AFTER.search(after)
                or _RANGE_BEFORE.search(before) or _RANGE_AFTER.search(after)
                or _OPEN_ENDED.search(before) or re.match(r"[\s*]*(?:onwards?\b|\+(?!\s*(?:[\d₹]|brokerage|charges|registry|registration|gst|tax|parking|other)))", after)):
            continue
        hits.append(Hit(int(round(value)), m.start(), m.end()))
    return hits


# ---------- BHK ----------

_BHK = re.compile(r"((?:\d(?:\.5)?\s*(?:,|/|&|and|or|to|-|ya)\s*)*)(?<![\d.])(\d(?:\.5)?)\s*(?:\+\s*\d\s*)?-?\s*"
                  r"(?:bhks?|(?:(?:spacious|large|big|good|premium|luxury|size[d]?)\s+){0,3}bed\s*rooms?|bed\b)", re.I)


def find_bhk(text: str) -> list[Hit]:
    """BHK counts. "2/3 BHK" gives both 2 and 3."""
    hits = []
    for m in _BHK.finditer(text):
        for n in re.findall(r"\d(?:\.5)?", m.group(1)) + [m.group(2)]:
            hits.append(Hit(float(n), m.start(), m.end()))
    return hits


# ---------- area ----------

_AREA = re.compile(rf"(?P<n>{NUM})\s*-?\s*(?:(?P<ft>sq\.?\s*(?:ft|feet|foot)|sqft|sft|square\s*f(?:ee|oo)t)"
                   r"|(?P<yd>sq\.?\s*(?:yards?|yds?)|square\s*yards?|gaj)|(?P<m>sq\.?\s*(?:mtrs?|met(?:er|re)s?|m)))\b", re.I)


def find_area(text: str) -> list[Hit]:
    """Areas in square feet. Skips ranges and per-sq-ft prices."""
    hits = []
    for m in _AREA.finditer(text):
        before, after = _clause_before(text, m.start()), _clause_after(text, m.end())
        if re.search(r"\bplot\b", before) or re.match(r"\W*plot\b", after) or re.search(r"(?:₹|@|rs\.?)\s*$", before) or re.search(r"\d\s*(?:-|–|to)\s*$", before) \
                or re.match(r"\s*(?:-|–|to)\s*\d", after):
            continue
        factor = 1 if m["ft"] else 9 if m["yd"] else 10.764
        hits.append(Hit(round(_num(m["n"]) * factor, 1), m.start(), m.end()))
    return hits


def area_type(quote: str) -> str | None:
    """Carpet, built-up and super built-up differ by 20-30%, so we never mix them."""
    q, found = quote.lower(), set()
    if re.search(r"\bcarpet\b", q):
        found.add("carpet")
    if re.search(r"\bsuper\b|\bsaleable\b", q):
        found.add("super_built_up")
    elif re.search(r"\bbuilt[\s-]*up\b|\bcovered\b", q):
        found.add("built_up")
    return found.pop() if len(found) == 1 else None


# ---------- price per square foot, bathrooms ----------

_RATE = re.compile(rf"(?:₹|\brs\.?|@)?\s*(?<![\d.,])(?P<n>{NUM})\s*(?P<k>k|l|lakhs?|lacs?)?\s*(?:/|per\b)\s*-?\s*"
                   r"(?:(?P<ft>sq\.?\s*(?:ft|feet|foot)|sft|square\s*f(?:ee|oo)t)|(?P<yd>sq\.?\s*y(?:ar)?ds?|gaj)|(?P<m>sq\.?\s*m))", re.I)


def find_rate(text: str) -> list[Hit]:
    """Price per square foot. "₹53,750 /sqyd" is divided by 9. An area's average is not this home's rate."""
    hits = []
    for m in _RATE.finditer(text):
        if re.search(r"averag|\bavg|around|hover|trend", _clause_before(text, m.start(), 40)):
            continue
        unit = {"k": 1000, "l": LAKH}.get((m["k"] or " ")[0].lower(), 1)
        hits.append(Hit(int(round(_num(m["n"]) * unit / (1 if m["ft"] else 9 if m["yd"] else 10.764))), m.start(), m.end()))
    return hits


_BATH = re.compile(r"(?<![\d.,])(\d{1,2})\s*(?:(?:newly|renovated|modern|big|large|spacious|luxury|luxurious|attached|full|western)\s+){0,3}"
                   r"(?:bath\s*rooms?|baths?|wash\s*rooms?|toilets?)\b", re.I)


def find_bathrooms(text: str) -> list[Hit]:
    return [Hit(int(m.group(1)), m.start(), m.end()) for m in _BATH.finditer(text) if 1 <= int(m.group(1)) <= 12]


# ---------- floor ----------

_ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
    "ninth": 9, "tenth": 10, "pehli": 1, "pehla": 1, "pehle": 1, "dusri": 2, "doosri": 2, "dusra": 2, "dusre": 2,
    "doosra": 2, "teesri": 3, "tisri": 3, "teesra": 3, "teesre": 3, "tisra": 3, "chauthi": 4, "chautha": 4,
    "chauthe": 4, "paanchvi": 5, "panchvi": 5}
_FLOOR_WORD = r"(?:floor|flr|manzil|mala)\b"
_FLOOR = re.compile(
    rf"\b(?P<ground>(?:upper\s+)?ground)\s*{_FLOOR_WORD}(?!\s*(?:parking|lobby|shops?|only for))"
    rf"|\b(?P<ord>\d{{1,2}})\s*(?:st|nd|rd|th)\s*{_FLOOR_WORD}"
    rf"|\b(?P<of>\d{{1,2}})(?:st|nd|rd|th)?\s*(?:/|of|out of)\s*\d{{1,2}}\s*floors?\b"
    rf"|\bfloor\s*(?:no\.?|number|:|-)\s*(?P<no>\d{{1,2}})\b"
    rf"|\b(?P<word>{'|'.join(_ORDINALS)})\s*{_FLOOR_WORD}", re.I)
_NEGATED_BEFORE = re.compile(r"\b(?:not|no|without|except|avoid|never|nahi|nahin|bina)\b[\w\s]{0,12}$")


def find_floor(text: str) -> list[Hit]:
    """Floor numbers, ground = 0. "Not ground floor" gives nothing."""
    hits = []
    for m in _FLOOR.finditer(text):
        if _NEGATED_BEFORE.search(_clause_before(text, m.start())):
            continue
        if re.match(r"\s*(?:nahi|nahin|nhi|mat|na)\b", _clause_after(text, m.end())):
            continue
        g = m.groupdict()
        value = 0 if g["ground"] else _ORDINALS[g["word"].lower()] if g["word"] else int(g["ord"] or g["of"] or g["no"])
        hits.append(Hit(value, m.start(), m.end()))
    return hits


# ---------- yes/no features ----------

_NEAR = r"(?:near(?:by)?|close|next|beside|opposite|opp\.?|walk(?:ing|able)?|min(?:ute)?s?|paas|pass|km|metres?|distance|adjacent|facing)"


def _near(thing: str) -> str:
    return rf"\b{_NEAR}\b[^,;|\n]{{0,40}}\b(?:{thing})|\b(?:{thing})\b[^,;|\n]{{0,25}}\b{_NEAR}\b"


# field -> (pattern that means yes, pattern that always means no)
FEATURES: dict[str, tuple[str, str | None]] = {
    "near_school": (_near(r"schools?"), None),
    "near_metro": (_near(r"metro(?:\s+station)?"), None),
    "near_hospital": (_near(r"hospitals?"), None),
    "near_park": (_near(r"parks?\b"), None),
    "near_market": (_near(r"markets?"), None),
    "parking": (r"\b(?:car\s+)?parking\b", None),
    "lift": (r"\b(?:lift|elevator)s?\b", None),
    "power_backup": (r"\bpower\s*back\s*-?up\b|\bgenerator\b", None),
    "gated_society": (r"\bgated\b", None),
    "furnished": (r"\b(?:fully|full|semi)?[\s-]*furnished\b", r"\bun-?furnished\b"),
    "ready_to_move": (r"\bready\s*(?:to|for)?\s*(?:move|possession|shift)\w*\b|\bimmediate\s+possession\b",
                      r"\bunder[\s-]*construction\b"),
    "balcony": (r"\bbalcon(?:y|ies)\b", None),
    "pet_friendly": (r"\bpets?\b(?:[\s-]*(?:friendly|allowed|ok))", None),
}
AVAILABLE_NO = r"\bsold\b|\bnot\s+available\b|\bno\s+longer\b|\bbik\s+(?:gaya|gayi|chuka)\b|\bbooked\b|\bavailable\s+nahi"
AVAILABLE_YES = r"\bavailable\b"


def find_yes_no(field: str, text: str) -> list[Hit]:
    yes, no = (AVAILABLE_YES, AVAILABLE_NO) if field == "available" else FEATURES[field]
    hits = [Hit(False, m.start(), m.end()) for m in re.finditer(no, text, re.I)] if no else []
    for m in re.finditer(yes, text, re.I):
        if any(h.start <= m.start() < h.end or m.start() <= h.start < m.end() for h in hits):
            continue
        before, after = _clause_before(text, m.start()), _clause_after(text, m.end())
        negative = _NEGATED_BEFORE.search(before) or re.match(r"[\w\s]{0,10}\b(?:not|nahi|nahin|nhi)\b", after)
        hits.append(Hit(not negative, m.start(), m.end()))
    return hits


# ---------- places ----------

CITIES = {
    "Mohali": ["mohali", "sas nagar", "sahibzada ajit singh nagar"], "Chandigarh": ["chandigarh", "chd"],
    "Panchkula": ["panchkula"], "Zirakpur": ["zirakpur"], "Kharar": ["kharar"], "Ludhiana": ["ludhiana"],
    "Amritsar": ["amritsar"], "Jalandhar": ["jalandhar"], "Delhi": ["delhi", "new delhi"],
    "Gurugram": ["gurugram", "gurgaon"], "Noida": ["noida"], "Greater Noida": ["greater noida"],
    "Ghaziabad": ["ghaziabad"], "Faridabad": ["faridabad"], "Mumbai": ["mumbai", "bombay"],
    "Navi Mumbai": ["navi mumbai"], "Thane": ["thane"], "Pune": ["pune", "poona"],
    "Bengaluru": ["bengaluru", "bangalore", "blr"], "Hyderabad": ["hyderabad"], "Chennai": ["chennai", "madras"],
    "Kolkata": ["kolkata", "calcutta"], "Ahmedabad": ["ahmedabad"], "Jaipur": ["jaipur"], "Lucknow": ["lucknow"],
    "Indore": ["indore"], "Kochi": ["kochi", "cochin"], "Dehradun": ["dehradun"], "Surat": ["surat"], "Nagpur": ["nagpur"]}
CITY_ALIAS = {alias: city for city, names in CITIES.items() for alias in names}
_CITY = re.compile(r"\b(" + "|".join(sorted(map(re.escape, CITY_ALIAS), key=len, reverse=True)) + r")\b", re.I)


def find_city(text: str) -> list[Hit]:
    return [Hit(CITY_ALIAS[m.group(1).lower()], m.start(), m.end()) for m in _CITY.finditer(text)]


def clean_city(name: str) -> str:
    return CITY_ALIAS.get(squash(name), name.strip().title())


def clean_place(name: str) -> str:
    """One spelling for places: "Sec-70", "sector 70" and "SECTOR-70" become "sector 70"."""
    s = re.sub(r"[^\w\s]", " ", name.lower())
    s = re.sub(r"\bsec(?:tor|t)?\s*(?=\d)", "sector ", s)
    s = re.sub(r"\bph(?:ase)?\s*(?=\d)", "phase ", s)
    s = re.sub(r"\b(?:apartments?|apts?|society|flats?|residency|chs)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def same_place(a: str, b: str) -> bool:
    """True when one name contains the other as whole words. "sector 7" is not "sector 70"."""
    a, b = clean_place(a), clean_place(b)
    return bool(a and b) and (f" {a} " in f" {b} " or f" {b} " in f" {a} ")


# ---------- short answers on a call ----------

_YES = re.compile(r"\b(?:yes|yeah|yup|yep|haan|han|haanji|ji|sure|correct|of course|bilkul)\b", re.I)
_NO = re.compile(r"\b(?:no|nope|not|nahi|nahin|nhi|na)\b", re.I)


def find_in_answer(field: str, answer: str) -> set:
    """What a broker's answer to a question about `field` says.

    On a call people answer "yes" or "3rd", without repeating the word floor or
    parking. We know which question was asked, so short answers are allowed here.
    Anything unclear returns nothing: the fact stays unknown.
    """
    if field in PLACE_FIELDS and field != "city":
        return set()                                    # names are checked by the caller
    values = {h.value for h in find(field, answer)}
    if values:
        return values
    if field == "available" or field in FEATURES:
        yes, no = bool(_YES.search(answer)), bool(_NO.search(answer))
        return {yes} if yes != no else set()
    numbers = re.findall(r"(?<![\d.,])\d+(?:,\d{3})*(?:\.\d+)?", answer)
    if field == "floor":
        if _NO.search(answer):
            return set()
        words = {v for w, v in _ORDINALS.items() if re.search(rf"\b{w}\b", answer, re.I)}
        if re.search(r"\bground\b", answer, re.I):
            words.add(0)
        return words | ({int(numbers[0])} if len(numbers) == 1 and numbers[0].isdigit() and int(numbers[0]) < 80 else set())
    if len(numbers) == 1:
        n = _num(numbers[0])
        if field == "bhk" and 1 <= n <= 9:
            return {n}
        if field == "area_sqft" and 200 <= n <= 20000:  # the question asks "in square feet"
            return {n}
    return set()                                        # a bare "85" for price is not enough


# ---------- one entry point ----------

NUMBER_FINDERS = {"price_inr": find_price, "bhk": find_bhk, "area_sqft": find_area, "floor": find_floor,
                  "rate_sqft": find_rate, "bathrooms": find_bathrooms}
PLACE_FIELDS = ("city", "locality", "building", "unit")
FIELDS = (*PLACE_FIELDS, *NUMBER_FINDERS, "available", *FEATURES)


def find(field: str, text: str) -> list[Hit]:
    if field in NUMBER_FINDERS:
        return NUMBER_FINDERS[field](text)
    if field == "city":
        return find_city(text)
    return find_yes_no(field, text)


def rupees(n: float) -> str:
    """8500000 -> "₹85 lakh"."""
    return f"₹{n / CRORE:.2f}".rstrip("0").rstrip(".") + " crore" if n >= CRORE \
        else f"₹{n / LAKH:.2f}".rstrip("0").rstrip(".") + " lakh"
