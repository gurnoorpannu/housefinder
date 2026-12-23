"""Embeddings and Twilio, with fake services."""
import base64
import hashlib
import hmac

import httpx
import pytest
from fastapi.testclient import TestClient

from app import calls, chat, connectors, db, embeddings, events, providers, twilio_call
from app.config import settings
from app.main import app

A = "3 BHK Rose Towers Sector 82 Mohali, 1500 sq ft, 2nd floor, 80 lakh, quiet lane. Call 9876543210"
B = "3 BHK Palm Heights Sector 70 Mohali, 1650 sq ft, 3rd floor, 80 lakh, on the highway. Call 9811122233"


def paste(*texts):
    for t in texts:
        connectors.queue(connectors.PastedText("broker_message", t))
    while events.work_once():
        pass


# ---------- embeddings ----------

def test_vague_wish_changes_the_order_but_is_not_a_fact(monkeypatch):
    monkeypatch.setattr(embeddings, "enabled", lambda: True)
    monkeypatch.setattr(embeddings, "_fetch", lambda text: [1.0, 0.1] if "quiet" in text or "peaceful" in text else [0.1, 1.0])
    paste(B, A)
    r = chat.results(chat.handle_message("3BHK in Mohali under 90 lakh, peaceful area"))
    assert [h["name"].split(", ")[1] for h in r["houses"]] == ["Rose Towers", "Palm Heights"]
    assert r["houses"][0]["wish_match"] > 0.9 > r["houses"][1]["wish_match"]
    assert not db.rows("SELECT 1 FROM facts WHERE field ILIKE '%%peace%%' OR field = 'wishes'")


def test_without_a_key_the_user_hears_that_a_wish_was_not_used():
    r = chat.results(chat.handle_message("3BHK in Mohali under 90 lakh, peaceful area"))
    assert any("peaceful" in n and "needs an AI key" in n for n in r["notes"])


# ---------- Twilio ----------

@pytest.fixture
def twilio(monkeypatch):
    """A fake Twilio. Returns the list of requests it received."""
    for name, value in {"call_provider": "twilio", "allowed_test_numbers": frozenset({"+919876543210"}), "twilio_account_sid": "AC1",
                        "twilio_auth_token": "token", "twilio_from_number": "+15550100", "public_base_url": "https://demo.example"}.items():
        monkeypatch.setattr(settings, name, value)
    seen = []

    def request(method, url, **kw):
        seen.append((method, url, kw.get("data")))
        return httpx.Response(200, json={"sid": "CA1", "status": "in-progress"}, request=httpx.Request(method, url))
    monkeypatch.setattr(twilio_call.httpx, "request", request)
    return seen


def plan():
    paste(A, B)
    request_id = chat.handle_message("3BHK in Mohali under 90 lakh")
    chat.results(request_id)
    return calls.prepare(request_id), db.rows("SELECT * FROM call_jobs")


def approve(job):
    calls.approve(job["id"], [q["text"] for q in job["questions"]])


def dialled(seen):
    return [s for s in seen if s[0] == "POST"]


def test_only_allowed_numbers_can_be_planned_or_dialled(twilio, monkeypatch):
    notes, jobs = plan()
    assert [j["broker_key"] for j in jobs] == ["+919876543210"] and "ALLOWED_TEST_NUMBERS" in notes[0]
    approve(jobs[0])
    monkeypatch.setattr(settings, "allowed_test_numbers", frozenset())     # removed from the list after approval
    calls.work_once()
    assert dialled(twilio) == []


def test_unsure_call_is_never_redialled(twilio, monkeypatch):
    _, [job] = plan()
    approve(job)

    def slow(method, url, **kw):
        twilio.append((method, url, None))
        raise httpx.ReadTimeout("no answer")
    monkeypatch.setattr(twilio_call.httpx, "request", slow)
    for _ in range(5):
        db.run("UPDATE call_jobs SET run_after = now(), locked_until = NULL")
        calls.work_once()
    assert len(dialled(twilio)) == 1
    assert "cannot tell" in db.row("SELECT last_error FROM call_jobs")["last_error"]


def test_crash_while_dialling_a_real_phone_stops_for_a_person(twilio):
    _, [job] = plan()
    approve(job)
    db.run("UPDATE call_jobs SET state = 'calling', attempts = 1")        # crashed before the call id was saved
    calls.work_once()
    assert db.row("SELECT state FROM call_jobs")["state"] == "failed" and dialled(twilio) == []


def signed(client, path, form):
    text = "https://demo.example" + path + "".join(k + form[k] for k in sorted(form))
    sig = base64.b64encode(hmac.new(b"token", text.encode(), hashlib.sha1).digest()).decode()
    return client.post(path, data=form, headers={"X-Twilio-Signature": sig})


def test_twilio_conversation_and_signature(twilio):
    _, [job] = plan()
    approve(job)
    calls.work_once()
    assert len(dialled(twilio)) == 1
    client, path = TestClient(app), f"/twilio/voice/{job['id']}"
    assert client.post(path, data={"SpeechResult": "yes"}).status_code == 403
    first = signed(client, path, {"CallSid": "CA1"})
    assert first.status_code == 200 and "I am an AI assistant" in first.text
    last = signed(client, path, {"CallSid": "CA1", "SpeechResult": "yes"})
    assert "Goodbye" in last.text and "<Hangup/>" in last.text
    assert db.row("SELECT text FROM call_turns WHERE speaker = 'broker'")["text"] == "yes"


def test_public_address_reaches_only_the_twilio_page():
    client = TestClient(app, base_url="https://demo.example")
    assert client.get("/").status_code == 403 and client.get("/api/traces").status_code == 403


def test_simulated_is_the_default():
    assert isinstance(providers.get("simulated"), providers.SimulatedCall) and settings.call_provider == "simulated"
