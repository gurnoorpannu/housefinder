"""Approval, the call state machine, crashes, and the updated recommendation."""
import psycopg
import pytest
from fastapi.testclient import TestClient

from app import calls, chat, connectors, db, events, providers
from app.main import app

PHONE = "9876543210"
HOUSE = f"3 BHK Rose Towers Sector 82 Mohali, 1500 sq ft, 80 lakh. Call {PHONE}"
OTHER = "3 BHK Palm Heights Sector 70 Mohali, 1650 sq ft, 3rd floor, 88 lakh. Call 9811122233"
ASK = "3BHK in Mohali under 90 lakh, not ground floor"


class Crash(BaseException):
    """Like a killed process: no "except Exception" can catch it."""


def paste(text):
    connectors.queue(connectors.PastedText("broker_message", text))
    while events.work_once():
        pass


def plan(*texts):
    for t in texts:
        paste(t)
    request_id = chat.handle_message(ASK)
    chat.results(request_id)
    calls.prepare(request_id)
    return request_id, db.rows("SELECT * FROM call_jobs ORDER BY id")


def approve(job):
    calls.approve(job["id"], [q["text"] for q in job["questions"]])


def work():
    """Let every waiting time pass, then run all steps that are ready."""
    for _ in range(12):
        db.run("UPDATE call_jobs SET run_after = now(), locked_until = NULL")
        calls.work_once()
        while events.work_once():
            pass


def call_count():
    return db.row("SELECT count(*) AS n FROM simulated_calls")["n"]


def job(i=1):
    return db.row("SELECT * FROM call_jobs WHERE id = %s", (i,))


def answer(*texts, call_id=1):
    phone = providers.SimulatedCall()
    phone.pick_up(call_id)
    for t in texts:
        phone.say(call_id, t)


# ---------- approval ----------

def test_nothing_is_called_without_approval():
    plan(HOUSE)
    work()
    assert job()["state"] == "needs_approval" and call_count() == 0


def test_database_itself_refuses_an_unapproved_call():
    plan(HOUSE)
    for state in ("queued", "calling", "extracting", "done"):
        with pytest.raises(psycopg.errors.CheckViolation):
            db.run("UPDATE call_jobs SET state = %s", (state,))


def test_approval_must_match_the_exact_questions():
    plan(HOUSE)
    with pytest.raises(calls.NotAllowed):
        calls.approve(1, ["Something else"])
    assert job()["state"] == "needs_approval"


def test_declined_call_is_never_made():
    _, [j] = plan(HOUSE)
    calls.decline(1)
    with pytest.raises(calls.NotAllowed):
        approve(j)
    work()
    assert call_count() == 0


def test_one_call_per_broker_even_with_two_houses_and_two_clicks():
    request_id, jobs = plan(HOUSE, HOUSE.replace("Rose Towers Sector 82", "Lily Court Sector 80"))
    calls.prepare(request_id)
    assert len(db.rows("SELECT 1 FROM call_jobs")) == 1
    assert {q["listing_id"] for q in jobs[0]["questions"]} == {1, 2}


# ---------- the whole story ----------

def test_answers_become_facts_and_the_recommendation_changes():
    request_id, jobs = plan(HOUSE, OTHER)
    before = chat.results(request_id)["recommendation"]
    assert before["kind"] == "recommended" and before["house_id"] == 2     # house 1 is cheaper, but its floor is unknown
    rose = next(j for j in jobs if j["questions"][0]["listing_id"] == 1)
    assert [q["field"] for q in rose["questions"]] == ["available", "floor"]
    approve(rose)
    work()
    answer("haan ji available hai", "teesri manzil")
    work()
    assert job(rose["id"])["state"] == "done"
    after = chat.results(request_id)
    assert after["recommendation"]["kind"] == "recommended" and after["recommendation"]["house_id"] == 1
    floor = next(f for f in after["houses"][0]["fields"] if f["field"] == "floor")
    assert floor["proof"][0]["quote"] == "teesri manzil" and floor["proof"][0]["source"] == "Broker call"


def test_ground_floor_answer_rules_the_house_out_and_says_so():
    request_id, [j] = plan(HOUSE)
    approve(j)
    work()
    answer("yes", "ground floor")
    work()
    r = chat.results(request_id)
    assert r["recommendation"]["kind"] == "none"
    assert r["houses"][0]["dropped"] and "ground floor" in r["houses"][0]["checks"][3]["reason"]


def test_agent_says_it_is_an_ai_first_and_asks_only_approved_questions():
    _, [j] = plan(HOUSE)
    approve(j)
    work()
    answer("yes", "2nd")
    said = [t["text"] for t in db.rows("SELECT text FROM call_turns WHERE speaker = 'agent' ORDER BY id")]
    assert said[0].startswith("Hello. I am an AI assistant")
    assert said[0].endswith(j["questions"][0]["text"]) and said[1] == j["questions"][1]["text"] and len(said) == 3


def test_ai_cannot_use_its_own_question_as_proof(ai):
    request_id, [j] = plan(HOUSE)
    approve(j)
    work()
    answer("yes", "I will check and tell you")
    ai({"answers": [{"question_no": 1, "field": "available", "value": True, "quote": "yes"},
                    {"question_no": 2, "field": "floor", "value": 3, "quote": "Which floor is it on?"},
                    {"question_no": 2, "field": "floor", "value": 3, "quote": "I will check"}]})
    work()
    assert chat.results(request_id)["recommendation"]["waiting_on"] == ["not ground floor"]


# ---------- crashes and retries ----------

def test_crash_after_dialling_resumes_without_a_second_call(monkeypatch):
    _, [j] = plan(HOUSE)
    approve(j)
    real = providers.SimulatedCall.start

    def dial_then_crash(self, job, key):
        real(self, job, key)
        raise Crash
    monkeypatch.setattr(providers.SimulatedCall, "start", dial_then_crash)
    with pytest.raises(Crash):
        calls.work_once()
    assert job()["state"] == "calling" and job()["provider_call_id"] is None      # we "forgot" that we dialled
    monkeypatch.setattr(providers.SimulatedCall, "start", real)
    work()
    answer("yes", "3rd floor")
    work()
    assert job()["state"] == "done" and call_count() == 1 and job()["attempts"] == 1


def test_crash_before_dialling_still_makes_exactly_one_call(monkeypatch):
    _, [j] = plan(HOUSE)
    approve(j)
    real = providers.SimulatedCall.start

    def crash(self, job, key):
        raise Crash
    monkeypatch.setattr(providers.SimulatedCall, "start", crash)
    with pytest.raises(Crash):
        calls.work_once()
    monkeypatch.setattr(providers.SimulatedCall, "start", real)
    work()
    assert call_count() == 1


def test_crash_in_the_middle_of_the_conversation_keeps_the_answers():
    _, [j] = plan(HOUSE)
    approve(j)
    work()
    answer("yes")
    db.close()                      # everything in memory is gone; only the database is left
    work()
    providers.SimulatedCall().say(1, "4th floor")
    work()
    assert job()["state"] == "done" and call_count() == 1
    assert db.row("SELECT value FROM facts WHERE field = 'floor'")["value"] == 4


def test_crash_while_reading_answers_saves_facts_once(monkeypatch):
    _, [j] = plan(HOUSE)
    approve(j)
    work()
    answer("yes", "4th floor")
    real = events.add
    db.run("UPDATE call_jobs SET run_after = now()")
    calls.work_once()                                      # calling -> extracting

    def crash(*a, **k):
        real(*a, **k)
        raise Crash
    monkeypatch.setattr(events, "add", crash)
    with pytest.raises(Crash):
        calls.work_once()
    assert not db.rows("SELECT 1 FROM events WHERE kind = 'facts'")     # rolled back together with "done"
    monkeypatch.setattr(events, "add", real)
    work()
    assert job()["state"] == "done" and len(db.rows("SELECT 1 FROM events WHERE kind = 'facts'")) == 1


def test_no_answer_waits_then_retries_then_gives_up():
    _, [j] = plan(HOUSE)
    approve(j)
    for i in range(1, calls.MAX_DIALS + 1):
        work()
        providers.SimulatedCall().end(i)
        db.run("UPDATE call_jobs SET run_after = now()")
        calls.work_once()
        if i < calls.MAX_DIALS:
            wait = db.row("SELECT extract(epoch FROM run_after - now()) AS s FROM call_jobs")["s"]
            assert job()["state"] == "queued" and wait > 20 * 2 ** (i - 1)
    assert job()["state"] == "failed" and "Nobody answered" in job()["last_error"] and call_count() == 3


def test_two_workers_cannot_take_the_same_call():
    _, [j] = plan(HOUSE)
    approve(j)
    assert calls.claim()["id"] == 1 and calls.claim() is None


def test_hanging_up_early_keeps_what_was_said():
    request_id, [j] = plan(HOUSE)
    approve(j)
    work()
    answer("yes")
    providers.SimulatedCall().end(1)
    work()
    assert job()["state"] == "done"
    assert chat.results(request_id)["recommendation"]["waiting_on"] == ["not ground floor"]


def test_call_flow_through_the_web_api():
    paste(HOUSE)
    client = TestClient(app)
    r = client.post("/api/requests", json={"text": ASK}).json()
    client.post(f"/api/requests/{r['id']}/calls", json={})
    [j] = client.get(f"/api/requests/{r['id']}").json()["calls"]
    assert j["provider"] == "simulated"
    assert client.post(f"/api/calls/{j['id']}/approve", json={"questions_seen": []}).status_code == 409
    assert client.post(f"/api/calls/{j['id']}/approve").status_code == 422       # an empty click from another site is refused
    seen = [q["text"] for q in j["questions"]]
    assert client.post(f"/api/calls/{j['id']}/approve", json={"questions_seen": seen}).status_code == 200
    work()
    [c] = client.get("/api/broker/calls").json()
    client.post(f"/api/broker/calls/{c['id']}", json={"action": "pick_up"})
    client.post(f"/api/broker/calls/{c['id']}", json={"action": "say", "text": "yes"})
    client.post(f"/api/broker/calls/{c['id']}", json={"action": "say", "text": "5th floor"})
    work()
    assert client.get(f"/api/requests/{r['id']}").json()["recommendation"]["kind"] == "recommended"
