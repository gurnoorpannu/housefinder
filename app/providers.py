"""Ways to place a call. The workflow in calls.py knows only the four methods of CallProvider."""
from typing import Protocol

from app import conversation, db


class NotSent(Exception):
    """The call certainly did not go out, so trying again is safe."""


class Unsure(Exception):
    """The call may have gone out. Never dial again on its own; a person must check."""


class CallProvider(Protocol):
    def allowed(self, phone: str | None) -> str | None:
        """None if this number may be called, or the reason why not."""

    def start(self, job: dict, call_key: str) -> str:
        """Place the call and return the provider's call id."""

    def find(self, call_key: str) -> str | None:
        """After a crash: the id if this call went out, None if it certainly did not, or raise Unsure."""

    def status(self, call_id: str) -> str:
        """"active", "ended" or "no_answer"."""


class SimulatedCall:
    """No phone is used. A person plays the broker on the /broker page.

    call_key is unique in the table, so asking twice for the same call still gives one call.
    """

    def allowed(self, phone: str | None) -> str | None:
        return None

    def start(self, job: dict, call_key: str) -> str:
        db.run("INSERT INTO simulated_calls (call_key, job_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (call_key, job["id"]))
        return self.find(call_key)

    def find(self, call_key: str) -> str | None:
        r = db.row("SELECT id FROM simulated_calls WHERE call_key = %s", (call_key,))
        return str(r["id"]) if r else None

    def status(self, call_id: str) -> str:
        s = db.row("SELECT status FROM simulated_calls WHERE id = %s", (int(call_id),))["status"]
        return s if s in ("ended", "no_answer") else "active"

    # ---------- used by the /broker page ----------

    def pick_up(self, call_id: int) -> None:
        r = db.row("UPDATE simulated_calls SET status = 'in_progress' WHERE id = %s AND status = 'ringing' RETURNING job_id", (call_id,))
        if r:
            conversation.advance(r["job_id"])

    def say(self, call_id: int, text: str) -> None:
        r = db.row("SELECT job_id FROM simulated_calls WHERE id = %s AND status = 'in_progress'", (call_id,))
        if r and conversation.advance(r["job_id"], text)[1]:
            self.end(call_id)

    def end(self, call_id: int) -> None:
        db.run("UPDATE simulated_calls SET status = CASE WHEN status = 'ringing' THEN 'no_answer' ELSE 'ended' END"
               " WHERE id = %s AND status IN ('ringing', 'in_progress')", (call_id,))


def get(name: str) -> CallProvider:
    from app.twilio_call import TwilioCall     # here, because twilio_call uses NotSent and Unsure from this file
    return {"simulated": SimulatedCall, "twilio": TwilioCall}[name]()
