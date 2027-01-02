"""TypeSafe Jev System One. Wire contract: https://docs.typesafe.ai/api"""

from __future__ import annotations

import re
from typing import Any, Mapping

from .. import http
from ..config import Settings, read_key
from ..questions import encoded, parse_answers, usage_of
from ..types import INVALID, QUOTA, UNAVAILABLE, ProviderError
from .base import Call, Provider, Result, auth_failure, http_failure, parse_json, retry_after

JEV_ENDPOINT = "https://api.typesafe.ai/v1/systemone"
_MODEL = re.compile(r"jev-[\w.\-]{1,72}\Z")


def build_payload(model: str, state: Any, questions: Mapping[str, Any]) -> bytes:
    return encoded({"model": model, "state": state, "questions": questions})


def parse_response(data: Any, questions: Mapping[str, Any]) -> Result:
    if not isinstance(data, dict):
        raise ProviderError("invalid_response", INVALID)
    model = data.get("model")
    if not isinstance(model, str) or not _MODEL.match(model):
        raise ProviderError("invalid_response", INVALID)
    try:
        answers = parse_answers(data.get("answers"), questions)
    except ValueError:
        raise ProviderError("invalid_response", INVALID) from None
    usage = usage_of(data)
    return Result(model, answers, usage["input_tokens"], usage["output_tokens"])


class JevProvider(Provider):
    name = "jev"

    def enabled(self, settings: Settings) -> bool:
        return settings.jev_enabled

    def key(self, env: Mapping[str, str]) -> str:
        return read_key(env, "JEV_API_KEY")

    def send(self, call: Call) -> Result:
        payload = build_payload(call.settings.jev_model, call.state, call.questions)
        try:
            response = http.request(
                "POST",
                JEV_ENDPOINT,
                headers={"Authorization": f"Bearer {call.key}", "Content-Type": "application/json"},
                body=payload,
                timeout=call.timeout,
                max_bytes=131_072,
            )
        except http.HttpError as exc:
            raise http_failure(exc) from None
        if response.status != 200:
            denied = auth_failure(response.status)
            if denied:
                raise denied
            if response.status == 422:
                raise ProviderError("invalid_request", INVALID, http_status=422)
            if response.status == 429:
                raise ProviderError("http_429", QUOTA, http_status=429, retry_after=retry_after(response))
            if response.status == 529:
                raise ProviderError("http_529", UNAVAILABLE, http_status=529, retry_after=retry_after(response))
            raise ProviderError("http_5xx" if response.status >= 500 else "http_failed", UNAVAILABLE, http_status=response.status)
        return parse_response(parse_json(response), call.questions)
