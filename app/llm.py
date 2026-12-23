"""The AI client: Gemini through its OpenAI-compatible API, using plain HTTP.

Only this file talks to the AI. Tests replace `_post` with scripted replies.
"""
import json
import re
import time
from dataclasses import dataclass, field

import httpx
from pydantic import BaseModel, ValidationError

from app.config import settings
from app.trace import Step


class LLMError(Exception):
    """The AI could not be reached or gave an unusable answer."""


@dataclass
class Reply:
    text: str = ""
    tool_calls: list[dict] = field(default_factory=list)     # [{"id", "name", "args"}]
    message: dict = field(default_factory=dict)              # the raw message, to send back in a loop


class LLM:
    timeout = 12.0

    def _post(self, payload: dict) -> dict:
        r = httpx.post(settings.llm_base_url.rstrip("/") + "/chat/completions", json=payload, timeout=self.timeout,
                       headers={"Authorization": f"Bearer {settings.llm_api_key}"})
        r.raise_for_status()
        return r.json()

    def chat(self, messages: list[dict], step: Step, tools: list[dict] | None = None,
             schema: type[BaseModel] | None = None) -> Reply:
        payload: dict = {"model": settings.llm_model, "messages": messages}
        if settings.llm_reasoning_effort:
            payload["reasoning_effort"] = settings.llm_reasoning_effort
        if tools:
            payload |= {"tools": tools, "tool_choice": "auto"}
        if schema:
            payload["response_format"] = {"type": "json_schema", "json_schema": {
                "name": schema.__name__, "schema": schema.model_json_schema()}}
        data = self._send(payload, step)
        try:
            message = data["choices"][0]["message"]
            usage = data.get("usage") or {}
            step.tokens_in += usage.get("prompt_tokens") or 0
            step.tokens_out += usage.get("completion_tokens") or 0
            calls = [{"id": c.get("id", ""), "name": c["function"]["name"],
                      "args": json.loads(c["function"].get("arguments") or "{}")}
                     for c in message.get("tool_calls") or []]
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise LLMError(f"unexpected reply shape: {type(e).__name__}") from e
        return Reply(message.get("content") or "", calls, message)

    def _send(self, payload: dict, step: Step) -> dict:
        """One retry for a busy server. If the server refuses the schema option, ask in words instead."""
        for attempt in (1, 2):
            try:
                return self._post(payload)
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                if code == 400 and "response_format" in payload and attempt == 1:
                    schema = payload.pop("response_format")["json_schema"]["schema"]
                    payload["messages"] = payload["messages"] + [
                        {"role": "user", "content": "Reply with JSON only, matching this schema:\n" + json.dumps(schema)}]
                    step.note(schema_sent_in_words=True)
                elif code in (429, 500, 502, 503) and attempt == 1:
                    time.sleep(1)
                else:
                    raise LLMError(f"the AI service answered with error {code}") from e
            except httpx.HTTPError as e:
                raise LLMError(f"could not reach the AI service ({type(e).__name__})") from e
        raise LLMError("the AI service is busy")

    def structured(self, system: str, user: str, shape: type[BaseModel], step: Step):
        """Ask for JSON in a fixed shape. If the shape is wrong, show the AI the error once."""
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        for _ in range(2):
            reply = self.chat(messages, step, schema=shape)
            raw = re.sub(r"^```(?:json)?|```$", "", reply.text.strip()).strip()
            try:
                return shape.model_validate_json(raw)
            except ValidationError as e:
                problem = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:5])
                step.note(wrong_shape=problem)
                messages += [{"role": "assistant", "content": reply.text},
                             {"role": "user", "content": f"That did not match the schema: {problem}. Send corrected JSON only."}]
        raise LLMError("the AI did not return the right shape twice")


_fake: LLM | None = None


def use(llm: LLM | None) -> None:
    """Tests put their scripted AI here."""
    global _fake
    _fake = llm


def current() -> LLM | None:
    """The AI to use, or None when there is no key (then the simple rules in rules.py run)."""
    return _fake or (LLM() if settings.llm_api_key else None)
