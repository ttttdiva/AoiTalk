"""Data attached to Python domain operations. No network server or global registry."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from inspect import Parameter
from typing import Any, ClassVar

from starlette.exceptions import HTTPException
from starlette.requests import Request


class Input:
    """Declared metadata kept intact for the schema compiler and the runtime binder."""

    kind: ClassVar[str]

    def __init__(self, default: Any = Parameter.empty, **options: Any) -> None:
        self.default = Parameter.empty if default is ... else default
        if self.default is not Parameter.empty and "default_factory" in options:
            raise ValueError("既定値と生成関数は同時に指定できません")
        self.options = options


class Query(Input):
    kind = "query"


class Header(Input):
    kind = "header"


class Path(Input):
    kind = "path"


class Body(Input):
    kind = "body"


class Form(Input):
    kind = "form"


class File(Input):
    kind = "file"


@dataclass(frozen=True, slots=True)
class Depends:
    dependency: Callable[..., Any]
    use_cache: bool = True

    def __post_init__(self) -> None:
        if not callable(self.dependency):
            raise TypeError("認可・依存処理を呼び出せません")


class Security(Depends):
    """Authentication provider, also used to identify security schemes in the contract."""


@dataclass(frozen=True, slots=True)
class HTTPAuthorizationCredentials:
    scheme: str
    credentials: str


@dataclass(frozen=True, slots=True)
class HTTPBearer:
    auto_error: bool = True
    scheme_name: str = "HTTPBearer"
    bearerFormat: str | None = None
    description: str | None = None

    async def __call__(self, request: Request) -> HTTPAuthorizationCredentials | None:
        headers = request.headers.getlist("authorization")
        if len(headers) == 1:
            scheme, _, token = headers[0].partition(" ")
            if (
                scheme.lower() == "bearer"
                and token
                and not any(c.isspace() for c in token)
            ):
                return HTTPAuthorizationCredentials(scheme, token)
        if self.auto_error:
            raise HTTPException(
                401, "Not authenticated", headers={"WWW-Authenticate": "Bearer"}
            )
        return None


class RequestValidationError(ValueError):
    """Only return field locations and bounded public messages, never input payloads."""

    def __init__(self, errors: list[dict[str, Any]]) -> None:
        super().__init__("入力値を確認してください")
        self._errors = errors

    def errors(self) -> list[dict[str, Any]]:
        return self._errors
