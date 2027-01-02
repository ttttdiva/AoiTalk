#!/usr/bin/env python3
"""
Axum WebSocket interface wrapper
Provides compatibility layer for existing VoiceChatMode
"""

import asyncio
import errno
import logging
import math
import os
import socket
import threading
import time
from .axum_host import AxumHost, HostConfig
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from .server import create_web_interface as create_application
from src.utils.startup_timing import get_startup_timer
from src.utils.startup_console import safe_startup_reason, startup_console
from src.utils.logging_config import FILE_ONLY_LOG_EXTRA


_startup_timer = get_startup_timer()
logger = logging.getLogger(__name__)

# Database-backed lifespan reconciliation can legitimately exceed one minute
# on the Windows personal installation, and a saturated disk (2026-11-14 18:47)
# stretches every start phase to minutes.  Axum exposes no progress of its
# lifespan, so this wait is the one start wait that stays a fixed bound: keep it
# long enough to avoid declaring a healthy backend dead at the readiness
# boundary (a dead server thread still fails at once) while retaining the
# bounded environment override below.
_DEFAULT_FASTAPI_STARTUP_TIMEOUT_SECONDS = 300.0
_MAX_FASTAPI_STARTUP_TIMEOUT_SECONDS = 900.0
_STARTUP_CANCEL_JOIN_SECONDS = 2.0
_WEB_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS = 5.0


async def _cancel_remaining_server_tasks() -> None:
    """Report and reap tasks still owned by the server's private loop."""
    current = asyncio.current_task()
    tasks = {task for task in asyncio.all_tasks() if task is not current and not task.done()}
    for task in tasks:
        frames = task.get_stack(limit=1)
        origin = (f"{frames[0].f_code.co_filename}:{frames[0].f_lineno}"
                  if frames else repr(task.get_coro()))
        code = getattr(task.get_coro(), "cr_code", None)
        created_from = getattr(task, "_source_traceback", None)
        logger.warning(
            "Cancelling remaining server task name=%s origin=%s coroutine=%s:%s creation=%s",
            task.get_name(), origin, getattr(code, "co_filename", "unknown"),
            getattr(code, "co_firstlineno", "unknown"), created_from or "unavailable",
        )
        if not task.cancelling():
            task.cancel()
    if tasks:
        done, pending = await asyncio.wait(tasks, timeout=5.0)
        for task in done:
            if not task.cancelled():
                try:
                    task.result()
                except BaseException:
                    logger.exception("Remaining server task failed during cleanup: %s", task.get_name())
        for task in pending:
            logger.error("Server task did not finish cancellation: %s", task.get_name())


# Keep readiness-clock calls behind tiny helpers so regression tests can model
# a lifespan that is logically longer than ten seconds without sleeping for
# ten wall-clock seconds. Production uses the normal monotonic clock/sleep.
def _startup_monotonic() -> float:
    return time.monotonic()


def _startup_sleep(seconds: float) -> None:
    time.sleep(seconds)


class WebStartupFailureKind(str, Enum):
    """Classification for an Axum listener that did not become ready."""

    BIND_UNAVAILABLE = "bind_unavailable"
    THREAD_START_FAILED = "thread_start_failed"
    THREAD_EXITED = "thread_exited"
    SERVER_ERROR = "server_error"
    TIMEOUT = "timeout"


@dataclass(frozen=True)
class WebStartupFailure:
    """Bounded, observable startup failure state."""

    kind: WebStartupFailureKind
    message: str


def _web_startup_timeout_seconds() -> float:
    """Return the bounded wait for Axum's ASGI lifespan startup.

    Startup performs database-backed reconciliation before Axum marks the
    server as started.  Ten seconds is too short when that work encounters
    normal database contention, so keep a production-safe default while
    retaining an escape hatch for slower installations.
    """
    raw = os.getenv("AOITALK_FASTAPI_STARTUP_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return _DEFAULT_FASTAPI_STARTUP_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_FASTAPI_STARTUP_TIMEOUT_SECONDS
    if not math.isfinite(value) or value <= 0:
        return _DEFAULT_FASTAPI_STARTUP_TIMEOUT_SECONDS
    return min(value, _MAX_FASTAPI_STARTUP_TIMEOUT_SECONDS)

class WebChatInterface:
    """Wrapper class for Axum WebSocket server"""
    
    def __init__(self, config, character_name):
        """Initialize Axum wrapper"""
        from ..service_manager._native_runtime import listener_options

        self.web_client = listener_options()
        self.config = config
        self.character_name = character_name
        with _startup_timer.phase("startup.web.axum.app_factory"):
            self.server = create_application(config, character_name)
            self.app = self.server.get_app()
        
        # Server state
        self.is_running = False
        self._start_lock = threading.RLock()
        self.server_thread = None
        self.native_server = None
        self._server_host: str | None = None
        self._server_port: int | None = None
        self._server_protocol: str | None = None
        self.video_http_server = None
        self.video_http_thread = None
        self._server_loop = None  # axumスレッドのイベントループ
        self._startup_cancel_event: threading.Event | None = None
        # Keep a structured readiness result alongside the original
        # exception, which remains useful as a RuntimeError chaining cause.
        self.startup_failure: WebStartupFailure | None = None
        self._startup_error: BaseException | None = None

        # Expose server methods
        self.add_assistant_message = self._async_wrapper(self.server.add_assistant_message)
        self.add_system_message = self._async_wrapper(self.server.add_system_message)
        self.add_user_message = self._async_wrapper(self.server.add_user_message)
        self.broadcast_stream_event = self._async_wrapper(self.server.broadcast_stream_event)
        self.dispatch_voice_message = self._dispatch_voice_message
        self.set_voice_recognition_ready = self.server.set_voice_recognition_ready
        self.update_rms = self.server.update_rms
        self.set_recording_state = self.server.set_recording_state
        
    def _async_wrapper(self, async_func):
        """Wrap async function for sync/cross-thread calls.

        WebSocket broadcast must run on axum's event loop (the thread that
        owns the ASGI connections).  When called from the main event loop
        (e.g. via run_coroutine_threadsafe), we forward the coroutine to
        _server_loop instead of creating a task on the caller's loop.
        """
        def wrapper(*args, **kwargs):
            # axumのイベントループが保存されていれば、そこにスケジュール
            if self._server_loop and self._server_loop.is_running():
                asyncio.run_coroutine_threadsafe(async_func(*args, **kwargs), self._server_loop)
                return
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    asyncio.create_task(async_func(*args, **kwargs))
                else:
                    asyncio.run(async_func(*args, **kwargs))
            except RuntimeError:
                asyncio.run(async_func(*args, **kwargs))
        return wrapper

    def _dispatch_voice_message(self, message: str) -> bool:
        """Queue local voice input into the latest active chat session."""
        if not self.server.get_voice_input_session_id():
            return False
        self._async_wrapper(self.server.dispatch_voice_message)(message)
        return True
        
    def set_user_input_callback(self, callback, event_loop=None):
        """Set user input callback"""
        self.server.set_user_input_callback(callback, event_loop)
    
    def set_clear_chat_callback(self, callback):
        """Set clear chat callback (called when user starts a new conversation)"""
        self.server.set_clear_chat_callback(callback)

    def set_llm_client_change_callback(self, callback):
        """Set callback invoked when the server switches LLM clients."""
        self.server.set_llm_client_change_callback(callback)

    def set_session_llm_route_change_callback(self, callback):
        """Set callback for session route cache retirement."""
        self.server.set_session_llm_route_change_callback(callback)

    def set_llm_client(self, llm_client):
        """Set the active LLM client on the server."""
        self.server.set_llm_client(llm_client)
    
    def _get_video_http_port(self, main_port: int) -> int:
        """Get video HTTP port from config or default to main_port + 1"""
        try:
            web_config = self.config.config.get('web_interface', {})
            video_config = web_config.get('video_http_server', {})
            # 新形式: video_http_server.port、旧形式: video_http_port をフォールバック
            return video_config.get('port', web_config.get('video_http_port', main_port + 1))
        except Exception:
            return main_port + 1
    
    def _is_video_http_enabled(self) -> bool:
        """Check if HTTP video server is enabled in config"""
        try:
            web_config = self.config.config.get('web_interface', {})
            video_config = web_config.get('video_http_server', {})
            return video_config.get('enabled', False) is True
        except Exception:
            return False

    def _get_video_http_host(self) -> str:
        """Resolve the dedicated helper bind without inheriting a public UI bind."""
        try:
            web_config = self.config.config.get('web_interface', {})
            video_config = web_config.get('video_http_server', {})
            return str(video_config.get('host', '127.0.0.1')).strip()
        except Exception:
            return '127.0.0.1'

    def _get_video_http_allowed_origins(self, main_port: int) -> list[str]:
        """Return explicit local UI origins for the credential-free helper."""
        try:
            web_config = self.config.config.get('web_interface', {})
            video_config = web_config.get('video_http_server', {})
            configured = video_config.get('allowed_origins')
            if configured is not None:
                if isinstance(configured, str):
                    return [configured]
                if isinstance(configured, (list, tuple)):
                    return [str(origin) for origin in configured]
                return []
        except Exception:
            return []
        return [
            f"https://127.0.0.1:{main_port}",
            f"https://localhost:{main_port}",
            f"https://[::1]:{main_port}",
        ]

    def _can_bind(self, host: str, port: int) -> bool:
        """Return whether axum can bind the requested host/port."""
        bind_host = "::" if host == "[::]" else host
        family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.bind((bind_host, port))
            return True
        except OSError:
            return False
    
    def _start_video_http_server(
        self,
        host: str,
        video_port: int,
        *,
        allowed_origins: list[str] | None = None,
    ):
        """Start HTTP video server in a separate thread"""
        # edition:personal begin media
        try:
            from .video_http_server import create_video_http_app, is_loopback_host
        except ImportError:
            startup_console.warning("Video HTTP server module is unavailable; skipping")
            return
        if not is_loopback_host(host):
            raise ValueError("Video HTTP server must bind to a loopback host")

        startup_cancel_event = getattr(self, "_startup_cancel_event", None)

        def run_video_server():
            loop = None
            try:
                if startup_cancel_event is not None and startup_cancel_event.is_set():
                    return
                logger.info(
                    "Starting HTTP video server on http://%s:%s",
                    host,
                    video_port,
                    extra=FILE_ONLY_LOG_EXTRA,
                )
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                
                video_app = create_video_http_app(allowed_origins=allowed_origins)
                config = HostConfig(
                    app=video_app,
                    workspace=False,
                    prefix="",
                    host=host,
                    port=video_port,
                )
                self.video_http_server = AxumHost(config)
                if startup_cancel_event is not None and startup_cancel_event.is_set():
                    self.video_http_server.should_exit = True
                    return

                async def serve_video():
                    """Capture BaseException inside the task before re-raising."""
                    try:
                        await self.video_http_server.serve()
                    except BaseException as error:
                        return error

                serve_error = loop.run_until_complete(serve_video())
                if serve_error is not None:
                    raise serve_error
            except BaseException as error:
                if isinstance(error, (KeyboardInterrupt, GeneratorExit)):
                    raise
                reason = safe_startup_reason(error, limit=240)
                logger.error(
                    "Video HTTP server failed: %s",
                    reason,
                    exc_info=True,
                    extra=FILE_ONLY_LOG_EXTRA,
                )
                startup_console.warning(
                    f"Video HTTP server failed on {host}:{video_port}: {reason}; "
                    "see detailed log"
                )
            finally:
                if loop is not None:
                    try:
                        loop.close()
                    except Exception:
                        pass
        
        self.video_http_thread = threading.Thread(target=run_video_server, daemon=True)
        self.video_http_thread.start()
        # edition:personal end media

    def _stop_video_http_server(self) -> None:
        """Cancel and join the optional SSL video helper for this generation."""

        startup_cancel_event = getattr(self, "_startup_cancel_event", None)
        if startup_cancel_event is not None:
            startup_cancel_event.set()
        video_server = getattr(self, "video_http_server", None)
        if video_server is not None:
            try:
                video_server.should_exit = True
            except Exception:
                pass
        video_thread = getattr(self, "video_http_thread", None)
        if video_thread is not None and video_thread is not threading.current_thread():
            try:
                video_thread.join(timeout=5)
            except Exception:
                pass
            try:
                if not video_thread.is_alive():
                    self.video_http_thread = None
            except Exception:
                self.video_http_thread = None

    @staticmethod
    def _safe_startup_exception_message(
        error: BaseException,
        *,
        limit: int = 500,
    ) -> str:
        """Return concise exception text for a startup failure."""
        if isinstance(error, SystemExit):
            code = error.code
            if code in (None, 0):
                return "Axum exited during startup"
            return f"Axum exited during startup (code {code})"

        # Dependency exception text can be unexpectedly large and may include
        # connection URLs or key/value secrets. Keep the readiness result
        # bounded and credential-redacted before it reaches the operator
        # console (the complete traceback remains in the app log).
        return safe_startup_reason(error, limit=limit)

    @staticmethod
    def _is_bind_failure(error: BaseException) -> bool:
        """Best-effort detection of a socket bind failure."""
        if isinstance(error, OSError):
            if getattr(error, "errno", None) in {
                errno.EADDRINUSE,
                errno.EADDRNOTAVAIL,
                errno.EACCES,
            }:
                return True

        text = str(error).lower()
        return any(
            marker in text
            for marker in (
                "address already in use",
                "only one usage of each socket address",
                "cannot assign requested address",
                "winerror 10048",
                "[errno 98]",
                "[errno 99]",
            )
        )

    def _classify_server_failure(
        self,
        error: BaseException,
        *,
        host: str,
        port: int,
    ) -> WebStartupFailure:
        """Classify an exception raised by the Axum worker thread."""
        # A racing listener may bind after the initial port probe.
        bind_failure = self._is_bind_failure(error)
        if isinstance(error, SystemExit) and not bind_failure:
            try:
                bind_failure = not self._can_bind(host, port)
            except Exception:
                bind_failure = False

        if bind_failure:
            prefix = f"Axum could not bind {host}:{port}: "
            reason = self._safe_startup_exception_message(
                error,
                limit=max(1, 500 - len(prefix)),
            )
            return WebStartupFailure(
                WebStartupFailureKind.BIND_UNAVAILABLE,
                f"{prefix}{reason}",
            )
        prefix = f"Axum startup failed on {host}:{port}: "
        reason = self._safe_startup_exception_message(
            error,
            limit=max(1, 500 - len(prefix)),
        )
        return WebStartupFailure(
            WebStartupFailureKind.SERVER_ERROR,
            f"{prefix}{reason}",
        )

    def _raise_startup_failure(
        self,
        failure: WebStartupFailure,
        *,
        error: BaseException | None = None,
    ) -> None:
        """Raise genuine failures while retaining historical ``None`` paths."""
        if failure.kind not in {
            WebStartupFailureKind.THREAD_START_FAILED,
            WebStartupFailureKind.SERVER_ERROR,
        }:
            return

        wrapped = RuntimeError(failure.message)
        if error is not None:
            raise wrapped from error
        raise wrapped

    def start_server(self, host='127.0.0.1', port=3000, debug=False,
                     ssl_keyfile=None, ssl_certfile=None):
        """Serialize startup generations and start the Axum server."""
        start_lock = getattr(self, "_start_lock", None)
        if start_lock is None:
            # Some focused tests construct the wrapper with ``object.__new__``
            # to avoid the application factory. ``setdefault`` keeps that
            # compatibility path atomic if two callers race on first use.
            start_lock = self.__dict__.setdefault("_start_lock", threading.RLock())
        with start_lock:
            return self._start_server_impl(
                host=host,
                port=port,
                debug=debug,
                ssl_keyfile=ssl_keyfile,
                ssl_certfile=ssl_certfile,
            )

    def _start_server_impl(self, host='127.0.0.1', port=3000, debug=False,
                      ssl_keyfile=None, ssl_certfile=None):
        """Start Axum server
        
        Args:
            host: Host address to bind
            port: Port number
            debug: Enable debug logging
            ssl_keyfile: Path to SSL private key file (for HTTPS)
            ssl_certfile: Path to SSL certificate file (for HTTPS)
        """
        use_ssl = ssl_keyfile and ssl_certfile
        protocol = "https" if use_ssl else "http"

        # Do not discard the live generation before checking whether another
        # caller already owns it.  A concurrent/duplicate start must be
        # idempotent once ready and must leave the existing server reference
        # intact so stop_server() can still signal it.
        existing_thread = getattr(self, "server_thread", None)
        if existing_thread is not None and existing_thread.is_alive():
            existing_server = getattr(self, "native_server", None)
            existing_should_exit = bool(
                existing_server is not None
                and getattr(existing_server, "should_exit", False)
            )
            existing_host = getattr(self, "_server_host", None)
            existing_port = getattr(self, "_server_port", None)
            existing_protocol = getattr(self, "_server_protocol", None)
            if (
                existing_server is not None
                and getattr(existing_server, "started", False)
                and not existing_should_exit
                and existing_host == host
                and existing_port == port
                and existing_protocol == protocol
            ):
                self.is_running = True
                return f"{protocol}://{host}:{port}"
            logger.warning(
                "Axum server start is already in progress or shutting down; "
                "keeping the existing worker",
                extra=FILE_ONLY_LOG_EXTRA,
            )
            return None

        # Every invocation owns a fresh readiness generation.  In particular,
        # do not let a stopped server's ``started=True`` flag satisfy a
        # subsequent restart before the new Axum instance is constructed.
        if getattr(self, "video_http_thread", None) is not None:
            self._stop_video_http_server()
        self.startup_failure = None
        self._startup_error = None
        self.native_server = None
        self._server_loop = None
        self.video_http_server = None
        self.video_http_thread = None
        self._server_host = host
        self._server_port = port
        self._server_protocol = protocol
        startup_cancel_event = threading.Event()
        self._startup_cancel_event = startup_cancel_event

        with _startup_timer.phase("startup.web.axum.listener_probe"):
            can_bind = self._can_bind(host, port)
        if not can_bind:
            self.startup_failure = WebStartupFailure(
                WebStartupFailureKind.BIND_UNAVAILABLE,
                f"Axum could not bind {host}:{port}: the port is unavailable",
            )
            logger.error(
                "Axum port %s is unavailable on %s; the backend was not started",
                port,
                host,
                extra=FILE_ONLY_LOG_EXTRA,
            )
            self.is_running = False
            return None

        # Start HTTP video server if using SSL AND enabled in config (for Android compatibility)
        if use_ssl and self._is_video_http_enabled():
            video_port = self._get_video_http_port(port)
            video_host = self._get_video_http_host()
            self._start_video_http_server(
                video_host,
                video_port,
                allowed_origins=self._get_video_http_allowed_origins(port),
            )
        elif use_ssl and not self._is_video_http_enabled():
            logger.info(
                "HTTP video server disabled by configuration",
                extra=FILE_ONLY_LOG_EXTRA,
            )

        def run_server():
            loop = None
            hold_monitor = None
            try:
                logger.info(
                    "Starting Axum server on %s://%s:%s",
                    protocol,
                    host,
                    port,
                    extra=FILE_ONLY_LOG_EXTRA,
                )
                if use_ssl:
                    logger.info("Axum SSL enabled", extra=FILE_ONLY_LOG_EXTRA)
                # A timeout can win before the worker has finished building
                # its event loop/configuration.  Check the per-start cancel
                # generation before creating a server so a late worker cannot
                # unexpectedly expose a listener after start_server() failed.
                if startup_cancel_event.is_set():
                    return
                # Create new event loop for the thread
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._server_loop = loop  # broadcast用に保存
                # This loop lives as long as the server, so its DB sessions share a
                # bounded connection pool instead of opening a backend per session.
                from ..memory.database import register_pooled_event_loop
                from ..utils.event_loop_watchdog import start_event_loop_watchdog

                register_pooled_event_loop(loop)
                # Stalls of this loop expire every in-flight DB connect at once;
                # record what blocked it (the monitor exits when the loop closes).
                # A diagnostic must never fail server startup.
                try:
                    start_event_loop_watchdog(loop, name="server")
                except Exception:
                    logger.warning(
                        "Event loop watchdog could not be started",
                        exc_info=True,
                        extra=FILE_ONLY_LOG_EXTRA,
                    )
                # Record who holds pooled DB connections for long (diagnostic only).
                try:
                    from ..memory.database import start_pool_hold_monitor

                    hold_monitor = start_pool_hold_monitor(loop)
                except Exception:
                    logger.warning(
                        "DB connection hold monitor could not be started",
                        exc_info=True,
                        extra=FILE_ONLY_LOG_EXTRA,
                    )
                # Run the startup freeze after initialization but before admitting
                # user traffic. Video and worker ports do not own this policy.
                # Policy only: a failure here must never fail server startup.
                before_listen = None
                try:
                    from ..utils.gc_manager import start_gc_manager

                    before_listen = start_gc_manager(loop).before_listen
                except Exception:
                    logger.warning(
                        "GC manager could not be started",
                        exc_info=True,
                        extra=FILE_ONLY_LOG_EXTRA,
                    )
                _startup_timer.mark("startup.web.axum.thread_started")

                config = HostConfig(
                    app=self.app,
                    server=getattr(self, "server", None),
                    before_listen=before_listen,
                    **getattr(self, "web_client", {}),
                    host=host,
                    port=port,
                    ssl_keyfile=ssl_keyfile if use_ssl else None,
                    ssl_certfile=ssl_certfile if use_ssl else None,
                    graceful_seconds=_WEB_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS,
                )
                self.native_server = AxumHost(config)
                _startup_timer.mark("startup.web.axum.configured")
                if startup_cancel_event.is_set():
                    self.native_server.should_exit = True
                    return
                loop.run_until_complete(self.native_server.serve())
            except BaseException as e:
                # Propagate startup failures to the supervising thread.
                if isinstance(e, (KeyboardInterrupt, GeneratorExit)):
                    raise
                self.is_running = False
                self._startup_error = e
                self.startup_failure = self._classify_server_failure(
                    e,
                    host=host,
                    port=port,
                )
                logger.error(
                    self.startup_failure.message,
                    exc_info=True,
                    extra=FILE_ONLY_LOG_EXTRA,
                )
            finally:
                self._server_loop = None
                if hold_monitor is not None:
                    hold_monitor.cancel()
                if loop is not None:
                    try:
                        loop.run_until_complete(_cancel_remaining_server_tasks())
                        loop.run_until_complete(loop.shutdown_asyncgens())
                        loop.close()
                    except Exception:
                        logger.exception("Axum server event loop cleanup failed")
                
        self.is_running = True
        with _startup_timer.phase("startup.web.axum.thread_spawn"):
            try:
                self.server_thread = threading.Thread(target=run_server, daemon=True)
                self.server_thread.start()
            except BaseException as e:
                # This call runs on the process' caller thread.  Preserve
                # normal process control-flow exits while still classifying
                # unusual BaseException failures from a thread implementation.
                if isinstance(e, (KeyboardInterrupt, SystemExit, GeneratorExit)):
                    raise
                self.is_running = False
                self._startup_error = e
                self.startup_failure = WebStartupFailure(
                    WebStartupFailureKind.THREAD_START_FAILED,
                    f"Axum server thread could not be started: "
                    f"{self._safe_startup_exception_message(e)}",
                )
                # The optional HTTPS video helper is started before the
                # Axum worker.  If the worker thread itself cannot be
                # created, tear that helper down as part of the same failed
                # startup generation rather than leaving a listener behind.
                self._stop_video_http_server()
                self._raise_startup_failure(
                    self.startup_failure,
                    error=e,
                )
                return None

        # Axum が lifespan startup を完了するまで待つ。固定 sleep だけでは、
        # bind 失敗したスレッドを起動成功として Caddy を公開してしまう。
        startup_timeout = _web_startup_timeout_seconds()
        with _startup_timer.phase("startup.web.axum.readiness_poll"):
            deadline = _startup_monotonic() + startup_timeout
            while _startup_monotonic() < deadline:
                server = self.native_server
                thread = self.server_thread
                if (
                    server is not None
                    and getattr(server, "started", False)
                    and thread is not None
                    and thread.is_alive()
                    and not getattr(server, "should_exit", False)
                ):
                    # ``Server.started`` is set after sockets are bound and the
                    # ASGI lifespan startup has completed. Keep listener and
                    # HTTP handling milestones distinct in the log even though
                    # Axum exposes them through this single readiness flag.
                    _startup_timer.mark("startup.web.axum.listener_ready")
                    _startup_timer.mark("startup.web.axum.lifespan_ready")
                    _startup_timer.mark("startup.web.axum.http_ready")
                    return f"{protocol}://{host}:{port}"
                if (
                    server is not None
                    and getattr(server, "started", False)
                    and (
                        thread is None
                        or not thread.is_alive()
                        or getattr(server, "should_exit", False)
                    )
                ):
                    self.startup_failure = WebStartupFailure(
                        WebStartupFailureKind.THREAD_EXITED,
                        "Axum server stopped immediately after readiness",
                    )
                    break
                if thread is None or not thread.is_alive():
                    break
                _startup_sleep(0.05)

            self.is_running = False
            # Check once after the deadline to avoid a boundary race where a
            # healthy lifespan completes just as the polling window expires.
            server = self.native_server
            thread = self.server_thread
            if (
                server is not None
                and getattr(server, "started", False)
                and thread is not None
                and thread.is_alive()
                and not getattr(server, "should_exit", False)
            ):
                _startup_timer.mark("startup.web.axum.listener_ready")
                _startup_timer.mark("startup.web.axum.lifespan_ready")
                _startup_timer.mark("startup.web.axum.http_ready")
                self.is_running = True
                return f"{protocol}://{host}:{port}"

            failure = self.startup_failure
            if failure is None:
                if self._startup_error is not None:
                    failure = self._classify_server_failure(
                        self._startup_error,
                        host=host,
                        port=port,
                    )
                    self.startup_failure = failure
                elif thread is None or not thread.is_alive():
                    failure = WebStartupFailure(
                        WebStartupFailureKind.THREAD_EXITED,
                        "Axum server thread exited before readiness",
                    )
                    self.startup_failure = failure
                else:
                    failure = WebStartupFailure(
                        WebStartupFailureKind.TIMEOUT,
                        f"Axum server did not become ready on "
                        f"{protocol}://{host}:{port} within {startup_timeout:g}s",
                    )
                    self.startup_failure = failure

            if failure.kind in {
                WebStartupFailureKind.THREAD_START_FAILED,
                WebStartupFailureKind.SERVER_ERROR,
            }:
                self._stop_video_http_server()
                self._raise_startup_failure(
                    failure,
                    error=self._startup_error,
                )

            if failure.kind is WebStartupFailureKind.TIMEOUT:
                # Signal cancellation even when Axum has not been
                # constructed yet.  The worker checks this event before and
                # after construction, preventing a delayed startup path from
                # leaking a hidden backend listener.
                startup_cancel_event.set()
                if server is not None:
                    server.should_exit = True
                thread = self.server_thread
                if thread is not None and thread is not threading.current_thread():
                    thread.join(timeout=_STARTUP_CANCEL_JOIN_SECONDS)
                    if thread.is_alive():
                        logger.warning(
                            "Axum startup worker is still shutting down after timeout",
                            extra=FILE_ONLY_LOG_EXTRA,
                        )
                self._stop_video_http_server()
                logger.error(failure.message, extra=FILE_ONLY_LOG_EXTRA)
            elif failure.kind in {
                WebStartupFailureKind.THREAD_EXITED,
                WebStartupFailureKind.BIND_UNAVAILABLE,
            }:
                self._stop_video_http_server()
                logger.error(failure.message, extra=FILE_ONLY_LOG_EXTRA)
            return None
        
    def stop_server(self):
        """Stop Axum server"""
        self.is_running = False
        startup_cancel_event = getattr(self, "_startup_cancel_event", None)
        if startup_cancel_event is not None:
            startup_cancel_event.set()
        if self.native_server:
            self.native_server.should_exit = True
        self._stop_video_http_server()
        if self.server_thread:
            logger.info("Stopping Axum server", extra=FILE_ONLY_LOG_EXTRA)
            if self.server_thread is not threading.current_thread():
                self.server_thread.join(timeout=10)
                if not self.server_thread.is_alive():
                    self.server_thread = None

def create_web_interface(config, character_name):
    """Factory function for WebChatInterface"""
    return WebChatInterface(config, character_name)
