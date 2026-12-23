"""When no home surely fits: the nearest ones, and what the buyer would have to change to get each.

Plain code, no AI. These homes break a must-have, so they are shown apart and never as a recommendation.
"""
from app import rank, retrieve
from app.models import Intent
from app.parse import rupees
from app.verify import floor_name

SHOW_AT_MOST = 5
ALWAYS = 3                  # show this many even if they are far; more only if they are near
NEAR = 1.0                  # 1.0 = for example double the budget
MOST_CHANGES = 2            # a home that breaks three must-haves is not close
NEVER = {"city", "available"}   # another city or a sold home is not "close"


def change_for(check: dict, house: dict, intent: Intent) -> tuple[str, float]:
    """One broken must-have -> (what to change, how big that change is; 0 = nothing)."""
    must, field = intent.must_have, check["field"]
    if field == "price_inr":
        price, limit = house["price_inr"], must.max_price_inr
        if limit and price > limit:
            return f"Raise your budget by {rupees(price - limit)}, to {rupees(price)}", (price - limit) / limit
        return f"Lower your minimum price to {rupees(price)}", (must.min_price_inr - price) / must.min_price_inr
    if field == "bhk":
        wanted = " or ".join(f"{b:g}" for b in must.bhk)
        return f"Choose {house['bhk']:g} BHK instead of {wanted} BHK", 0.5 * min(abs(b - house["bhk"]) for b in must.bhk)
    if field == "locality":
        return f"Look in {house['locality']} instead of {' or '.join(must.localities)}", 0.3
    if field == "floor":
        return f"Accept the {floor_name(house['floor'])}", 0.3
    if field == "area_sqft":
        return f"Accept {house['area_sqft']:,.0f} sq ft", (must.min_area_sqft - house["area_sqft"]) / must.min_area_sqft
    return f"Accept: {check['reason']}", 0.3


def find(intent: Intent, leave_out: set[int]) -> list[dict]:
    """Homes in the same city that break one or two must-haves, nearest first. Each gets `changes`."""
    close = []
    for h in retrieve.in_city(intent):
        broken = [c for c in h["checks"] if c["status"] == "contradicted"]
        if h["id"] in leave_out or not 1 <= len(broken) <= MOST_CHANGES or any(c["field"] in NEVER for c in broken):
            continue
        if any(c["field"] in ("price_inr", "bhk", "locality", "floor", "area_sqft") and h[c["field"]] is None for c in broken):
            continue                    # sources disagree about the value, so we cannot say what to change
        changes = [change_for(c, h, intent) for c in broken]
        h["changes"] = [text for text, _ in changes]
        h["score"] = rank.score(h, intent)
        h["distance"] = sum(size for _, size in changes) + 0.1 * len(rank.unknowns(h))
        close.append(h)
    close.sort(key=lambda h: (len(h["changes"]), h["distance"], h["id"]))
    return [h for i, h in enumerate(close[:SHOW_AT_MOST]) if i < ALWAYS or h["distance"] <= NEAR]
