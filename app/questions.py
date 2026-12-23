"""Which questions to ask a broker. Written by code from what is unknown, so the user approves exact text."""
from app import rank
from app.store import SOURCE_RANK

ASK = {
    "available": "Is it still for sale?",
    "price_inr": "What is the asking price, in lakh or crore?",
    "floor": "Which floor is it on?",
    "area_sqft": "What is the area in square feet?",
    "bhk": "How many bedrooms does it have?",
    "city": "Which city is it in?",
    "locality": "Which sector or locality is it in?",
    "near_school": "Is there a school nearby?", "near_metro": "Is there a metro station nearby?",
    "near_hospital": "Is there a hospital nearby?", "near_park": "Is there a park nearby?",
    "near_market": "Is there a market nearby?", "parking": "Does it have car parking?", "lift": "Does the building have a lift?",
    "power_backup": "Does it have power backup?", "gated_society": "Is it in a gated society?", "furnished": "Is it furnished?",
    "ready_to_move": "Is it ready to move in?", "balcony": "Does it have a balcony?", "pet_friendly": "Are pets allowed?",
}


def for_house(house: dict) -> list[dict]:
    """One question per unknown must-have or wish, plus "still for sale?" unless a broker already said so."""
    fields = [c["field"] for c in house["checks"] + house["nice"] if c["status"] == "unknown"]
    told = any(SOURCE_RANK[f["source_type"]] >= SOURCE_RANK["broker_message"] for f in house["facts"].get("available", []))
    if not told or not house["fresh"]:
        fields.insert(0, "available")
    return [{"listing_id": house["id"], "field": f, "text": f"About the {rank.name(house)}: {ASK[f]}"}
            for f in dict.fromkeys(fields)]
