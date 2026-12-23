"""Decides whether two listings are the same house, and merges them.

A wrong merge is worse than a missed one: it mixes the facts of two homes. So we merge
only when everything important matches. If something is missing we only write down
"possible duplicate". Every decision is logged with its reasons, and a merge can be undone.
"""
from app import db, store
from app.extract import is_index
from app.parse import rupees, same_place

AREA_TOLERANCE = 0.02      # 2%: brokers round 1,648 to 1,650
PRICE_TOLERANCE = 0.03     # 3%: small differences between brokers


def _gap(a, b) -> float:
    return abs(float(a) - float(b)) / max(float(a), float(b))


def compare(a: dict, b: dict) -> tuple[str, list[str]]:
    """Returns ("merged" | "possible_duplicate" | "different", reasons)."""
    reasons, missing = [], []
    for field in ("city", "locality", "building", "unit"):
        if a[field] and b[field]:
            if not same_place(a[field], b[field]):
                return "different", [f"{field}: {a[field]} / {b[field]}"]
            reasons.append(f"same {field}: {a[field]}")
        elif field in ("locality", "building"):
            missing.append(field)
    for field in ("bhk", "floor"):
        if a[field] is not None and b[field] is not None:
            if a[field] != b[field]:
                return "different", [f"{field}: {a[field]:g} / {b[field]:g}"]
            reasons.append(f"same {field}: {a[field]:g}")
        elif field == "bhk":
            missing.append(field)
        else:
            reasons.append("floor not stated by both")

    if a["area_sqft"] and b["area_sqft"]:
        if a["area_type"] and b["area_type"] and a["area_type"] != b["area_type"]:
            missing.append("area of the same type (carpet and built-up cannot be compared)")
        elif (gap := _gap(a["area_sqft"], b["area_sqft"])) > AREA_TOLERANCE:
            return "different", [f"area: {a['area_sqft']:g} / {b['area_sqft']:g} sq ft"]
        else:
            reasons.append(f"area within {gap:.1%}")
    else:
        missing.append("area")

    if a["price_inr"] and b["price_inr"]:
        gap = _gap(a["price_inr"], b["price_inr"])
        if gap > 0.15:
            return "different", [f"price: {rupees(a['price_inr'])} / {rupees(b['price_inr'])}"]
        if gap > PRICE_TOLERANCE:
            missing.append(f"close price ({gap:.0%} apart)")
        else:
            reasons.append(f"price within {gap:.1%}")
    else:
        missing.append("price")
    if missing:
        return "possible_duplicate", reasons + [f"not sure: {m}" for m in missing]
    return "merged", reasons


def _log(conn, kept: int, other: int, decision: str, reasons: list[str]) -> None:
    conn.execute("INSERT INTO merge_log (kept_id, other_id, decision, reasons) VALUES (%s, %s, %s, %s)",
                 (kept, other, decision, db.Jsonb(reasons)))


def _merge(conn, a: dict, b: dict, reasons: list[str]) -> int:
    kept, other = sorted((a["id"], b["id"]))       # the older house keeps its number
    conn.execute("UPDATE listings SET merged_into = %s WHERE id = %s OR merged_into = %s", (kept, other, other))
    conn.execute("UPDATE listings SET last_seen_at = greatest(last_seen_at, (SELECT last_seen_at FROM listings WHERE id = %s)),"
                 " broker_phone = coalesce(broker_phone, (SELECT broker_phone FROM listings WHERE id = %s)) WHERE id = %s",
                 (other, other, kept))
    _log(conn, kept, other, "merged", reasons)
    store.rebuild(conn, kept)
    return kept


def resolve(conn, listing_id: int) -> int:
    """Compare one house with likely duplicates. Returns the id it lives under afterwards."""
    conn.execute("SELECT pg_advisory_xact_lock(44)")       # one resolver at a time, so A->B and B->A cannot cross
    me = conn.execute("SELECT * FROM listings WHERE id = %s", (listing_id,)).fetchone()
    if me["merged_into"]:
        return me["merged_into"]
    others = conn.execute(
        """SELECT o.* FROM listings o
           WHERE o.merged_into IS NULL AND o.id <> %(id)s
             AND (o.city IS NULL OR %(city)s::text IS NULL OR o.city = %(city)s)
             AND (o.bhk IS NULL OR %(bhk)s::numeric IS NULL OR o.bhk = %(bhk)s)
             -- two houses in one message are two houses, whatever they look like
             AND NOT EXISTS (SELECT 1 FROM facts f1 JOIN listings l1 ON l1.id = f1.listing_id
                             JOIN facts f2 ON f2.document_id = f1.document_id JOIN listings l2 ON l2.id = f2.listing_id
                             WHERE coalesce(l1.merged_into, l1.id) = o.id AND coalesce(l2.merged_into, l2.id) = %(id)s)
             -- pairs a person has separated stay separate
             AND NOT EXISTS (SELECT 1 FROM merge_log m WHERE m.decision = 'unmerged'
                             AND least(m.kept_id, m.other_id) = least(o.id, %(id)s)
                             AND greatest(m.kept_id, m.other_id) = greatest(o.id, %(id)s))
           ORDER BY o.id""", {"id": me["id"], "city": me["city"], "bhk": me["bhk"]}).fetchall()
    for other in others:
        same_page = _same_web_page(conn, me["id"], other["id"])
        decision, reasons = compare(me, other)
        if same_page and decision == "possible_duplicate":
            decision, reasons = "merged", ["same web page, seen again"] + reasons
        if decision == "merged":
            return resolve(conn, _merge(conn, me, other, reasons))
        if decision == "possible_duplicate" and me["locality"] and other["locality"] and not conn.execute(
                "SELECT 1 FROM merge_log WHERE kept_id = %s AND other_id = %s AND decision = 'possible_duplicate'",
                tuple(sorted((me["id"], other["id"])))).fetchone():
            _log(conn, *sorted((me["id"], other["id"])), decision, reasons)
    return me["id"]


def _same_web_page(conn, a: int, b: int) -> bool:
    """The same page about ONE home, seen again. Two homes from one index page do not count."""
    pages = conn.execute(
        """SELECT d1.masked_text AS a, d2.masked_text AS b
           FROM facts f1 JOIN documents d1 ON d1.id = f1.document_id AND d1.source_type = 'web_search',
                facts f2 JOIN documents d2 ON d2.id = f2.document_id
           WHERE f1.listing_id = %s AND f2.listing_id = %s AND d1.url = d2.url LIMIT 1""", (a, b)).fetchone()
    return bool(pages) and not is_index(pages["a"]) and not is_index(pages["b"])


def unmerge(listing_id: int) -> bool:
    """Undo a merge. The pair is remembered, so it is not merged again."""
    with db.tx() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(44)")
        me = conn.execute("SELECT merged_into FROM listings WHERE id = %s", (listing_id,)).fetchone()
        if not me or not me["merged_into"]:
            return False
        conn.execute("UPDATE listings SET merged_into = NULL WHERE id = %s", (listing_id,))
        _log(conn, me["merged_into"], listing_id, "unmerged", ["separated by the user"])
        store.rebuild(conn, listing_id)
        store.rebuild(conn, me["merged_into"])
    return True
