"""Local Torchcast Decision 4B over the shared loopback runtime. Nothing leaves the machine."""

from __future__ import annotations

from typing import Any, Mapping

from .. import http
from ..config import Settings
from ..questions import encoded, parse_answers, usage_of
from ..types import INVALID, TORCHCAST_MODEL, UNAVAILABLE, ProviderError
from .. import torchcast_runtime
from .base import Call, Provider, Result, http_failure, parse_json


def parse_response(data: Any, questions: Mapping[str, Any]) -> Result:
    if not isinstance(data, dict) or data.get("model") != TORCHCAST_MODEL:
        raise ProviderError("invalid_response", INVALID)
    try:
        answers = parse_answers(data.get("answers"), questions)
    except ValueError:
        raise ProviderError("invalid_response", INVALID) from None
    usage = usage_of(data)
    return Result(TORCHCAST_MODEL, answers, usage["input_tokens"], usage["output_tokens"])


class TorchcastProvider(Provider):
    name = "torchcast"
    external = False
    needs_key = False

    def enabled(self, settings: Settings) -> bool:
        return settings.torchcast_enabled

    def send(self, call: Call) -> Result:
        runtime = torchcast_runtime.locate(call.settings, call.env)
        if runtime is None and call.settings.torchcast_autostart:
            runtime = torchcast_runtime.ensure_running(call.settings, call.env, deadline_s=call.timeout)
        if runtime is None:
            raise ProviderError("torchcast_not_running", UNAVAILABLE)
        payload = encoded({"model": TORCHCAST_MODEL, "state": call.state, "questions": call.questions})
        try:
            response = http.request(
                "POST",
                runtime.url + "/v1/systemone",
                headers={"Authorization": "Bearer " + runtime.key, "Content-Type": "application/json"},
                body=payload,
                timeout=call.timeout,
                max_bytes=131_072,
            )
        except http.HttpError as exc:
            raise http_failure(exc) from None
        if response.status != 200:
            raise ProviderError(
                "http_5xx" if response.status >= 500 else "http_failed", UNAVAILABLE, http_status=response.status
            )
        return parse_response(parse_json(response), call.questions)
