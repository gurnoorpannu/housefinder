"""Checks a house against the must-haves. Plain code, no AI.

Every must-have ends as one of:
  confirmed     a source says so
  unknown       nobody says, or equal sources disagree. Shown as unknown, never guessed
  contradicted  a source says otherwise. The house is dropped
"""
from typing import Callable, NamedTuple

from app.models import Intent
from app.parse import rupees, same_place
from app.store import agreed, current

LABEL = {"near_school": "near a school", "near_metro": "near a metro station", "near_hospital": "near a hospital",
         "near_park": "near a park", "near_market": "near a market", "parking": "parking", "lift": "lift",
         "power_backup": "power backup", "gated_society": "gated society", "furnished": "furnished",
         "ready_to_move": "ready to move in", "balcony": "balcony", "pet_friendly": "pets allowed"}


class Rule(NamedTuple):
    field: str
    label: str
    ok: Callable[[object], bool]


def floor_name(n) -> str:
    n = int(n)
    return "ground floor" if n == 0 else f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')} floor"


def show(field: str, value) -> str:
    if field == "price_inr":
        return rupees(value)
    if field == "floor":
        return floor_name(value)
    if field == "bhk":
        return f"{value:g} BHK"
    if field == "area_sqft":
        return f"{value:,.0f} sq ft"
    if field == "rate_sqft":
        return f"₹{value:,.0f} per sq ft"
    if field == "bathrooms":
        return f"{value:g} bathroom" + ("s" if value != 1 else "")
    if field == "available":
        return "available" if value else "not available"
    if isinstance(value, bool):
        return LABEL.get(field, field) if value else f"no {LABEL.get(field, field)}" if not LABEL[field].startswith("near") \
            else f"not {LABEL[field]}"
    return str(value)


def rules_for(intent: Intent) -> list[Rule]:
    m, out = intent.must_have, []
    if m.city:
        out.append(Rule("city", f"in {m.city}", lambda v: v == m.city))
    if m.localities:
        out.append(Rule("locality", " or ".join(m.localities), lambda v: any(same_place(v, p) for p in m.localities)))
    if m.bhk:
        out.append(Rule("bhk", " or ".join(f"{b:g}" for b in m.bhk) + " BHK", lambda v: float(v) in m.bhk))
    if m.max_price_inr:
        out.append(Rule("price_inr", f"up to {rupees(m.max_price_inr)}", lambda v: v <= m.max_price_inr))
    if m.min_price_inr:
        out.append(Rule("price_inr", f"at least {rupees(m.min_price_inr)}", lambda v: v >= m.min_price_inr))
    if m.min_area_sqft:
        out.append(Rule("area_sqft", f"at least {m.min_area_sqft:,.0f} sq ft", lambda v: v >= m.min_area_sqft))
    if m.not_ground_floor:
        out.append(Rule("floor", "not ground floor", lambda v: v != 0))
    if m.min_floor is not None:
        out.append(Rule("floor", f"{floor_name(m.min_floor)} or higher", lambda v: v >= m.min_floor))
    if m.max_floor is not None:
        out.append(Rule("floor", f"{floor_name(m.max_floor)} or lower", lambda v: v <= m.max_floor))
    out += [Rule(f, LABEL[f], lambda v: v is True) for f in m.features]
    return out


def check(rule: Rule, facts: dict[str, list[dict]]) -> dict:
    now = current(facts.get(rule.field, []))
    results = {rule.ok(f["value"]) for f in now}
    if not now:
        status, reason = "unknown", "no source says"
    elif results == {True}:
        status, reason = "confirmed", show(rule.field, now[0]["value"])
    elif results == {False}:
        status, reason = "contradicted", show(rule.field, now[0]["value"])
    else:
        status, reason = "unknown", "sources disagree: " + " / ".join(sorted({show(rule.field, f["value"]) for f in now}))
    return {"field": rule.field, "label": rule.label, "status": status, "reason": reason}


def check_house(intent: Intent, facts: dict[str, list[dict]]) -> list[dict]:
    checks = [check(r, facts) for r in rules_for(intent)]
    if agreed(current(facts.get("available", []))) is False:
        checks.append({"field": "available", "label": "still for sale", "status": "contradicted", "reason": "not available"})
    return checks


def nice_checks(intent: Intent, facts: dict[str, list[dict]]) -> list[dict]:
    return [check(Rule(f, LABEL[f], lambda v: v is True), facts) for f in intent.nice_to_have.features]


def dropped(checks: list[dict]) -> bool:
    return any(c["status"] == "contradicted" for c in checks)
