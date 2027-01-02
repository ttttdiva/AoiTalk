"""Thin launcher for the Drama-3-Japanese-v2 loopback HTTP service.

This script intentionally does not duplicate the upstream Drama 3 service
implementation.  It dynamically imports an already-installed ``tools/drama3/service.py``
from ``--service-root`` (or ``AOITALK_DRAMA3_SERVICE_ROOT``), validates the
expected module surface, swaps only the model catalog / worker version constants
for Drama-3-Japanese-v2, and attaches an idle auto-unload watcher so the ~22 GiB
VRAM worker is released after inactivity while keeping the HTTP service alive.

When the shared upstream Drama 3 service natively supports v2, this launcher can
be removed and clients pointed directly at that service.
"""

from __future__ import annotations

import argparse
import importlib.util
import math
import os
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18768
DEFAULT_WORKER_VERSION = "0.20.3"
DEFAULT_IDLE_UNLOAD_SECONDS = 900.0

V2_MODEL_ID = "drama3-v2-q4_k"
V2_MODEL_IDS = (V2_MODEL_ID,)
V2_MODEL_FILENAMES = {
    V2_MODEL_ID: "Drama-35B-A3B-Japanese-v2-Q4_K.gguf",
}
V2_MODEL_ALIASES = {
    V2_MODEL_ID: V2_MODEL_ID,
    "v2-q4_k": V2_MODEL_ID,
    "v2_q4_k": V2_MODEL_ID,
    "q4_k": V2_MODEL_ID,
}

_REQUIRED_ATTRS: tuple[tuple[str, type | tuple[type, ...]], ...] = (
    ("MODEL_IDS", (tuple, list)),
    ("MODEL_FILENAMES", dict),
    ("MODEL_ALIASES", dict),
    ("WORKER_VERSION", str),
    ("Drama3Service", type),
    ("ServiceConfig", type),
    ("SynthesisManager", type),
    ("Drama3Error", type),
    ("ServiceBusy", type),
)

_REQUIRED_MANAGER_METHODS = ("health", "submit", "load", "unload")


def resolve_service_module_path(service_root: Path | str) -> Path:
    """Resolve ``tools/drama3/service.py`` from a service root or direct file path."""

    raw = Path(service_root).expanduser()
    if raw.is_file():
        return raw.resolve()
    candidate = raw / "tools" / "drama3" / "service.py"
    if candidate.is_file():
        return candidate.resolve()
    alt = raw / "service.py"
    if alt.is_file():
        return alt.resolve()
    raise FileNotFoundError(
        f"Drama3 upstream service.py was not found under {raw} "
        "(expected <service-root>/tools/drama3/service.py)"
    )


def load_upstream_service_module(
    service_root: Path | str,
    *,
    module_name: str = "_aoitalk_drama3_v2_upstream_service",
) -> ModuleType:
    """Load and validate the installed upstream ``service.py`` without duplicating it."""

    module_path = resolve_service_module_path(service_root)
    spec = importlib.util.spec_from_file_location(module_name, str(module_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not create import spec for {module_path}")
    module = importlib.util.module_from_spec(spec)
    # Register briefly so dataclasses / typing resolution referencing module
    # globals works cleanly on Python 3.12+.
    previous = sys.modules.get(module_name)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        if previous is None:
            sys.modules.pop(module_name, None)
        else:
            sys.modules[module_name] = previous
        raise

    validate_upstream_service_module(module, source_path=module_path)
    return module


def validate_upstream_service_module(
    module: ModuleType,
    *,
    source_path: Path | str | None = None,
) -> None:
    """Fail loudly with a clear message if the upstream module surface changed."""

    location = f" ({source_path})" if source_path else ""
    missing: list[str] = []
    invalid: list[str] = []
    for attr_name, expected_type in _REQUIRED_ATTRS:
        if not hasattr(module, attr_name):
            missing.append(attr_name)
            continue
        value = getattr(module, attr_name)
        if not isinstance(value, expected_type):
            invalid.append(
                f"{attr_name} (expected {expected_type}, got {type(value).__name__})"
            )

    if not missing and not invalid:
        service_config = getattr(module, "ServiceConfig")
        if not callable(getattr(service_config, "from_values", None)):
            missing.append("ServiceConfig.from_values")
        manager_cls = getattr(module, "SynthesisManager")
        for method_name in _REQUIRED_MANAGER_METHODS:
            if not callable(getattr(manager_cls, method_name, None)):
                missing.append(f"SynthesisManager.{method_name}")
        drama3_error = getattr(module, "Drama3Error")
        service_busy = getattr(module, "ServiceBusy")
        if not issubclass(drama3_error, BaseException):
            invalid.append("Drama3Error (must be an Exception subclass)")
        if not issubclass(service_busy, BaseException):
            invalid.append("ServiceBusy (must be an Exception subclass)")

    if missing or invalid:
        details: list[str] = []
        if missing:
            details.append("missing attributes: " + ", ".join(missing))
        if invalid:
            details.append("unexpected attribute types: " + ", ".join(invalid))
        raise RuntimeError(
            f"Incompatible Drama3 upstream service module{location}: "
            + "; ".join(details)
        )


def patch_module_for_v2(
    module: ModuleType,
    *,
    worker_version: str = DEFAULT_WORKER_VERSION,
) -> ModuleType:
    """Swap model catalog and worker version constants on the loaded module."""

    version = str(worker_version or "").strip()
    if not version:
        raise ValueError("worker_version must be a non-empty string")
    validate_upstream_service_module(module)
    module.MODEL_IDS = V2_MODEL_IDS
    module.MODEL_FILENAMES = dict(V2_MODEL_FILENAMES)
    module.MODEL_ALIASES = dict(V2_MODEL_ALIASES)
    module.WORKER_VERSION = version
    if hasattr(module, "DEFAULT_PORT"):
        module.DEFAULT_PORT = DEFAULT_PORT
    return module


class IdleUnloadMonitor:
    """Unload the resident GPU worker after an idle period without stopping HTTP.

    Active synthesis or queued jobs always reset the timer and prevent unload.
    If a job arrives concurrently with an unload attempt, upstream
    ``SynthesisManager.unload()`` raises ``ServiceBusy`` under its lock and this
    monitor backs off cleanly.
    """

    def __init__(
        self,
        service: Any,
        *,
        idle_seconds: float = DEFAULT_IDLE_UNLOAD_SECONDS,
        busy_exception: type[BaseException] = RuntimeError,
        poll_interval: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not math.isfinite(idle_seconds) or idle_seconds < 0:
            raise ValueError("idle_unload_seconds must be a non-negative finite number")
        self.service = service
        self.idle_seconds = float(idle_seconds)
        self._busy_exception = busy_exception
        self._clock = clock
        if poll_interval is not None:
            self.poll_interval = max(0.01, float(poll_interval))
        elif self.idle_seconds > 0:
            self.poll_interval = min(5.0, max(0.05, self.idle_seconds / 4.0))
        else:
            self.poll_interval = 1.0
        self._lock = threading.Lock()
        self._last_activity: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._wrapped = False
        self.unload_count = 0

    def touch(self) -> None:
        with self._lock:
            self._last_activity = self._clock()

    def attach_to_manager(self) -> None:
        """Hook manager submit/load so even brief requests reset the idle timer."""

        if self._wrapped:
            return
        manager = getattr(self.service, "manager", None)
        if manager is None:
            return
        original_submit = manager.submit
        original_load = manager.load

        def wrapped_submit(*args: Any, **kwargs: Any) -> Any:
            self.touch()
            return original_submit(*args, **kwargs)

        def wrapped_load(*args: Any, **kwargs: Any) -> Any:
            self.touch()
            result = original_load(*args, **kwargs)
            self.touch()
            return result

        manager.submit = wrapped_submit
        manager.load = wrapped_load
        self._wrapped = True

    def check_once(self) -> bool:
        """Evaluate idle state once; return True if an unload was performed."""

        if self.idle_seconds <= 0:
            return False
        manager = getattr(self.service, "manager", None)
        if manager is None:
            return False
        health = manager.health()
        if not isinstance(health, dict):
            return False
        now = self._clock()
        queue_depth = health.get("queue_depth", 0)
        is_busy = isinstance(queue_depth, int) and not isinstance(queue_depth, bool) and queue_depth > 0
        if is_busy:
            with self._lock:
                self._last_activity = now
            return False

        is_loaded = bool(health.get("ready")) or bool(health.get("model"))
        if not is_loaded:
            with self._lock:
                self._last_activity = None
            return False

        with self._lock:
            if self._last_activity is None:
                self._last_activity = now
                return False
            elapsed = now - self._last_activity
        if elapsed < self.idle_seconds:
            return False

        try:
            manager.unload()
        except self._busy_exception:
            with self._lock:
                self._last_activity = self._clock()
            return False
        except Exception as exc:
            logger = getattr(self.service, "logger", None)
            if logger is not None:
                logger.warning("drama3-v2 idle unload failed: %s", exc)
            return False

        with self._lock:
            self._last_activity = None
        self.unload_count += 1
        logger = getattr(self.service, "logger", None)
        if logger is not None:
            logger.info(
                "drama3-v2 unloaded idle worker after %.1fs of inactivity",
                elapsed,
            )
        return True

    def start(self) -> None:
        if self.idle_seconds <= 0:
            return
        self.attach_to_manager()
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="drama3-v2-idle-unload",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=5.0)

    def _run(self) -> None:
        while not self._stop.wait(self.poll_interval):
            self.check_once()


def build_v2_service(
    *,
    service_root: Path | str,
    runtime_manifest: Path | str,
    model_root: Path | str,
    data_root: Path | str | None = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    worker_version: str = DEFAULT_WORKER_VERSION,
    idle_unload_seconds: float = DEFAULT_IDLE_UNLOAD_SECONDS,
    worker_start_timeout: float = 600.0,
    request_timeout: float = 900.0,
    cancel_timeout: float = 3.0,
    module_name: str = "_aoitalk_drama3_v2_upstream_service",
) -> tuple[Any, IdleUnloadMonitor, ModuleType]:
    """Instantiate a v2-configured upstream ``Drama3Service`` and its idle monitor."""

    module = load_upstream_service_module(service_root, module_name=module_name)
    patch_module_for_v2(module, worker_version=worker_version)
    resolved_data_root = (
        Path(data_root)
        if data_root is not None
        else Path(runtime_manifest).expanduser().resolve().parent / ".runtime" / "service"
    )
    config = module.ServiceConfig.from_values(
        runtime_manifest=runtime_manifest,
        model_root=model_root,
        data_root=resolved_data_root,
        host=host,
        port=port,
        worker_start_timeout=worker_start_timeout,
        request_timeout=request_timeout,
        cancel_timeout=cancel_timeout,
    )
    service = module.Drama3Service(config)
    monitor = IdleUnloadMonitor(
        service,
        idle_seconds=idle_unload_seconds,
        busy_exception=module.ServiceBusy,
    )
    return service, monitor, module


def _default_idle_unload_seconds() -> float:
    raw = os.getenv("AOITALK_DRAMA3_V2_IDLE_UNLOAD_SECONDS", "").strip()
    if not raw:
        return DEFAULT_IDLE_UNLOAD_SECONDS
    try:
        return float(raw)
    except ValueError:
        return DEFAULT_IDLE_UNLOAD_SECONDS


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Loopback Drama-3-Japanese-v2 service wrapper reusing installed Drama3 service.py"
    )
    parser.add_argument(
        "--service-root",
        type=Path,
        default=None,
        help="Path to installed Drama3 service root containing tools/drama3/service.py "
        "(or set AOITALK_DRAMA3_SERVICE_ROOT).",
    )
    parser.add_argument("--runtime-manifest", required=True, type=Path)
    parser.add_argument("--model-root", required=True, type=Path)
    parser.add_argument("--data-root", type=Path, default=None)
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--worker-version",
        default=os.getenv("AOITALK_DRAMA3_V2_WORKER_VERSION", "").strip()
        or DEFAULT_WORKER_VERSION,
        help="Expected speech.cpp worker version string (default: 0.20.3).",
    )
    parser.add_argument(
        "--idle-unload-seconds",
        type=float,
        default=_default_idle_unload_seconds(),
        help="Seconds of inactivity before unloading the GPU worker while keeping HTTP up "
        "(default: 900; 0 disables).",
    )
    parser.add_argument("--worker-start-timeout", type=float, default=600.0)
    parser.add_argument("--request-timeout", type=float, default=900.0)
    parser.add_argument("--cancel-timeout", type=float, default=3.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    service_root = args.service_root
    if service_root is None:
        env_root = os.getenv("AOITALK_DRAMA3_SERVICE_ROOT", "").strip()
        if not env_root:
            print(
                "drama3-v2: --service-root or AOITALK_DRAMA3_SERVICE_ROOT is required",
                file=sys.stderr,
            )
            return 2
        service_root = Path(env_root)

    try:
        service, monitor, module = build_v2_service(
            service_root=service_root,
            runtime_manifest=args.runtime_manifest,
            model_root=args.model_root,
            data_root=args.data_root,
            host=args.host,
            port=args.port,
            worker_version=args.worker_version,
            idle_unload_seconds=args.idle_unload_seconds,
            worker_start_timeout=args.worker_start_timeout,
            request_timeout=args.request_timeout,
            cancel_timeout=args.cancel_timeout,
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"drama3-v2: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"drama3-v2: startup failed: {exc}", file=sys.stderr)
        return 2

    monitor.start()
    try:
        service.serve_forever()
    except KeyboardInterrupt:
        return 0
    except module.Drama3Error as exc:
        print(f"drama3-v2: {exc}", file=sys.stderr)
        return 2
    finally:
        monitor.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
