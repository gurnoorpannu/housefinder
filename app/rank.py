"""Orders the houses and explains the choice. Plain code, so every reason is true by construction."""
from app.models import Intent
from app.parse import rupees
from app.verify import dropped

# How much each part counts, out of 100.
NICE, PRICE, SOURCE = 70, 20, 10
SOURCE_SCORE = {"call_transcript": 1.0, "broker_message": 0.8, "pasted_listing": 0.5, "web_search": 0.2}


def unknowns(house: dict) -> list[dict]:
    return [c for c in house["checks"] if c["status"] == "unknown"]


def score(house: dict, intent: Intent) -> dict:
    """Points for wishes met, room under the budget, and how good the sources are."""
    parts = {}
    met = [1.0 if c["status"] == "confirmed" else 0.0 for c in house["nice"]]
    met += [house["wish_match"]] if house.get("wish_match") is not None else []
    parts["wishes"] = NICE * sum(met) / len(met) if met else 0.0
    limit = intent.must_have.max_price_inr
    if limit and house["price_inr"]:
        room = max(0.0, 1 - house["price_inr"] / limit)
        parts["price"] = PRICE * min(room / 0.25, 1.0)       # 25% under budget already gets full points
    best = [SOURCE_SCORE[f["source_type"]] for facts in house["facts"].values() for f in facts]
    parts["source"] = SOURCE * max(best, default=0)
    return {"total": round(sum(parts.values()), 1), **{k: round(v, 1) for k, v in parts.items()}}


def order(houses: list[dict], intent: Intent) -> list[dict]:
    """Fewest unknown must-haves first, then the highest score, then the lower price."""
    for h in houses:
        h["score"] = score(h, intent)
    return sorted(houses, key=lambda h: (len(unknowns(h)), -h["score"]["total"], not h["fresh"],
                                         h["price_inr"] or 10**12, h["id"]))


def name(house: dict) -> str:
    parts = [f"{house['bhk']:g} BHK" if house["bhk"] else None, house["building"], house["locality"]]
    return ", ".join(p for p in parts if p) or f"House {house['id']}"


def why_lost(house: dict, winner: dict) -> list[str]:
    """Real differences between this house and the winner."""
    if bad := [c for c in house["checks"] if c["status"] == "contradicted"]:
        return [f"breaks a must-have: {c['label']} (it is {c['reason']})" for c in bad]
    reasons = [f"not confirmed: {c['label']} ({c['reason']})" for c in unknowns(house)
               if c["label"] not in {u["label"] for u in unknowns(winner)}]
    won = {c["label"] for c in winner["nice"] if c["status"] == "confirmed"}
    for c in house["nice"]:
        if c["label"] in won and c["status"] != "confirmed":
            reasons.append(f"no proof of: {c['label']}" if c["status"] == "unknown" else f"{c['label']}: {c['reason']}")
    if house["price_inr"] and winner["price_inr"] and house["price_inr"] > winner["price_inr"]:
        reasons.append(f"{rupees(house['price_inr'] - winner['price_inr'])} more expensive")
    if not reasons and house["score"]["source"] < winner["score"]["source"]:
        reasons.append("its facts come from a weaker source")
    if not reasons and not house["fresh"] and winner["fresh"]:
        reasons.append("not seen in the last 24 hours")
    if not reasons:
        reasons.append("lower total score" if house["score"]["total"] < winner["score"]["total"] else "equally good; listed later")
    return reasons


def recommend(houses: list[dict], intent: Intent) -> dict:
    """Pick one house. It is a real recommendation only if every must-have is confirmed."""
    alive = [h for h in houses if not dropped(h["checks"])]
    if not alive:
        return {"kind": "none", "text": "No house in our data meets all your must-haves."}
    best = alive[0]
    pending = [c["label"] for c in unknowns(best)]
    good = [c["label"] for c in best["nice"] if c["status"] == "confirmed"]
    why = ["every must-have is confirmed" if not pending else f"{len(best['checks']) - len(pending)} of {len(best['checks'])} must-haves are confirmed"]
    if good:
        why.append("also " + ", ".join(good))
    limit = intent.must_have.max_price_inr
    if limit and best["price_inr"] and best["price_inr"] < limit:
        why.append(f"{rupees(limit - best['price_inr'])} under your budget")
    return {"kind": "best_so_far" if pending else "recommended", "house_id": best["id"], "name": name(best),
            "why": why, "waiting_on": pending}
