"""Simple text rules that stand in for the AI when there is no key ("no-AI mode").

They understand less than the AI does, but they never pretend: the page says which
one was used, and their output goes through exactly the same checks. They also give
the evals an honest baseline to compare the AI against.
"""
import re

from app import parse
from app.models import AnswerClaim, AnswerClaims, Claim, HouseClaim, HouseClaims, Intent

_NUMBERED_PLACE = re.compile(r"\b(?:(?:sector|sec|phase)[\s-]*\d+[a-z]?)\b", re.I)
KNOWN_PLACES = ("Aerocity", "Airport Road", "Kharar Landran Road", "VIP Road", "Baner", "Wakad", "Hinjewadi", "Kharadi",
                "Whitefield", "HSR Layout", "Koramangala", "Sarjapur Road", "Electronic City", "Golf Course Road",
                "Sohna Road", "Andheri West", "Powai", "Gachibowli", "Kondapur", "Miyapur")
_KNOWN = re.compile(r"\b(" + "|".join(map(re.escape, KNOWN_PLACES)) + r")\b", re.I)
_BUILDING = re.compile(r"\b((?:(?!(?:bhk|flats?|in|at|for|near|the|available|sale|floor|new|of|and|lakhs?|cr|sector|phase|ready)\b)"
                       r"[a-z][\w']*\s+){1,2}(?:heights?|towers?|residency|apartments?|enclave|homes|greens|"
                       r"gardens?|court|castle|vista))\b", re.I)
_IN_PLACE = re.compile(r"\b(?:located in|(?:flat|floor|apartment) in|sale in)\s+([a-z][\w ]{2,28}?)[,.]", re.I)      # how 99acres writes it
_COUNT = {"ek": 1.0, "one": 1.0, "do": 2.0, "two": 2.0, "teen": 3.0, "three": 3.0, "char": 4.0, "chaar": 4.0, "four": 4.0}
_ROOMS = re.compile(rf"\b(\d|{'|'.join(_COUNT)})\s+(?:kamre|kamra|kamron|rooms?|bed\s*rooms?|bhk)\b", re.I)
_MUST = re.compile(r"\b(?:must|compulsory|mandatory|required|essential|zaroori|zaruri|jaruri|necessary|need|has to|chahiye hi|only)\b", re.I)
# Words a buyer uses for each feature (looser than what a listing must say as proof).
ASKED = {"near_school": r"school", "near_metro": r"metro", "near_hospital": r"hospital", "near_park": r"\bparks?\b|garden",
         "near_market": r"market|bazaar", "parking": r"parking|gaadi|gadi|\bcar\b", "lift": r"\blift\b|elevator",
         "power_backup": r"power\s*back|inverter|generator|bijli", "gated_society": r"gated|society",
         "furnished": r"furnish", "ready_to_move": r"ready|immediate|turant", "balcony": r"balcon",
         "pet_friendly": r"\bpets?\b|\bdogs?\b|\bcats?\b"}
ANY_BUDGET = re.compile(r"any budget|no (?:budget )?limit|budget (?:is )?no|budget ki (?:koi )?(?:tension|chinta)|budget doesn'?t matter|"
                        r"koi (?:bhi )?(?:budget|limit)", re.I)


def called_compulsory(feature: str, said: str) -> bool:
    """Did a sentence about this feature hold a word like "must" or "zaroori"?"""
    return any(re.search(ASKED[feature], s, re.I) and _MUST.search(s) for s in re.split(r"[.;\n]", said))


def places(text: str) -> list[re.Match]:
    """Localities in reading order, but "Phase 1" last: in "Phase 1, Whitefield" the useful name is Whitefield."""
    return sorted([*_NUMBERED_PLACE.finditer(text), *_KNOWN.finditer(text)],
                  key=lambda m: (m.group(0).lower().startswith("ph"), m.start()))


def read_request(text: str, previous: Intent | None) -> Intent:
    """Fill an Intent from the buyer's text. Things not mentioned stay as they were before."""
    intent = previous.model_copy(deep=True) if previous else Intent()
    must, nice, low = intent.must_have, intent.nice_to_have, text.lower()
    if cities := parse.find_city(text):
        must.city = cities[0].value
    if found := places(text):
        must.localities = [m.group(0) for m in found]
    if bhk := parse.find_bhk(text):
        must.bhk = sorted({h.value for h in bhk})
    elif m := _ROOMS.search(text):
        must.bhk = [float(m.group(1)) if m.group(1).isdigit() else _COUNT[m.group(1).lower()]]

    money = parse.find_price(text, asking_only=False)
    span = re.search(r"(\d+)\s*(?:-|to|se)\s*\d+\s*(?:lakhs?|lacs?|l)\b", low)
    if money:
        amounts = sorted(h.value for h in money)
        above = re.search(r"\b(?:above|over|more than|at least|minimum|min)\b\W*$", low[:money[0].start][-20:])
        if len(amounts) == 1 and above:
            must.min_price_inr = amounts[0]
        else:
            must.max_price_inr = amounts[-1]
            if len(amounts) > 1:
                must.min_price_inr = amounts[0]
            elif span:
                must.min_price_inr = int(span.group(1)) * parse.LAKH
    if ANY_BUDGET.search(low):
        intent.any_budget = True

    if area := parse.find_area(text):
        must.min_area_sqft = area[0].value
    if re.search(r"(?:not|no|except|avoid|without)\W+(?:\w+\W+){0,2}ground|ground\s*(?:floor|flr)?\s*(?:pe|par|wala)?\s*(?:nahi|nahin|nhi|mat|na)\b",
                 low):
        must.not_ground_floor = True
    elif floors := parse.find_floor(text):
        n, after = floors[0].value, low[floors[0].end:floors[0].end + 20]
        if re.match(r"\s*(?:or|ya|and)\s*(?:above|higher|upar|up)", after):
            must.min_floor = n
        elif re.match(r"\s*(?:or|ya)\s*(?:below|lower|neeche)", after):
            must.max_floor = n
        else:
            must.min_floor = must.max_floor = n

    for part in re.split(r"[,.;\n]", text):
        for feature, words in ASKED.items():
            if not re.search(words, part, re.I):
                continue
            keep, other = (must.features, nice.features) if _MUST.search(part) else (nice.features, must.features)
            if feature not in keep:
                keep.append(feature)
            if feature in other:
                other.remove(feature)
    for wish in re.findall(r"\b(?:peaceful|quiet|shaant|shant|green|family[\s-]friendly|posh|safe)\b[\s\w]{0,12}", low):
        if wish.strip() not in nice.wishes:
            nice.wishes.append(wish.strip())
    return intent


def _blocks(text: str) -> list[tuple[int, int]]:
    """Split a message into one part per flat: a new part starts at each line that names a BHK."""
    starts = []
    for hit in parse.find_bhk(text):
        line = text.rfind("\n", 0, hit.start) + 1
        if line not in starts:
            starts.append(line)
    if len(starts) < 2:
        return [(0, len(text))]
    return list(zip(starts, starts[1:] + [len(text)]))


def read_houses(texts: list[str]) -> HouseClaims:
    houses = []
    for number, text in enumerate(texts, 1):
        blocks = _blocks(text)
        header = text[:blocks[0][0]]
        for start, end in blocks:
            block, claims = text[start:end], []

            def add(field: str, value, quote: str) -> None:
                claims.append(Claim(field=field, value=value, quote=quote))

            for field in ("bhk", "price_inr", "area_sqft", "floor", "available", *parse.FEATURES):
                if hits := parse.find(field, block):
                    add(field, hits[0].value, block[hits[0].start:hits[0].end])
            for part in (block, header):          # city and locality may be in a shared first line
                if (hits := parse.find_city(part)) and not any(c.field == "city" for c in claims):
                    add("city", hits[0].value, part[hits[0].start:hits[0].end])
                if (found := places(part)) and not any(c.field == "locality" for c in claims):
                    add("locality", found[0].group(0), found[0].group(0))
                if (m := _IN_PLACE.search(part)) and not any(c.field == "locality" for c in claims):
                    add("locality", m.group(1), m.group(1))
                if (m := _BUILDING.search(part)) and not any(c.field == "building" for c in claims):
                    add("building", m.group(1), m.group(1))
            houses.append(HouseClaim(document=number, block=block, claims=claims))
    return HouseClaims(houses=houses)


def read_answers(asked: list[dict]) -> AnswerClaims:
    """asked = [{"no", "field", "answer"}]"""
    claims = []
    for q in asked:
        found = {q["field"]: parse.find_in_answer(q["field"], q["answer"])}
        if q["field"] == "locality" and (named := places(q["answer"])):
            found["locality"] = {named[0].group(0)}
        for extra in ("price_inr", "floor", "area_sqft"):       # "yes, but now it is 88 lakh"
            if extra != q["field"]:
                found[extra] = {h.value for h in parse.find(extra, q["answer"])}
        claims += [AnswerClaim(question_no=q["no"], field=field, value=values.pop(), quote=q["answer"])
                   for field, values in found.items() if len(values) == 1]
    return AnswerClaims(answers=claims)
