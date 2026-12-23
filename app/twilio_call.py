"""Real phone calls through Twilio. Off unless CALL_PROVIDER=twilio.

NOT TESTED WITH A REAL CALL: the tests use a fake Twilio. Three safety rules:
  - only numbers in ALLOWED_TEST_NUMBERS are dialled, checked again right before dialling;
  - if we cannot tell whether a call went out, we stop (Unsure) and never redial;
  - webhooks must carry a valid Twilio signature.
"""
import base64
import hashlib
import hmac
from xml.sax.saxutils import escape

import httpx

from app import conversation
from app.config import settings
from app.providers import NotSent, Unsure

API = "https://api.twilio.com/2010-04-01/Accounts"
MAX_SILENCE = 3


class TwilioCall:
    def allowed(self, phone: str | None) -> str | None:
        if not phone:
            return "we have no phone number for this broker."
        if phone not in settings.allowed_test_numbers:
            return "this number is not in ALLOWED_TEST_NUMBERS, so it will not be called."
        return None

    def _request(self, method: str, path: str, data: dict | None = None) -> httpx.Response:
        return httpx.request(method, f"{API}/{settings.twilio_account_sid}/{path}", data=data, timeout=10,
                             auth=(settings.twilio_account_sid, settings.twilio_auth_token))

    def start(self, job: dict, call_key: str) -> str:
        if reason := self.allowed(job["broker_key"]):
            raise NotSent(reason)
        if not settings.public_base_url.startswith("https://"):
            raise NotSent("PUBLIC_BASE_URL is not set to an https address")
        try:
            r = self._request("POST", "Calls.json", {
                "To": job["broker_key"], "From": settings.twilio_from_number,
                "Url": f"{settings.public_base_url}/twilio/voice/{job['id']}", "Method": "POST"})
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise NotSent("could not reach Twilio") from e
        except httpx.HTTPError as e:
            raise Unsure("Twilio did not answer in time") from e
        if 400 <= r.status_code < 500:
            raise NotSent(f"Twilio refused with error {r.status_code}")
        if r.status_code >= 500:
            raise Unsure(f"Twilio had error {r.status_code}")
        return r.json()["sid"]

    def find(self, call_key: str) -> str | None:
        raise Unsure("the app stopped while dialling")     # Twilio does not store our key, so we cannot ask

    def status(self, call_id: str) -> str:
        r = self._request("GET", f"Calls/{call_id}.json")
        r.raise_for_status()
        return {"completed": "ended", "busy": "no_answer", "no-answer": "no_answer", "failed": "no_answer",
                "canceled": "no_answer"}.get(r.json()["status"], "active")


def signature_ok(url: str, form: dict, signature: str) -> bool:
    """Twilio signs the full URL plus the sorted form fields with our auth token."""
    if not settings.twilio_auth_token:
        return False
    text = url + "".join(k + form[k] for k in sorted(form))
    expected = base64.b64encode(hmac.new(settings.twilio_auth_token.encode(), text.encode(), hashlib.sha1).digest()).decode()
    return hmac.compare_digest(expected, signature)


def voice_reply(job_id: int, heard: str | None, silences: int) -> str:
    """What Twilio should say next, as TwiML. After three silences the call ends."""
    if not heard and silences >= MAX_SILENCE:
        return f"<Response><Say language=\"en-IN\">{conversation.GOODBYE}</Say><Hangup/></Response>"
    say, over = conversation.advance(job_id, heard or None)
    if over:
        return f"<Response><Say language=\"en-IN\">{escape(say)}</Say><Hangup/></Response>"
    url = f"/twilio/voice/{job_id}"
    return (f'<Response><Gather input="speech" language="en-IN" speechTimeout="auto" method="POST" action="{url}">'
            f'<Say language="en-IN">{escape(say)}</Say></Gather>'
            f'<Redirect method="POST">{url}?silences={silences + 1}</Redirect></Response>')
