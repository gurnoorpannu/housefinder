"""Finds houses in our own store: SQL filters on the must-haves first, then the verifier.

SQL keeps houses with missing values ("IS NULL OR ..."). Dropping them would hide good
houses just because a listing forgot to mention the floor.
"""
from datetime import datetime, timedelta, timezone

from app import db, store, verify
from app.config import FRESH_HOURS
from app.models import Intent

SQL = """
SELECT * FROM listings
WHERE merged_into IS NULL AND available IS NOT FALSE
  AND (%(city)s::text IS NULL      OR city IS NULL      OR city = %(city)s)
  AND (%(bhk)s::numeric[] IS NULL  OR bhk IS NULL       OR bhk = ANY(%(bhk)s))
  AND (%(max_price)s::bigint IS NULL OR price_inr IS NULL OR price_inr <= %(max_price)s)
  AND (%(min_price)s::bigint IS NULL OR price_inr IS NULL OR price_inr >= %(min_price)s)
  AND (%(min_area)s::numeric IS NULL OR area_sqft IS NULL OR area_sqft >= %(min_area)s)
  AND (NOT %(no_ground)s           OR floor IS NULL     OR floor <> 0)
  AND (%(min_floor)s::int IS NULL  OR floor IS NULL     OR floor >= %(min_floor)s)
  AND (%(max_floor)s::int IS NULL  OR floor IS NULL     OR floor <= %(max_floor)s)
ORDER BY last_seen_at DESC LIMIT 200"""


def matching_houses(intent: Intent) -> list[dict]:
    """Houses that break no must-have. Each has its row, facts and checks."""
    m = intent.must_have
    params = {"city": m.city, "bhk": m.bhk or None, "max_price": m.max_price_inr, "min_price": m.min_price_inr,
              "min_area": m.min_area_sqft, "no_ground": m.not_ground_floor, "min_floor": m.min_floor,
              "max_floor": m.max_floor}
    with db.tx() as conn:
        found = with_facts(conn, conn.execute(SQL, params).fetchall(), intent)
    return [h for h in found if not verify.dropped(h["checks"])]


def in_city(intent: Intent) -> list[dict]:
    """Every home known to be in the buyer's city, also those that break a must-have. Used only to show near misses."""
    with db.tx() as conn:
        rows = conn.execute("SELECT * FROM listings WHERE merged_into IS NULL AND available IS NOT FALSE AND city = %s"
                            " ORDER BY last_seen_at DESC LIMIT 300", (intent.must_have.city,)).fetchall()
        return with_facts(conn, rows, intent)


def with_facts(conn, listings: list[dict], intent: Intent) -> list[dict]:
    facts = store.facts_for(conn, [x["id"] for x in listings])
    listings = [x for x in listings if facts[x["id"]]]       # no facts left = it was only on another website
    fresh_after = datetime.now(timezone.utc) - timedelta(hours=FRESH_HOURS)
    return [{**x, "facts": facts[x["id"]], "fresh": x["last_seen_at"] >= fresh_after,
             "checks": verify.check_house(intent, facts[x["id"]]),
             "nice": verify.nice_checks(intent, facts[x["id"]])} for x in listings]


def by_ids(ids: list[int], intent: Intent) -> list[dict]:
    with db.tx() as conn:
        return with_facts(conn, conn.execute("SELECT * FROM listings WHERE id = ANY(%s)", (ids,)).fetchall(), intent)
