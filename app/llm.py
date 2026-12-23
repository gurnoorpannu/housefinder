"""The AI client: Groq, then a smaller Groq model, then Gemini as backup. All have an OpenAI-style API, so this is plain HTTP.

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


BUSY = (429, 500, 502, 503)


class LLMError(Exception):
    """The AI could not be reached or gave an unusable answer."""


@dataclass
class Reply:
    text: str = ""
    tool_calls: list[dict] = field(default_factory=list)     # [{"id", "name", "args"}]
    message: dict = field(default_factory=dict)              # the raw message, to send back in a loop


@dataclass(frozen=True)
class Service:
    name: str            # "main", "second" or "backup"
    base_url: str
    api_key: str = field(repr=False)
    model: str = ""


def services() -> list[Service]:
    s = settings
    out = [Service("main", s.llm_base_url, s.llm_api_key, s.llm_model)]
    if s.llm_api_key and s.llm_second_model:
        out.append(Service("second", s.llm_base_url, s.llm_api_key, s.llm_second_model))
    if s.llm_backup_api_key:
        out.append(Service("backup", s.llm_backup_base_url, s.llm_backup_api_key, s.llm_backup_model))
    return out


class LLM:
    timeout = 7.0          # seconds for one question

    def _post(self, payload: dict, service: Service) -> dict:
        r = httpx.post(service.base_url.rstrip("/") + "/chat/completions", json=payload, timeout=self.timeout,
                       headers={"Authorization": f"Bearer {service.api_key}"})
        r.raise_for_status()
        return r.json()

    def chat(self, messages: list[dict], step: Step, tools: list[dict] | None = None,
             schema: type[BaseModel] | None = None) -> Reply:
        payload: dict = {"messages": messages}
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
        # Extra keys (such as Groq's "reasoning") are dropped, because another service may refuse them.
        return Reply(message.get("content") or "", calls, {k: message[k] for k in ("role", "content", "tool_calls") if k in message})

    def _send(self, payload: dict, step: Step) -> dict:
        """Ask the main AI. If it is busy or slow, ask the next ones in order, then the first one again.

        A service that failed rests for a minute: until then it is asked last, not first.
        """
        started, order = time.monotonic(), sorted(services(), key=lambda s: _rests_until.get(s.name, 0.0) > time.monotonic())
        problem = ""
        for turn, service in enumerate([*order, order[0]]):
            if problem and time.monotonic() - started > self.timeout:
                break                                            # the buyer is waiting
            if turn == len(order):
                time.sleep(1)
            try:
                reply = self._ask(payload | {"model": service.model}, service, step)
                step.note(model=service.model, **({"backup_ai": True} if service.name == "backup" else {}))
                return reply
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                problem = f"the AI service answered with error {code}"
                if code not in BUSY and len(order) == 1:
                    break
            except httpx.HTTPError as e:
                problem = f"could not reach the AI service ({type(e).__name__})"
            step.note(**{f"{service.name}_ai_problem": problem})
            _rests_until[service.name] = time.monotonic() + 60
        raise LLMError(problem)

    def _ask(self, payload: dict, service: Service, step: Step) -> dict:
        """One question. If the server refuses the schema option, ask for the same shape in words."""
        try:
            return self._post(payload, service)
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 400 or "response_format" not in payload:
                raise
        schema = payload["response_format"]["json_schema"]["schema"]
        step.note(schema_sent_in_words=True)
        return self._post({k: v for k, v in payload.items() if k != "response_format"} | {"messages": payload["messages"] + [
            {"role": "user", "content": "Reply with JSON only, matching this schema:\n" + json.dumps(schema)}]}, service)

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
_rests_until: dict[str, float] = {}      # service name -> after a failure it is asked last until this time


def use(llm: LLM | None) -> None:
    """Tests put their scripted AI here."""
    global _fake
    _fake = llm
    _rests_until.clear()


def current() -> LLM | None:
    """The AI to use, or None when there is no key (then the simple rules in rules.py run)."""
    return _fake or (LLM() if settings.llm_api_key else None)
