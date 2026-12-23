"""Queue, duplicate merging, ranking, and the chat flow in no-AI mode."""
import threading

import pytest
from fastapi.testclient import TestClient

from app import chat, connectors, db, events, rank, resolver
from app.main import app
from app.resolver import compare

A = "Palm Heights, Sector 70 Mohali\n3 BHK, 1650 sq ft super, 3rd floor, price 85 lakh, parking. Call 9876543210"
B = "3 BHK available in Palm Heights sec-70 Mohali. 1648 sqft super built up. Demand 84.5 lac. 3rd floor. School 5 min walk. 9811122233"


def work():
    while events.work_once():
        pass


def paste(text, kind="broker_message", city=None):
    ids = connectors.queue(connectors.PastedText(kind, text, city))
    work()
    return ids[0]


def houses():
    return db.rows("SELECT * FROM listings WHERE merged_into IS NULL ORDER BY id")


def test_duplicates_merge_and_the_reason_is_logged():
    paste(A)
    paste(B)
    [house] = houses()
    log = db.row("SELECT * FROM merge_log WHERE decision = 'merged'")
    assert any("Palm Heights" in r for r in log["reasons"]) and any("price within" in r for r in log["reasons"])
    assert len(db.rows("SELECT 1 FROM facts WHERE field = 'price_inr'")) == 2     # both prices are kept
    assert house["floor"] == 3


def test_messy_lower_case_message_still_merges():
    paste(A)
    paste("3bhk palm heights sec-70 mohali 1648 sqft super 3rd floor demand 84 lac nego")
    assert len(houses()) == 1


def test_two_flats_in_one_building_do_not_merge():
    paste(A)
    paste(A.replace("3rd floor", "5th floor").replace("9876543210", "9811122233"))
    assert len(houses()) == 2


def test_two_similar_flats_in_one_message_do_not_merge():
    paste("Palm Heights, Sector 70 Mohali\n3 BHK 1650 sq ft 85 lakh\n3 BHK 1650 sq ft 85 lakh corner")
    assert len(houses()) == 2


def test_missing_building_is_only_a_possible_duplicate():
    paste(A)
    paste("3 BHK Sector 70 Mohali 1650 sq ft super 3rd floor 85 lakh")
    assert len(houses()) == 2
    assert db.row("SELECT decision FROM merge_log")["decision"] == "possible_duplicate"


def test_carpet_and_super_area_are_not_compared():
    base = {"city": "Mohali", "locality": "Sector 70", "building": "Palm Heights", "unit": None, "bhk": 3, "floor": 3,
            "price_inr": 8500000}
    decision, _ = compare(base | {"area_sqft": 1200, "area_type": "carpet"}, base | {"area_sqft": 1650, "area_type": "super_built_up"})
    assert decision == "possible_duplicate"


def test_a_merge_can_be_undone_and_stays_undone():
    paste(A)
    paste(B)
    other = db.row("SELECT id FROM listings WHERE merged_into IS NOT NULL")["id"]
    assert resolver.unmerge(other) and len(houses()) == 2
    with db.tx() as conn:
        resolver.resolve(conn, other)
    assert len(houses()) == 2


# ---------- queue ----------

def test_same_text_is_queued_and_saved_once():
    paste(A)
    paste(A)
    assert len(db.rows("SELECT 1 FROM events")) == 1 and len(db.rows("SELECT 1 FROM listings")) == 1


def test_a_message_is_never_saved_without_its_queue_entry(monkeypatch):
    def crash(*a, **k):
        raise RuntimeError("crash between saving and queueing")
    monkeypatch.setattr(events, "add", crash)
    with pytest.raises(RuntimeError):
        connectors.queue(connectors.PastedText("broker_message", A))
    assert not db.rows("SELECT 1 FROM documents")


def test_two_workers_never_take_the_same_event():
    with db.tx() as conn:
        for i in range(20):
            events.add(conn, "document", {"document_id": 0}, f"k{i}")
    taken, barrier = [], threading.Barrier(4)

    def worker():
        barrier.wait()
        while e := events.claim():
            taken.append(e["id"])
    threads = [threading.Thread(target=worker) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(taken) == list(range(1, 21))


def test_event_of_a_crashed_worker_is_picked_up_again():
    connectors.queue(connectors.PastedText("broker_message", A))
    events.claim()                      # this worker "crashes" here
    assert events.claim() is None
    db.run("UPDATE events SET locked_until = now() - interval '1 second'")
    work()
    assert len(houses()) == 1


def test_a_failing_event_is_retried_later_then_given_up(monkeypatch):
    def broken(_):
        raise RuntimeError("boom")
    monkeypatch.setitem(events.HANDLERS, "document", broken)
    connectors.queue(connectors.PastedText("broker_message", A))
    for _ in range(events.MAX_ATTEMPTS):
        events.work_once()
        assert not events.work_once()                       # it waits before trying again
        db.run("UPDATE events SET run_after = now()")
    assert db.row("SELECT status, attempts FROM events") == {"status": "failed", "attempts": events.MAX_ATTEMPTS}


# ---------- the whole query, through the web API, without any AI ----------

def ask(client, text, chat_id=None):
    r = client.post("/api/requests", json={"text": text, "chat_id": chat_id})
    assert r.status_code == 200
    return r.json()


def test_full_request_with_proof_and_reasons():
    paste(A)
    paste("3 BHK Orchid Greens Sector 88 Mohali, 1720 sq ft, 4th floor, 88 lakh, school 2 min walk")
    paste("3 BHK Rose Towers Sector 82 Mohali, 1500 sq ft, 80 lakh, near school")          # floor not stated
    paste("3 BHK Lily Court Sector 80 Mohali, 1500 sq ft, 2nd floor, 95 lakh, near school")  # over budget
    client = TestClient(app)
    r = ask(client, "3BHK in Mohali under 90 lakh, not ground floor, near a school")
    assert [h["name"] for h in r["houses"]] == ["3 BHK, Orchid Greens, Sector 88", "3 BHK, Palm Heights, Sector 70",
                                                "3 BHK, Rose Towers, Sector 82"]
    assert r["recommendation"]["kind"] == "recommended" and r["recommendation"]["house_id"] == r["houses"][0]["id"]
    assert r["houses"][1]["lost_because"] == ["no proof of: near a school"]
    assert r["houses"][2]["lost_because"][0].startswith("not confirmed: not ground floor")
    assert all(p["quote"] and p["source"] for h in r["houses"] for f in h["fields"] for p in f["proof"])
    assert "9876543210" not in str(r)
    assert any("No-AI mode" in n for n in r["notes"])


def test_question_then_answer_then_changed_requirement():
    paste(A)
    client = TestClient(app)
    first = ask(client, "3bhk chahiye mohali mein")
    assert first["status"] == "needs_answer" and "budget" in first["question"]
    second = ask(client, "80 lakh", first["chat_id"])
    assert second["recommendation"]["kind"] == "none"
    third = ask(client, "budget 90 lakh kar do", first["chat_id"])
    assert third["recommendation"]["kind"] == "recommended" and "in Mohali" in third["must_have"]


def test_no_recommendation_while_a_must_have_is_unknown():
    paste("3 BHK Rose Towers Sector 82 Mohali, 1500 sq ft, 80 lakh")
    r = ask(TestClient(app), "3BHK in Mohali under 90 lakh, not ground floor")
    assert r["recommendation"]["kind"] == "best_so_far" and r["recommendation"]["waiting_on"] == ["not ground floor"]


def test_user_added_city_is_marked_as_such():
    paste("3 BHK Rose Towers Sector 82, 1500 sq ft, 80 lakh", city="Mohali")
    assert "added by the user" in db.row("SELECT masked_text FROM documents")["masked_text"]
    assert houses()[0]["city"] == "Mohali"


def test_order_puts_fewest_unknowns_first():
    request = {"id": 1, "intent": {"must_have": {"city": "Mohali"}}, "shown_ids": []}
    paste("2 BHK Rose Towers Sector 82, 1500 sq ft, 40 lakh")          # cheaper, but the city is unknown
    paste(A)
    _, found, _ = chat.ranked(request)
    assert [len(rank.unknowns(h)) for h in found] == [0, 1]
