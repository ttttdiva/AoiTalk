"""One wire representation for JSON replies and sync digests."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from typing import Any
from uuid import UUID

from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic_core import PydanticSerializationError, to_jsonable_python
from starlette.background import BackgroundTasks
from starlette.responses import JSONResponse, Response


def jsonable_encoder(value: Any, *, exclude_none: bool = False) -> Any:
    """Preserve AoiTalk's pre-existing untyped JSON and sync-hash wire format."""
    if value is None or type(value) in (bool, int, str, float):
        return value
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", by_alias=True, exclude_none=exclude_none)
    if isinstance(value, Enum):
        return jsonable_encoder(value.value, exclude_none=exclude_none)
    if isinstance(value, Decimal):
        # Decimal('42') is an integer on the wire, but Decimal('42.00') is 42.0.
        return int(value) if value.as_tuple().exponent >= 0 else float(value)
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, (UUID, PurePath)):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        value = asdict(value)
    if isinstance(value, Mapping):
        return {
            jsonable_encoder(key): jsonable_encoder(item, exclude_none=exclude_none)
            for key, item in value.items()
            if (item is not None or not exclude_none)
            and not (isinstance(key, str) and key.startswith("_sa"))
        }
    if isinstance(value, (tuple, list, set, frozenset)):
        return [jsonable_encoder(item, exclude_none=exclude_none) for item in value]
    # Never dump arbitrary ORM object internals as a fallback.
    return to_jsonable_python(value, by_alias=True, exclude_none=exclude_none)


class InvalidResult(RuntimeError):
    """A service failed its reply contract. Do not leak invalid fields or values."""


class Reply:
    def __init__(self, model: Any, options: dict[str, Any]) -> None:
        self.response_class = options.get("response_class", JSONResponse)
        self.status = options.get("status_code") or 200
        self.adapter = None if model in (None, Any) else TypeAdapter(model)
        self.serialization = {
            "by_alias": options.get("response_model_by_alias", True),
            "exclude_none": options.get("response_model_exclude_none", False),
            "exclude_unset": options.get("response_model_exclude_unset", False),
            "exclude_defaults": options.get("response_model_exclude_defaults", False),
            "include": options.get("response_model_include"),
            "exclude": options.get("response_model_exclude"),
        }

    def _render_content(self, result: Any, status: int) -> Response:
        if self.adapter is not None:
            valid = self.adapter.validate_python(result, from_attributes=True)
            if self.response_class is JSONResponse:
                # Apply the response filter directly to UTF-8 without a second
                # in-memory copy of large page and sync DTOs.
                body = self.adapter.dump_json(valid, **self.serialization)
                return Response(
                    body, status_code=status, media_type=JSONResponse.media_type
                )
            result = self.adapter.dump_python(valid, mode="json", **self.serialization)
        elif issubclass(self.response_class, JSONResponse):
            result = jsonable_encoder(result)
        return self.response_class(result, status_code=status)

    def render(
        self, result: Any, headers: Response, tasks: BackgroundTasks
    ) -> Response:
        if isinstance(result, Response):
            # Downloads, streams and explicit error replies own their headers and bytes.
            if tasks.tasks and result.background is None:
                result.background = tasks
            return result
        status = headers.status_code or self.status
        if status < 200 or status in (204, 205, 304):
            response = Response(status_code=status)
        else:
            try:
                response = self._render_content(result, status)
            except (ValidationError, PydanticSerializationError):
                raise InvalidResult("応答を契約に合わせて変換できません") from None
        response.raw_headers.extend(headers.raw_headers)
        if tasks.tasks:
            response.background = tasks
        return response
