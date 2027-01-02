"""Typed domain operation registration and ASGI dispatch for the Axum host."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from threading import Lock
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import QueryParams
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import (
    Match,
    Mount,
    Route,
    Router,
    WebSocketRoute,
    get_name,
    get_route_path,
)
from starlette.types import Receive, Scope, Send
from starlette.websockets import WebSocket

from .binding import Exchange, Plan
from .connection import ResponseCleanup
from .declarations import Depends, RequestValidationError
from .serialization import Reply

INDEX_KEY = "aoitalk.operation_index"
_STACK = "aoitalk.operation_lifetime"


class _OperationRequest(Request):
    """Bind optional private parameters without altering the URL or ASGI scope."""

    private_params: QueryParams | None = None

    @property
    def query_params(self) -> QueryParams:
        if self.private_params is not None:
            return self.private_params
        return super().query_params


class _HttpCall:
    """Own the request through streaming, before errors become HTTP responses."""

    def __init__(self, handler: Callable):
        self.handler = handler

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # The resource stack must see handler failures before ExceptionMiddleware
        # translates them. Otherwise a transaction dependency commits on HTTP 409.
        async with AsyncExitStack() as resources:
            # Share the actual scope: handlers may initialize request.state
            # before middleware or an exception handler first reads it.
            scope[_STACK] = resources
            resources.callback(scope.pop, _STACK, None)
            request = _OperationRequest(scope, receive=receive, send=send)
            resolve = getattr(scope.get("app"), "resolve_operation_params", None)
            if resolve is not None:
                request.private_params = await resolve(request)
            response = await self.handler(request)
            if request.private_params is not None:
                response.headers["Cache-Control"] = "private, no-store"
                response.headers.add_vary_header("X-AoiTalk-Files")
            # Starlette runs ordinary background work only after the last
            # frame. Resource owners must also close on a partial transfer.
            if isinstance(getattr(response, "background", None), ResponseCleanup):
                resources.push_async_callback(response.background)
                response.background = None
            await response(scope, receive, send)


class Operation(Route):
    """The endpoint is a service function, never a free-form callable name from a request."""

    def __init__(
        self, path: str, endpoint: Callable, *, methods: Sequence[str], **options
    ):
        self.options = options
        self.dependencies = options.get("dependencies", [])
        self.tags = options.get("tags", [])
        self.operation_id = options.get("operation_id")
        self.responses = options.get("responses", {})
        self.status_code = options.get("status_code")
        super().__init__(
            path,
            _HttpCall(self.get_route_handler()),
            methods=methods,
            name=options.get("name") or get_name(endpoint),
            include_in_schema=options.get("include_in_schema", True),
        )
        # Starlette infers HEAD for GET, but a number of AoiTalk routes have
        # distinct HEAD handlers. Only publish the explicitly declared verbs.
        self.methods = {method.upper() for method in methods}
        self.endpoint = endpoint
        self.plan = Plan(endpoint, set(self.param_convertors), self.dependencies)
        result_type = self.plan.return_type
        if inspect.isclass(result_type) and issubclass(result_type, Response):
            result_type = None
        self.response_model = options.get("response_model", result_type)
        self.reply = Reply(self.response_model, options)

    def get_route_handler(self):
        async def handle(request: Request) -> Response:
            exchange = Exchange(request, request.scope[_STACK], self.reply.status)
            fields = self.plan.body.values()
            exchange.embedded = len(fields) > 1 or any(
                f.options.get("embed") for f in fields
            )
            # Preserve multipart spool limits before authentication. Validation of
            # individual fields runs after the dependencies, including actor resolution.
            if fields:
                await exchange.load(next(iter(fields)).kind)
            result = await self.plan.invoke(exchange)
            return self.reply.render(result, exchange.response, exchange.background)

        return handle


class SocketOperation(WebSocketRoute):
    def __init__(self, path: str, endpoint: Callable, **options):
        self.options = options
        self.dependencies = options.get("dependencies", [])
        super().__init__(
            path, self._handle, name=options.get("name") or get_name(endpoint)
        )
        self.endpoint = endpoint
        self.plan = Plan(endpoint, set(self.param_convertors), self.dependencies)

    async def _handle(self, socket: WebSocket) -> None:
        try:
            async with AsyncExitStack() as stack:
                await self.plan.invoke(Exchange(socket, stack))
        except RequestValidationError:
            await socket.close(code=1008)


def _combine(options: dict, dependencies, tags) -> dict:
    combined = dict(options)
    if dependencies:
        combined["dependencies"] = [*dependencies, *options.get("dependencies", ())]
    if tags:
        combined["tags"] = [*tags, *options.get("tags", ())]
    return combined


class _Register:
    @property
    def _group(self) -> Operations:
        raise NotImplementedError

    def add_api_route(
        self, path: str, endpoint: Callable, *, methods=("GET",), **options
    ):
        group = self._group
        group.routes.append(
            group.route_class(
                group.prefix + path,
                endpoint,
                methods=methods,
                **_combine(options, group.dependencies, group.tags),
            )
        )

    def api_route(self, path: str, *, methods=("GET",), **options):
        def register(endpoint):
            self.add_api_route(path, endpoint, methods=methods, **options)
            return endpoint

        return register

    def get(self, path: str, **options):
        return self.api_route(path, methods=("GET",), **options)

    def post(self, path: str, **options):
        return self.api_route(path, methods=("POST",), **options)

    def put(self, path: str, **options):
        return self.api_route(path, methods=("PUT",), **options)

    def patch(self, path: str, **options):
        return self.api_route(path, methods=("PATCH",), **options)

    def delete(self, path: str, **options):
        return self.api_route(path, methods=("DELETE",), **options)

    def head(self, path: str, **options):
        return self.api_route(path, methods=("HEAD",), **options)

    def add_api_websocket_route(self, path: str, endpoint: Callable, **options):
        group = self._group
        group.routes.append(
            SocketOperation(
                group.prefix + path,
                endpoint,
                **_combine(options, group.dependencies, group.tags),
            )
        )

    def websocket(self, path: str, **options):
        def register(endpoint):
            self.add_api_websocket_route(path, endpoint, **options)
            return endpoint

        return register

    def include_router(
        self,
        router: Operations,
        *,
        prefix: str = "",
        dependencies=(),
        tags=(),
    ) -> None:
        group = self._group
        if router is group:
            raise ValueError("操作グループを自分自身に追加できません")
        prefix = group.prefix + prefix
        outer_deps = [*group.dependencies, *dependencies]
        outer_tags = [*group.tags, *tags]
        for route in router.routes:
            if not (prefix or outer_deps or outer_tags):
                group.routes.append(route)
                continue
            if not isinstance(route, (Operation, SocketOperation)):
                raise TypeError("追加認可には型付き操作の宣言が必要です")
            options = _combine(route.options, outer_deps, outer_tags)
            if isinstance(route, Operation):
                options["methods"] = sorted(route.methods)
            group.routes.append(
                type(route)(prefix + route.path, route.endpoint, **options)
            )
        if router.requires_lifespan:
            group.children.append(router)

    def on_event(self, event: str):
        callbacks = {"startup": self._group.startup, "shutdown": self._group.shutdown}

        def register(fn):
            callbacks[event].append(fn)
            return fn

        return register


async def _run_callback(callback: Callable) -> None:
    result = callback()
    if inspect.isawaitable(result):
        await result


def _segment_priority(route: Route | Mount | WebSocketRoute) -> tuple[int, ...]:
    """Axum prefers a literal, then a single parameter, then a catch-all."""
    segments = route.path.split("/")[1:]
    if isinstance(route, Mount):
        segments.append("{path:path}")
    return tuple(
        2 if part.endswith(":path}") else 1 if "{" in part else 0 for part in segments
    )


class Operations(_Register, Router):
    """Ordered per-application operations with optional group guards and lifetime."""

    def __init__(
        self,
        *,
        prefix: str = "",
        tags=(),
        dependencies=(),
        route_class=Operation,
        lifespan=None,
        routes=None,
        redirect_slashes: bool = True,
    ):
        self.prefix = prefix
        self.tags = list(tags)
        self.dependencies = list(dependencies)
        self.route_class = route_class
        self.startup: list[Callable] = []
        self.shutdown: list[Callable] = []
        self.children: list[Operations] = []
        self._static: dict[tuple[str, str], int] = {}
        self._indexed = -1
        self._unindexed: Router | None = None
        self._lifespan = lifespan
        # Prebuilt operations must pass through the same guard expansion as
        # decorator registrations. A plain Starlette route cannot carry them.
        apply_group = bool(routes and (self.prefix or self.tags or self.dependencies))
        super().__init__(
            routes=None if apply_group else routes,
            lifespan=self._run_lifespan,
            redirect_slashes=redirect_slashes,
        )
        if apply_group:
            self.include_router(Operations(routes=routes))

    @property
    def _group(self) -> Operations:
        return self

    @property
    def requires_lifespan(self) -> bool:
        return bool(self._lifespan or self.startup or self.shutdown or self.children)

    @asynccontextmanager
    async def _run_lifespan(self, app):
        async with AsyncExitStack() as stack:
            state = {}
            if self._lifespan is not None:
                state.update(await stack.enter_async_context(self._lifespan(app)) or {})
            for stop in reversed(self.shutdown):
                stack.push_async_callback(_run_callback, stop)
            for start in self.startup:
                await _run_callback(start)
            for child in self.children:
                state.update(
                    await stack.enter_async_context(child.lifespan_context(app)) or {}
                )
            yield state or None

    def _exact(self, scope: Scope) -> int | None:
        # Static names can come from a separate group registered after a
        # parameter route such as /api/skills/{name}. Match Axum's priority,
        # including for direct ASGI calls outside the native listener.
        if self._indexed != len(self.routes):
            self._unindexed = None
            self._static.clear()
            for i, route in enumerate(self.routes):
                if isinstance(route, Route) and not route.param_convertors:
                    for method in route.methods or ():
                        self._static.setdefault((method, route.path), i)
                elif isinstance(route, WebSocketRoute) and not route.param_convertors:
                    self._static.setdefault(("WEBSOCKET", route.path), i)
            self._indexed = len(self.routes)
        method = "WEBSOCKET" if scope["type"] == "websocket" else scope["method"]
        return self._static.get((method, get_route_path(scope)))

    async def app(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await super().app(scope, receive, send)
            return
        extensions = scope.get("extensions", {})
        exact = self._exact(scope)
        if INDEX_KEY not in extensions and exact is None:
            # ASGI tests, mounts and unsupported native converters still use
            # Starlette matching. Sort only that view, keeping native slots stable.
            if self._unindexed is None:
                self._unindexed = Router(
                    routes=sorted(self.routes, key=_segment_priority),
                    redirect_slashes=self.redirect_slashes,
                    default=self.default,
                )
            scope.setdefault("router", self)
            await self._unindexed.app(scope, receive, send)
            return
        index = extensions.get(INDEX_KEY, exact)
        if (
            type(index) is not int
            or not 0 <= index < len(self.routes)
            or (exact is not None and index != exact)
        ):
            await self.not_found(scope, receive, send)
            return
        route = self.routes[index]
        match, child_scope = route.matches(scope)
        if match != Match.FULL:
            await self.not_found(scope, receive, send)
            return
        # Index is private to this app's table; a mounted application owns its own.
        scope["extensions"] = {k: v for k, v in extensions.items() if k != INDEX_KEY}
        scope.setdefault("router", self)
        scope["route"] = route
        scope.update(child_scope)
        await route.handle(scope, receive, send)


async def _invalid(_request, exc: RequestValidationError):
    return JSONResponse({"detail": exc.errors()}, status_code=422)


async def _http_error(_request, exc: HTTPException):
    if exc.status_code < 200 or exc.status_code in (204, 205, 304):
        return Response(status_code=exc.status_code, headers=exc.headers)
    return JSONResponse(
        {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
    )


class Application(_Register, Starlette):
    """ASGI callable executed in-process. The Axum listener owns network I/O."""

    def __init__(
        self,
        *,
        title: str = "AoiTalk",
        openapi_url: str | None = "/openapi.json",
        dependencies: Sequence[Depends] = (),
        lifespan=None,
        routes=None,
        redirect_slashes=True,
        debug=False,
        middleware=None,
        exception_handlers=None,
        **metadata,
    ):
        super().__init__(
            debug=debug,
            middleware=middleware,
            exception_handlers={
                HTTPException: _http_error,
                RequestValidationError: _invalid,
                **(exception_handlers or {}),
            },
        )
        self.title = title
        self.metadata = metadata
        self.router = Operations(
            routes=routes,
            dependencies=dependencies,
            lifespan=lifespan,
            redirect_slashes=redirect_slashes,
        )
        self._schema_lock = Lock()
        self._schema: tuple[int, dict] | None = None
        if openapi_url:
            self.routes.append(
                Route(
                    openapi_url,
                    self._schema_response,
                    methods=["GET"],
                    include_in_schema=False,
                )
            )

    async def _schema_response(self, _request: Request) -> JSONResponse:
        # Compile on demand off the ASGI event loop.
        return await run_in_threadpool(lambda: JSONResponse(self.openapi()))

    @property
    def _group(self) -> Operations:
        return self.router

    def operation_table(self) -> list[tuple[int, str, str]]:
        """Transport descriptor. The zero-based index is scoped to this application."""
        entries = []
        for index, route in enumerate(self.routes):
            if isinstance(route, WebSocketRoute):
                entries.append((index, "WEBSOCKET", route.path))
            elif isinstance(route, Mount):
                entries.append((index, "MOUNT", route.path + "/{path:path}"))
            elif isinstance(route, Route):
                for method in sorted(route.methods or ()):
                    entries.append((index, method, route.path))
            else:
                raise TypeError("未対応の操作登録です")
        return entries

    def openapi(self) -> dict[str, Any]:
        from ..operation_schema import schema_for

        with self._schema_lock:
            if self._schema is None or self._schema[0] != len(self.routes):
                self._schema = len(self.routes), schema_for(self)
            return self._schema[1]

    def exception_handler(self, error):
        def register(fn):
            self.add_exception_handler(error, fn)
            return fn

        return register

    def middleware(self, protocol: str):
        if protocol != "http":
            raise ValueError("HTTP以外はASGIミドルウェアを明示してください")

        def register(fn):
            self.add_middleware(BaseHTTPMiddleware, dispatch=fn)
            return fn

        return register
