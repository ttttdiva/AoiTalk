"""Compile endpoint signatures once. A request never chooses a callable or its actor."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from types import UnionType
from typing import Annotated, Any, Union, get_args, get_origin, get_type_hints

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from starlette.background import BackgroundTasks
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection, Request
from starlette.responses import Response
from starlette.websockets import WebSocket

from .declarations import Body, Depends, Input, Path, Query, RequestValidationError

EMPTY = inspect.Parameter.empty
_CONSTRAINTS = {
    "gt",
    "ge",
    "lt",
    "le",
    "multiple_of",
    "min_length",
    "max_length",
    "pattern",
    "strict",
}
_COLLECTIONS = {list, tuple, set, frozenset, Sequence}


def _contains(annotation: Any, predicate: Callable[[Any], bool]) -> bool:
    origin = get_origin(annotation)
    if origin in (Union, UnionType):
        return any(_contains(item, predicate) for item in get_args(annotation))
    return predicate(origin or annotation)


def _in_body(value: Any) -> bool:
    return (
        value in _COLLECTIONS
        or value is dict
        or (inspect.isclass(value) and issubclass(value, BaseModel))
    )


def _declaration(parameter: inspect.Parameter, annotation: Any) -> tuple[Any, Any, Any]:
    """Extract only the transport marker. Retain other Pydantic metadata."""
    default = parameter.default
    marker = None
    if get_origin(annotation) is Annotated:
        annotation, *metadata = get_args(annotation)
        remaining = []
        for item in metadata:
            if isinstance(item, (Input, Depends)):
                if marker is not None:
                    raise TypeError(f"入力元が重複しています {parameter.name}")
                marker = item
            else:
                remaining.append(item)
        if remaining:
            annotation = Annotated[annotation, *remaining]
    if isinstance(default, (Input, Depends)):
        if marker is not None:
            raise TypeError(f"入力元が重複しています {parameter.name}")
        marker = default
        default = EMPTY
    if isinstance(marker, Input) and default is EMPTY:
        default = marker.default
    return annotation, marker, default


def _injected(annotation: Any, name: str) -> str | None:
    if annotation in (Request, HTTPConnection, WebSocket):
        return "request"
    if annotation is Response:
        return "response"
    if annotation is BackgroundTasks:
        return "background"
    # A guard using an untyped request must never get a client query string instead.
    if annotation in (Any, EMPTY) and name in {"request", "_request"}:
        return "request"
    return None


def _error(kind: str, location: tuple, msg: str) -> dict[str, Any]:
    return {"type": kind, "loc": location, "msg": msg}


@lru_cache(maxsize=256)
def _adapter(annotation: Any, constraints: tuple, upload: bool) -> TypeAdapter:
    # Reuse the validator for e.g. all UUID path parameters. Bind aliases,
    # defaults, callbacks and user input outside the shared type cache.
    declared = (
        Annotated[annotation, Field(**dict(constraints))] if constraints else annotation
    )
    config = ConfigDict(arbitrary_types_allowed=True) if upload else None
    return TypeAdapter(declared, config=config)


@dataclass(slots=True)
class Argument:
    name: str
    annotation: Any
    declaration: Input
    alias: str
    multiple: bool
    default: Any
    adapter: TypeAdapter

    @classmethod
    def create(
        cls,
        name: str,
        annotation: Any,
        source: Input,
        default: Any,
    ) -> Argument:
        validators = tuple(
            sorted((k, v) for k, v in source.options.items() if k in _CONSTRAINTS)
        )
        key = (annotation, validators, source.kind == "file")
        try:
            hash(key)
        except TypeError:  # User-provided Annotated metadata can be mutable.
            adapter = _adapter.__wrapped__(*key)
        else:
            adapter = _adapter(*key)
        alias = source.options.get("alias") or name
        if source.kind == "header" and not source.options.get("alias"):
            alias = name.replace("_", "-")
        return cls(
            name,
            annotation,
            source,
            alias,
            _contains(annotation, _COLLECTIONS.__contains__),
            default,
            adapter,
        )

    def read(self, exchange: Exchange) -> Any:
        request = exchange.request
        location = self.declaration.kind
        if location == "body":
            value = exchange.payload
            if exchange.embedded:
                value = value.get(self.alias) if isinstance(value, dict) else None
                loc = ("body", self.alias)
            else:
                loc = ("body",)
        elif location == "path":
            value = request.path_params.get(self.alias)
            loc = ("path", self.alias)
        else:
            if location == "header":
                items = request.headers
            elif location == "query":
                items = request.query_params
            else:
                items = exchange.payload
                location = "body"
            loc = (location, self.alias)
            value = (
                (items.getlist(self.alias) or None)
                if self.multiple
                else items.get(self.alias)
            )
            if self.declaration.kind == "form" and value == "":
                value = None
        if value is None:
            factory = self.declaration.options.get("default_factory")
            if factory is not None:
                return factory()
            if self.default is not EMPTY:
                return deepcopy(self.default)
            raise RequestValidationError([_error("missing", loc, "Field required")])
        try:
            return self.adapter.validate_python(value)
        except ValidationError as exc:
            # Custom validators may put submitted values in their messages. Preserve
            # API field names (e.g. plan.sources[0].authority), never raw input or
            # arbitrary free text masquerading as rejected JSON keys.
            errors = []
            for item in exc.errors(
                include_input=False, include_context=False, include_url=False
            ):
                kind = item["type"]
                suffix = tuple(
                    key
                    if isinstance(key, int)
                    or (isinstance(key, str) and len(key) <= 64 and key.isidentifier())
                    else "?"
                    for key in item["loc"]
                )
                msg = (
                    "Invalid input"
                    if kind in {"value_error", "assertion_error"}
                    else item["msg"]
                )
                errors.append(_error(kind, loc + suffix, msg))
            raise RequestValidationError(errors) from None


class Exchange:
    """Per-request dependency cache, form files and streaming lifetime."""

    def __init__(
        self, request: HTTPConnection, stack: AsyncExitStack, status: int = 200
    ):
        self.request = request
        self.stack = stack
        self.response = Response(status_code=status)
        self.response.raw_headers.clear()
        self.background = BackgroundTasks()
        self.cache: dict[int, Any] = {}
        self.payload: Any = None
        self.embedded = False

    async def load(self, kind: str) -> None:
        if not isinstance(self.request, Request):
            raise TypeError("WebSocket にはリクエスト本文がありません")
        if kind in ("form", "file"):
            self.payload = await self.request.form()
            self.stack.push_async_callback(self.payload.close)
            return
        raw = await self.request.body()
        if not raw:
            return
        media = (
            self.request.headers.get("content-type", "")
            .split(";", 1)[0]
            .strip()
            .lower()
        )
        if media != "application/json" and not (
            media.startswith("application/") and media.endswith("+json")
        ):
            self.payload = raw
            return
        try:
            self.payload = await self.request.json()
        except (ValueError, UnicodeError) as exc:
            raise RequestValidationError(
                [
                    _error(
                        "json_invalid", ("body", getattr(exc, "pos", 0)), "Invalid JSON"
                    )
                ]
            ) from None


@asynccontextmanager
async def _sync_resource(fn, kwargs):
    manager = contextmanager(fn)(**kwargs)
    value = await run_in_threadpool(manager.__enter__)
    try:
        yield value
    except BaseException as exc:
        if not await run_in_threadpool(
            manager.__exit__, type(exc), exc, exc.__traceback__
        ):
            raise
    else:
        await run_in_threadpool(manager.__exit__, None, None, None)


class Plan:
    """A pre-bound dependency tree and typed arguments for one operation."""

    def __init__(
        self,
        endpoint: Callable[..., Any],
        path_params: set[str],
        dependencies: Sequence[Depends] = (),
        ancestors: tuple[int, ...] = (),
    ):
        if id(endpoint) in ancestors:
            raise TypeError("循環する依存処理です")
        self.endpoint = endpoint
        self._dependencies: list[tuple[str | None, Depends, Plan]] = []
        self._injected: dict[str, str] = {}
        self.arguments: list[Argument] = []
        self.body: dict[str, Input] = {}

        def add(name: str | None, dependency: Depends) -> None:
            child = Plan(
                dependency.dependency, path_params, ancestors=(*ancestors, id(endpoint))
            )
            self._dependencies.append((name, dependency, child))
            self.body.update(child.body)

        for dependency in dependencies:
            add(None, dependency)

        fn = endpoint if inspect.isroutine(endpoint) else endpoint.__call__
        hints = get_type_hints(fn, include_extras=True)
        self.signature = inspect.signature(endpoint)
        self.return_type = hints.get("return")
        for name, parameter in self.signature.parameters.items():
            if parameter.kind in (parameter.VAR_KEYWORD, parameter.VAR_POSITIONAL):
                continue
            annotation, marker, default = _declaration(parameter, hints.get(name, Any))
            if isinstance(marker, Depends):
                add(name, marker)
                continue
            if marker is None:
                injected = _injected(annotation, name)
                if injected:
                    self._injected[name] = injected
                    continue
                if name in path_params:
                    marker = Path()
                elif _contains(annotation, _in_body):
                    marker = Body()
                else:
                    marker = Query()
            field = Argument.create(name, annotation, marker, default)
            self.arguments.append(field)
            if marker.kind in ("form", "file", "body"):
                self.body[name] = marker
        locations = {field.kind for field in self.body.values()}
        if "body" in locations and len(locations) > 1:
            raise TypeError("JSON とフォームの入力を同じ操作に混在できません")
        self._mode = (
            "async_resource"
            if inspect.isasyncgenfunction(fn)
            else "resource"
            if inspect.isgeneratorfunction(fn)
            else "async"
            if inspect.iscoroutinefunction(fn)
            else "sync"
        )

    async def invoke(self, exchange: Exchange) -> Any:
        kwargs = {
            name: getattr(exchange, field) for name, field in self._injected.items()
        }
        for name, dependency, child in self._dependencies:
            cache_key = id(dependency.dependency)
            if not dependency.use_cache or cache_key not in exchange.cache:
                value = await child.invoke(exchange)
                if dependency.use_cache:
                    exchange.cache[cache_key] = value
            else:
                value = exchange.cache[cache_key]
            if name is not None:
                kwargs[name] = value
        errors = []
        for arg in self.arguments:
            try:
                kwargs[arg.name] = arg.read(exchange)
            except RequestValidationError as exc:
                errors.extend(exc.errors())
        if errors:
            raise RequestValidationError(errors)

        if self._mode == "async":
            return await self.endpoint(**kwargs)
        if self._mode == "async_resource":
            return await exchange.stack.enter_async_context(
                asynccontextmanager(self.endpoint)(**kwargs)
            )
        if self._mode == "resource":
            return await exchange.stack.enter_async_context(
                _sync_resource(self.endpoint, kwargs)
            )
        result = await run_in_threadpool(self.endpoint, **kwargs)
        return await result if inspect.isawaitable(result) else result
