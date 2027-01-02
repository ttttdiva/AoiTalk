"""One shared host wrapper around the private EmbeddingGemma 2 worker."""

from __future__ import annotations
import asyncio
import atexit
import base64
from contextlib import nullcontext
import hashlib
from concurrent.futures import Future, ThreadPoolExecutor
import io
import json
import logging
import math
import os
from pathlib import Path
import queue
import socket
import subprocess
import threading
import tempfile
import time
from typing import Any
import uuid

from src.runtime_paths import HOME_ROOT
from ..services.embedding_feature import runtime_embedding_enabled_async
from ..services.gpu_admission import get_gpu_admission
from .config import EmbeddingConfig
from .embedding_identity import (
    DIMENSION,
    EMBEDDING_FINGERPRINT,
    EMBEDDING_IDENTITY,
    document_input,
)
from .embedding_memory_limit import COMMIT_LIMIT_ENV
from .embedding_text import safe_embedding_request_diagnostics
from .index_io import run_index_io

logger = logging.getLogger(__name__)

_shared_resource_runtime = None
# An internal executor result: completion is known, but the public API still
# returns None for a skipped or rejected encoding request.
_IPC_SETTLED = object()

def configure_embedding_resource_runtime(runtime):
    global _shared_resource_runtime
    if runtime is not None and _shared_resource_runtime is not None and _shared_resource_runtime is not runtime:
        raise RuntimeError("another embedding resource runtime is active")
    _shared_resource_runtime = runtime
    if runtime is not None:
        _register_embedding_resolver(runtime)


def clear_embedding_resource_runtime(runtime):
    global _shared_resource_runtime
    if _shared_resource_runtime is runtime:
        _shared_resource_runtime = None


def _register_embedding_resolver(runtime):
    if not hasattr(runtime, "resolvers") or not hasattr(runtime, "probes"):
        return
    if not hasattr(runtime, "_embedding_ipc_futures"):
        runtime._embedding_ipc_futures = {}
    if not hasattr(runtime, "_embedding_ipc_requests"):
        runtime._embedding_ipc_requests = {}
    if not hasattr(runtime, "_embedding_dead_observed"):
        runtime._embedding_dead_observed = {}
    runtime.resolvers[("gpu", "embedding")] = lambda entry, need: EmbeddingGemma2Embedding._resolve_ipc(runtime, entry, need)
    if not hasattr(runtime, "_embedding_cpu_probe"):
        original = runtime.probes["cpu"]
        async def cpu_probe(request, need):
            entry = ((request.get("evidence") or {}).get("operations") or {}).get(need["resource_id"], {})
            if entry.get("adapter") != "embedding":
                return await original(request, need)
            if entry.get("finished") is True:
                return True
            return await EmbeddingGemma2Embedding._resolve_ipc(
                runtime, entry, {**need, '_request_id': request['id']})
        runtime._embedding_cpu_probe = cpu_probe
        runtime.probes["cpu"] = cpu_probe


def _settled_ipc(runtime, generation):
    record = runtime._embedding_ipc_futures.get(generation)
    if record is None:
        return False
    future, fingerprint = record
    if future is None or not future.done() or future.cancelled():
        return False
    try:
        result = future.result()
    except Exception:
        return False
    return result is _IPC_SETTLED or (
        isinstance(result, dict) and result.get("ok") is True
        and result.get("request_id") == generation
        and result.get("identity") == fingerprint
    )


async def _prune_terminal_ipc(runtime):
    """Forget local probes only after the durable request is terminal."""
    from ..memory.models.shared_resources import ResourceRequest
    tracked = dict(runtime._embedding_ipc_requests)
    if not tracked:
        return
    async with runtime._session() as db:
        for generation, request_id in tracked.items():
            row = await db.get(ResourceRequest, request_id)
            if row is not None and row.state in ("released", "cancelled", "failed"):
                runtime._embedding_ipc_futures.pop(generation, None)
                runtime._embedding_dead_observed.pop(generation, None)
                runtime._embedding_ipc_requests.pop(generation, None)


async def _record_worker(section, generation, worker, private_key=None, source_request_id=None):
    from ..memory.models.shared_resources import ResourceRequest, ResourceEvent
    if private_key is not None:
        from ..services.shared_resources.process_tree import observe_job
        if observe_job(worker) is not False:
            raise RuntimeError('embedding worker could not be verified while active')
    async with section.runtime._session() as db:
        await section.runtime.service._lock(db)
        row = await db.get(ResourceRequest, section.request_id)
        evidence = dict(row.evidence or {})
        operations = dict(evidence.get("operations") or {})
        entry = dict(operations.get(section.resource_id) or {})
        if (row.owner != section.owner or row.state not in ("held", "confirming")
                or (entry.get("identity") or {}).get("generation") != generation):
            raise RuntimeError("embedding operation changed")
        entry["worker"] = worker
        operations[section.resource_id] = entry
        evidence["operations"] = operations
        row.evidence = evidence
        if private_key is not None:
            source_request_id = row.id
            db.add(ResourceEvent(request_id=row.id, event='owned_tree_started',
                                 data={'identity': worker, 'resource_id': section.resource_id}))
            db.add(ResourceEvent(request_id=row.id, event='owned_tree_private',
                                 data={'identity': worker, 'key': private_key}))
        if source_request_id is not None:
            db.add(ResourceEvent(request_id=row.id, event='embedding_worker_bound',
                                 data={'identity': worker, 'generation': generation,
                                       'resource_id': section.resource_id,
                                       'source_request_id': source_request_id}))
        await db.commit()


async def _finish_cpu_ipc(section, generation):
    from ..memory.models.shared_resources import ResourceRequest
    async with section.runtime._session() as db:
        await section.runtime.service._lock(db)
        row = await db.get(ResourceRequest, section.request_id)
        evidence = dict(row.evidence or {})
        operations = dict(evidence.get("operations") or {})
        entry = dict(operations.get(section.resource_id) or {})
        if (row.owner != section.owner or row.state not in ("held", "confirming")
                or entry.get("adapter") != "embedding"
                or (entry.get("identity") or {}).get("generation") != generation):
            raise RuntimeError("embedding operation changed")
        entry["finished"] = True
        operations[section.resource_id] = entry
        evidence["operations"] = operations
        row.evidence = evidence
        await db.commit()


# Repository boundary, fixed from the real module path at import time.
# Lifecycle tests replace __file__ to locate a fake worker script; they
# replace this constant explicitly when they need a fake repository.
_REPO_ROOT = HOME_ROOT

# A stopped worker cannot use these scratch directories anymore. If Windows
# briefly refuses a delete (for example, a scanner still holds a file handle),
# defer that cleanup and keep GPU release tied to process absence.
_PENDING_WORKER_TEMP_DIRS: dict[str, tempfile.TemporaryDirectory] = {}
_PENDING_WORKER_TEMP_DIRS_LOCK = threading.Lock()


def _retry_pending_worker_temp_cleanup() -> None:
    with _PENDING_WORKER_TEMP_DIRS_LOCK:
        pending = list(_PENDING_WORKER_TEMP_DIRS.items())
    for path, temporary in pending:
        try:
            temporary.cleanup()
        except OSError:
            continue
        with _PENDING_WORKER_TEMP_DIRS_LOCK:
            if _PENDING_WORKER_TEMP_DIRS.get(path) is temporary:
                _PENDING_WORKER_TEMP_DIRS.pop(path, None)


def _cleanup_worker_temp_dir(temporary: tempfile.TemporaryDirectory) -> None:
    path = str(getattr(temporary, "name", ""))
    try:
        temporary.cleanup()
    except OSError as exc:
        if path:
            with _PENDING_WORKER_TEMP_DIRS_LOCK:
                _PENDING_WORKER_TEMP_DIRS[path] = temporary
        logger.warning(
            "EmbeddingGemma 2 worker stopped; scratch cleanup deferred: exception_type=%s",
            type(exc).__name__,
        )


atexit.register(_retry_pending_worker_temp_cleanup)

# How long a request that arrives while a GPU lease owns the device waits before
# it reports the runtime unavailable (the usual None result, last_error set).
GPU_ADMISSION_WAIT_SECONDS = 30.0

# A timed-out process is torn down, but immediately reloading the same model
# for every queued request can keep an unhealthy runtime in a restart loop.
WORKER_TIMEOUT_RETRY_SECONDS = 60.0

_SAFE_WORKER_REQUEST_ERROR_CODES = frozenset(
    {
        "textual_multimodal_placeholder_without_image",
        "embedding_input_rejected",
        "embedding_input_too_large",
    }
)

# One text longer than this is cut before it is sent; the worker cuts again at its token limit.
# A request carries at most this many characters in total (one long text per request), so no
# request holds more attention work than the worker's own batch budget allows.
MAX_INPUT_CHARS = 65_536
REQUEST_CHAR_BUDGET = 65_536
# An input that has killed the worker this many times is refused locally instead of being sent
# again: a retry loop must never replay a request that takes the worker (or the machine) down.
CRASH_REPEAT_LIMIT = 2
_CRASH_MEMORY = 256


class EmbeddingWorkerExited(RuntimeError):
    """The worker process ended (crash, kill, or the commit limit); carries its exit code."""

    def __init__(self, exit_code: int | None):
        self.exit_code = exit_code
        super().__init__("embedding_worker_exited")


def _safe_summary(value: Any) -> dict[str, Any]:
    """Counts the worker reports about a request (never its text)."""
    raw = value if isinstance(value, dict) else {}

    def number(key):
        item = raw.get(key)
        return item if isinstance(item, int) and not isinstance(item, bool) and 0 <= item < 10**9 else None

    return {key: number(key) for key in ("texts", "max_chars", "cut", "max_tokens", "max_sequence_tokens")}


class EmbeddingRequestRejectedError(RuntimeError):
    """A worker rejected one request while its private process stayed healthy."""

    def __init__(
        self,
        error_code: str,
        diagnostics: dict[str, Any],
        *,
        error_type: str | None = None,
        input_summary: dict[str, Any] | None = None,
    ):
        self.error_code = (
            error_code
            if error_code in _SAFE_WORKER_REQUEST_ERROR_CODES
            else "embedding_input_rejected"
        )
        self.diagnostics = safe_embedding_request_diagnostics(diagnostics)
        self.error_type = error_type if isinstance(error_type, str) and error_type.isidentifier() else None
        self.input_summary = _safe_summary(input_summary)
        super().__init__(self.error_code)


class EmbeddingGemma2Embedding:
    """Persistent private IPC; no host torch/ST import or alternative encoder.

    One serialized request is active at a time. Timeout, cancellation, broken
    pipes and protocol errors stop that process; a subsequent request starts
    and loads a fresh process. Failures remain observable, without old vectors.
    """

    identity = EMBEDDING_IDENTITY
    fingerprint = EMBEDDING_FINGERPRINT

    def __init__(self, config: EmbeddingConfig, *, shared_resource_runtime=None):
        self.config = config
        self.shared_resource_runtime = shared_resource_runtime
        if shared_resource_runtime is not None:
            _register_embedding_resolver(shared_resource_runtime)
        self._owned_tree = None
        self._resource_submissions = {}
        self._submission_local = threading.local()
        self._resolved_device = None
        self.model = None
        self._initialized = False
        self._closed = False
        self._admission_lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()
        self._pending_cancellations = set()
        self._active_operation = None
        self._releasing = False
        self._idle_timer = None
        self._resident = False
        self._idle_generation = 0
        self._last_used_at = None
        self._last_release_reason = None
        # Explicit master switch: False means "forced OFF" and is authoritative
        # over an observed True; None means "follow the observed feature flag".
        self._master_override = None
        self._idle_timeout_seconds = float(getattr(config, "idle_timeout_seconds", 300.0))
        if not math.isfinite(self._idle_timeout_seconds) or self._idle_timeout_seconds < 0:
            raise ValueError("idle_timeout_seconds must be finite and non-negative")
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="embeddinggemma2-ipc"
        )
        self._process = None
        self._responses = None
        self._log = None
        self.configured_device = config.device
        self.effective_device = None
        self.precision = None
        # request-input fingerprint -> times it ended the worker process (see CRASH_REPEAT_LIMIT)
        self._crash_suspects: dict[str, int] = {}
        self.last_error = None
        self._retry_after = 0.0
        self.metrics = {}
        self._temporary = None
        atexit.register(self.close)

    def _settings(self):
        return {
            "device": self._resolved_device or self.config.device,
            "cache_dir": self.config.cache_dir,
            "local_files_only": self.config.local_files_only,
        }

    def _worker_python(self):
        return (
            Path(self.config.worker_python)
            if self.config.worker_python
            else Path("cache/embeddinggemma2/runtime/venv")
            / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        )

    def _resolve_auto_device(self):
        # Use the same interpreter and CUDA check as the isolated worker.
        python = self._worker_python()
        result = subprocess.run(
            [str(python.resolve()), "-c", "import torch; print('cuda' if torch.cuda.is_available() else 'cpu')"],
            capture_output=True, text=True, check=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME"}},
        )
        device = result.stdout.strip()
        if device not in {"cpu", "cuda"}:
            raise RuntimeError("embedding_device_observation_unavailable")
        return device

    def _start(self):
        if self._closed:
            raise RuntimeError("embedding_runtime_closed")
        submission = getattr(self._submission_local, "value", None)
        if (self._process is not None and self._process.poll() is None
                and (submission is None or self._owned_tree is not None)):
            return
        self._stop()
        _retry_pending_worker_temp_cleanup()
        python = self._worker_python()
        if not python.is_file():
            raise RuntimeError(
                "Embedding worker environment missing; run scripts/setup_embeddinggemma2_worker.py"
            )
        # Scratch must live in the OS temp area, never inside the repo.
        # Fail closed if that area itself was configured into the repo.
        repo_root = Path(_REPO_ROOT).resolve()
        system_temp = Path(tempfile.gettempdir()).resolve()
        if system_temp == repo_root or repo_root in system_temp.parents:
            raise RuntimeError("embedding_worker_temp_inside_repo")
        logs = Path("logs")
        logs.mkdir(parents=True, exist_ok=True)
        self._log = (logs / "embeddinggemma2-worker.log").open("ab")
        # Do not inherit a host PYTHONPATH/PYTHONHOME that bypasses isolation.
        env = {
            k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME"}
        }
        env["PYTHONIOENCODING"] = "utf-8"
        # The worker puts itself under a per-process commit limit (Windows Job Object), so an
        # oversized request fails alone instead of exhausting the machine's virtual memory.
        if COMMIT_LIMIT_ENV not in env:
            limit_gb = float(getattr(self.config, "worker_commit_limit_gb", 16.0))
            env[COMMIT_LIMIT_ENV] = str(int(limit_gb * 1024**3)) if limit_gb > 0 else "0"
        self._temporary = tempfile.TemporaryDirectory(
            prefix="eg2-worker-", dir=system_temp
        )
        env["AOITALK_EMBEDDING_TMP_DIR"] = self._temporary.name
        script = Path(__file__).with_name("embedding_worker.py")
        args = [str(python.resolve()), "-u", str(script)]
        options = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._log,
                       env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if submission is not None:
            from ..services.shared_resources.process_tree import spawn_owned
            loop, section, generation = submission
            async def record(identity):
                await _record_worker(section, generation, identity)
            async def record_private(identity, key):
                await _record_worker(section, generation, identity, key)
            record._record_private = record_private
            tree = asyncio.run_coroutine_threadsafe(
                spawn_owned(args, record=record, **options), loop).result()
            self._owned_tree = tree
            tree._embedding_source_request_id = section.request_id
            process = tree.process
        else:
            process = subprocess.Popen(args, **options)
        responses = queue.Queue()
        self._responses = responses
        self._process = process

        def reader():
            try:
                while line := process.stdout.readline():
                    responses.put(json.loads(line))
            except Exception as exc:
                responses.put(exc)
            finally:
                try:
                    exit_code = process.wait(timeout=2)
                except Exception:
                    exit_code = process.poll()
                responses.put(EmbeddingWorkerExited(exit_code))

        threading.Thread(
            target=reader, name="embeddinggemma2-reader", daemon=True
        ).start()

    def _stop(self):
        process = self._process
        self._responses = None
        self._initialized = False
        self.effective_device = None
        self.precision = None
        self.metrics = {}
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            self._process = None
            for handle in (process.stdin, process.stdout):
                if handle:
                    handle.close()
        if self._owned_tree is not None:
            self._owned_tree.close()
            self._owned_tree = None
        if self._log:
            self._log.close()
            self._log = None
        if self._temporary:
            temporary, self._temporary = self._temporary, None
            _cleanup_worker_temp_dir(temporary)

    def _exchange(self, op, payload, request_id, cancelled):
        if cancelled.is_set():
            raise RuntimeError("embedding_request_cancelled")
        self._start()
        submission = getattr(self._submission_local, "value", None)
        if submission is not None and self._owned_tree is not None:
            loop, section, generation = submission
            asyncio.run_coroutine_threadsafe(
                _record_worker(section, generation, self._owned_tree.identity,
                               source_request_id=getattr(self._owned_tree, '_embedding_source_request_id', None)), loop).result()
        request = {
            "request_id": request_id,
            "identity": self.fingerprint,
            "op": op,
            **payload,
        }
        encoded = (json.dumps(request, separators=(",", ":")) + "\n").encode()
        if len(encoded) > 128 * 1024 * 1024:
            raise ValueError("embedding_request_too_large")
        # The cold model load is the only slow, disk-bound step. Giving it the
        # inference deadline kills a start that is still making progress, and
        # the next request then restarts it from zero (a restart loop).
        starting = op == "initialize"
        deadline = time.monotonic() + (
            self.config.startup_timeout_seconds
            if starting
            else self.config.request_timeout_seconds
        )
        writes = queue.Queue()
        process = self._process

        def write_request():
            try:
                process.stdin.write(encoded)
                process.stdin.flush()
                writes.put(None)
            except Exception as exc:
                writes.put(exc)

        self._submission_local.dispatched = True
        threading.Thread(
            target=write_request, name="embeddinggemma2-writer", daemon=True
        ).start()
        while True:
            if cancelled.is_set():
                self._stop()
                raise RuntimeError("embedding_request_cancelled")
            if time.monotonic() > deadline:
                self._stop()
                raise TimeoutError("embedding_worker_write_timeout")
            try:
                write_error = writes.get(timeout=0.1)
            except queue.Empty:
                continue
            if write_error is not None:
                self._stop()
                raise write_error
            break
        while True:
            if cancelled.is_set():
                self._stop()
                raise RuntimeError("embedding_request_cancelled")
            if time.monotonic() > deadline:
                self._stop()
                raise TimeoutError(
                    "embedding_worker_startup_timeout"
                    if starting
                    else "embedding_worker_request_timeout"
                )
            try:
                response = self._responses.get(
                    timeout=min(0.1, max(0.001, deadline - time.monotonic()))
                )
            except queue.Empty:
                continue
            if isinstance(response, Exception):
                if isinstance(response, EmbeddingWorkerExited):
                    logger.warning(
                        "EmbeddingGemma 2 worker exited mid-request: op=%s exit_code=%s device=%s precision=%s",
                        op,
                        "?" if response.exit_code is None else hex(response.exit_code & 0xFFFFFFFF),
                        self.effective_device,
                        self.precision,
                    )
                self._stop()
                raise response
            if (
                response.get("request_id") != request_id
                or response.get("identity") != self.fingerprint
            ):
                self._stop()
                raise RuntimeError("embedding_worker_protocol_identity_mismatch")
            if not response.get("ok"):
                if response.get("error_category") == "request":
                    raise EmbeddingRequestRejectedError(
                        response.get("error_code", "embedding_input_rejected"),
                        response.get("diagnostics"),
                        error_type=response.get("error_type"),
                        input_summary=response.get("input_summary"),
                    )
                error_type = response.get("error_type")
                logger.warning(
                    "EmbeddingGemma 2 worker error: op=%s error_type=%s device=%s precision=%s input=%s",
                    op,
                    error_type if isinstance(error_type, str) and error_type.isidentifier() else None,
                    self.effective_device,
                    self.precision,
                    _safe_summary(response.get("input_summary")),
                )
                raise RuntimeError("embedding_worker_runtime_error")
            self.metrics = response.get("metrics", {})
            return response

    def _request_sync(self, op, payload, request_id, cancelled):
        # Serialize terminal close with all worker creation/exchange/teardown.
        with self._lifecycle_lock:
            submission = self._resource_submissions.get(request_id)
            with self._admission_lock:
                if self._closed or cancelled.is_set():
                    return _IPC_SETTLED if submission is not None else None
                self._active_operation = op
            try:
                self._submission_local.value = submission
                self._submission_local.settled = False
                self._submission_local.dispatched = False
                result = self._request_sync_owned(op, payload, request_id, cancelled)
                if submission is not None and self._submission_local.settled:
                    return _IPC_SETTLED
                return result
            finally:
                self._submission_local.value = None
                self._submission_local.settled = False
                self._submission_local.dispatched = False
                self._resource_submissions.pop(request_id, None)
                with self._admission_lock:
                    self._active_operation = None
                    self._last_used_at = time.monotonic()

    @staticmethod
    def _crash_key(op, payload):
        """Identity of an encode input, to recognise one that keeps killing the worker."""
        if op not in {"encode", "validate_query"}:
            return None
        try:
            encoded = json.dumps(payload.get("inputs"), sort_keys=True, default=str)
        except (TypeError, ValueError):
            return None
        return hashlib.sha256(f"{op}:{payload.get('mode')}:{encoded}".encode()).hexdigest()

    def _accept_initialization(self, response):
        if response.get("dimension") != DIMENSION:
            raise RuntimeError("embedding_dimension_mismatch")
        self.effective_device = response["device"]
        self.precision = response["precision"]
        self._initialized = True

    def _request_sync_owned(self, op, payload, request_id, cancelled):
        started = time.monotonic()
        try:
            if time.monotonic() < self._retry_after:
                self.last_error = "embedding_worker_retry_cooldown"
                self._submission_local.settled = True
                return None
            if (op == "initialize" and self._initialized
                    and self._process is not None and self._process.poll() is None):
                return {"ok": True, "dimension": DIMENSION,
                        "request_id": request_id, "identity": self.fingerprint,
                        "device": self.effective_device, "precision": self.precision}
            if op != "initialize" and (
                not self._initialized
                or self._process is None
                or self._process.poll() is not None
            ):
                self._accept_initialization(self._exchange(
                    "initialize",
                    {"settings": self._settings()},
                    uuid.uuid4().hex,
                    cancelled,
                ))
            crash_key = self._crash_key(op, payload)
            if crash_key is not None and self._crash_suspects.get(crash_key, 0) >= CRASH_REPEAT_LIMIT:
                raise EmbeddingRequestRejectedError(
                    "embedding_input_too_large",
                    {"mode": payload.get("mode")},
                    error_type="EmbeddingWorkerExited",
                    input_summary={"texts": len(payload.get("inputs") or [])},
                )
            try:
                response = self._exchange(op, payload, request_id, cancelled)
            except EmbeddingWorkerExited:
                if crash_key is not None:
                    if len(self._crash_suspects) >= _CRASH_MEMORY:
                        self._crash_suspects.pop(next(iter(self._crash_suspects)))
                    self._crash_suspects[crash_key] = self._crash_suspects.get(crash_key, 0) + 1
                raise
            if op == "initialize":
                self._accept_initialization(response)
            self.last_error = None
            self._retry_after = 0.0
            return response
        except EmbeddingRequestRejectedError as exc:
            self.last_error = exc.error_code
            diagnostics = exc.diagnostics
            logger.warning(
                "EmbeddingGemma 2 request rejected: code=%s error_type=%s mode=%s input_types=%s "
                "image_count=%d special_token_counts=%s device=%s precision=%s input=%s",
                exc.error_code,
                exc.error_type,
                diagnostics["mode"],
                diagnostics["input_types"],
                diagnostics["image_count"],
                diagnostics["special_token_counts"],
                self.effective_device,
                self.precision,
                exc.input_summary,
            )
            # The worker returned a request-scoped rejection and remains alive.
            # Do not unload/reload the model for a malformed or unrepresentable
            # text input; a later independent request can still use this process.
            self._submission_local.settled = True
            return None
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            if isinstance(exc, TimeoutError):
                self._retry_after = time.monotonic() + WORKER_TIMEOUT_RETRY_SECONDS
            self._stop()
            if not getattr(self._submission_local, "dispatched", False):
                self._submission_local.settled = True
            logger.warning(
                "EmbeddingGemma 2 worker unavailable: op=%s elapsed=%.1fs %s",
                op,
                time.monotonic() - started,
                self.last_error,
            )
            return None

    def _submit_admitted(self, op, payload, cancelled, request_id=None):
        """Keep the IPC pending until its executor actually settles."""
        self._cancel_idle_timer_locked()
        self._pending_cancellations.add(cancelled)
        try:
            request_id = request_id or uuid.uuid4().hex
            future = self._executor.submit(
                self._request_sync, op, payload, request_id, cancelled
            )
        except BaseException:
            self._pending_cancellations.discard(cancelled)
            self._schedule_idle_timer_locked()
            raise

        def settled(_):
            self._resource_submissions.pop(request_id, None)
            with self._admission_lock:
                self._pending_cancellations.discard(cancelled)
                self._schedule_idle_timer_locked()

        future.add_done_callback(settled)
        return future

    async def _request(self, op, payload):
        with self._admission_lock:
            if self._closed:
                raise RuntimeError("embedding_runtime_closed")
        # Do not create a resource request when the feature is disabled.
        if not await runtime_embedding_enabled_async():
            self.last_error = "embedding_disabled"
            return None
        with self._admission_lock:
            if self._master_override is False:
                self.last_error = "embedding_disabled"
                return None
        from ..services.shared_resources.boundary import _context, bind_resource_context
        current = _context.get()
        job_context = current if current and current[0].get("job_id") else None
        runtime = (job_context[1] if job_context else
                   getattr(self, "shared_resource_runtime", None) or _shared_resource_runtime)
        if runtime is not None:
            _register_embedding_resolver(runtime)
            await _prune_terminal_ipc(runtime)
        # The same Job step must adopt its parked request on the next attempt.
        operation_id = ("embedding:" + hashlib.sha256(json.dumps(
            [op, payload], sort_keys=True, separators=(",", ":"), default=str
        ).encode()).hexdigest()) if job_context else None
        binding = (nullcontext() if job_context else
                   bind_resource_context(owner_user_id="embedding", runtime=runtime)
                   if runtime is not None else nullcontext())
        device = str(self.config.device or "auto").lower()
        if device == "auto":
            device = self._resolved_device or await asyncio.to_thread(self._resolve_auto_device)
        self._resolved_device = device
        if op == "initialize":
            payload = {**payload, "settings": self._settings()}
        if device == "cpu":
            if runtime is None:
                return await self._request_without_section(op, payload, cpu_only=True)
            import psutil
            from ..services.shared_resources.boundary import bind_resource_context, resource_section
            generation = uuid.uuid4().hex
            identity = {"pid": os.getpid(), "create_time": psutil.Process().create_time(),
                        "generation": generation}
            with binding:
                async with resource_section("cpu", "local", operation_id=operation_id or generation) as section:
                    return await self._request_with_evidence(op, payload, section, identity, cpu=True)
        if runtime is None:
            raise RuntimeError("embedding_gpu_resource_unavailable")
        index = device.split(":", 1)[1] if device.startswith("cuda:") else "0"
        if not index.isdigit():
            raise ValueError("invalid embedding GPU index")
        from ..services.shared_resources.boundary import bind_resource_context, resource_section
        from ..memory.models.shared_resources import Resource
        async with runtime._session() as db:
            resource = await db.get(Resource, f"gpu:{index}")
            if resource is None or resource.snapshot_at is None:
                raise RuntimeError("embedding_gpu_resource_unavailable")
            baseline = (resource.snapshot or {}).get("free_vram_mb")
            if baseline is None:
                raise RuntimeError("embedding_gpu_vram_unavailable")
        generation = uuid.uuid4().hex
        import psutil

        identity = {"epoch": get_gpu_admission().boot_id, "generation": generation,
                    "vram_baseline": baseline,
                    "owner_process": {"host": socket.gethostname(), "pid": os.getpid(),
                                      "create_time": psutil.Process().create_time()}}
        with binding:
            # Embedding is light work: ask for a quarter of the compute slot, so that other
            # programs' everyday GPU use (desktop, browser) never holds it back.
            async with resource_section("gpu", index, operation_id=operation_id or generation,
                                        needs=[{"resource_id": f"gpu:{index}", "slots": 0.25}]) as section:
                return await self._request_with_evidence(op, payload, section, identity)

    async def _request_with_evidence(self, op, payload, section, identity, *, cpu=False):
        runtime = section.runtime
        generation = identity["generation"]
        begun = False
        runtime._embedding_ipc_requests[generation] = section.request_id
        try:
            await section.begin_operation(adapter="embedding", identity=identity)
            begun = True
            self._resource_submissions[generation] = (asyncio.get_running_loop(), section, generation)
            return await self._request_without_section(op, payload, request_id=generation)
        finally:
            # Submission and future registration are one synchronous block.
            # No future means the call failed or was disabled before dispatch.
            if generation not in runtime._embedding_ipc_futures:
                self._resource_submissions.pop(generation, None)
                unsent = Future()
                unsent.set_result(_IPC_SETTLED)
                runtime._embedding_ipc_futures[generation] = (unsent, self.fingerprint)
            if begun and _settled_ipc(runtime, generation):
                if cpu:
                    await _finish_cpu_ipc(section, generation)
                else:
                    await section.finish_operation(adapter="embedding", identity=identity, confirmed=True)
                runtime._embedding_ipc_futures.pop(generation, None)

    @staticmethod
    async def _resolve_ipc(runtime, entry, need):
        identity = entry.get("identity") or {}
        generation = identity.get("generation")
        record = getattr(runtime, "_embedding_ipc_futures", {}).get(generation)
        if record is not None:
            future, _ = record
            if future is not None and not future.done():
                return False
            if _settled_ipc(runtime, generation):
                return True
        from ..services.shared_resources.process_tree import observe_job
        worker = entry.get("worker")
        owner = identity.get("owner_process")
        if not worker and owner and owner.get("host") == socket.gethostname():
            # The worker is recorded before it can run a newly spawned process
            # or receive input on a resident process. A dead owner with no
            # binding therefore proves this request never reached the GPU.
            from ..services.shared_resources.proofs import process_status
            return (await asyncio.to_thread(process_status, {"processes": [owner]}))[0]
        from sqlalchemy import select
        from ..memory.models.shared_resources import Resource, ResourceEvent

        if worker and worker.get('version') == 2 and worker.get('kind') == 'linux-subreaper':
            async with runtime._session() as db:
                events = (await db.scalars(select(ResourceEvent).where(
                    ResourceEvent.event == 'embedding_worker_bound',
                    ResourceEvent.request_id == need.get('_request_id')))).all()
                bindings = [event for event in events if isinstance(event.data, dict)
                            and event.data.get('identity') == worker
                            and event.data.get('generation') == generation
                            and event.data.get('resource_id') == need.get('resource_id')]
                sources = {event.data.get('source_request_id') for event in bindings}
                if len(sources) != 1 or None in sources:
                    return False
                source = sources.pop()
                started = (await db.scalars(select(ResourceEvent).where(
                    ResourceEvent.request_id == source,
                    ResourceEvent.event == 'owned_tree_started'))).all()
                if not any(isinstance(event.data, dict) and event.data.get('identity') == worker
                           and event.data.get('resource_id') == need.get('resource_id')
                           for event in started):
                    return False
            observed = await runtime._linux_tree_result(worker, source)
        else:
            observed = observe_job(worker) if worker else None
        if observed is not True:
            return False
        if entry.get("kind") == "cpu":
            return True
        from datetime import datetime
        from ..services.shared_resources.capacity import availability, number
        observed = runtime._embedding_dead_observed.setdefault(generation, datetime.utcnow())
        async with runtime._session() as db:
            resource = await db.get(Resource, need.get("resource_id"))
            if resource is None or resource.snapshot_at is None or resource.snapshot_at < observed:
                return False
            snapshot = resource.snapshot or {}
            free = snapshot.get("free_vram_mb")
            baseline = identity.get("vram_baseline")
            if snapshot.get("offline") or not number(free):
                return False
            if number(baseline) and free >= baseline:
                return True
            if (os.name != "nt" or not worker or worker.get("version") != 1
                    or worker.get("verified") is not True or not need.get("_request_id") or resource.kind != "gpu"):
                return False
            _, unavailable = availability(resource, [], datetime.utcnow(), runtime.service.snapshot_max_age)
            if unavailable:
                return False
            # The verified Windows Job Object has no surviving members.
            # Match the persisted binding before releasing its reservation.
            # Admission still uses today's actual free capacity, even when
            # independent GPU occupants changed it since this IPC started.
            bindings = (await db.scalars(select(ResourceEvent).where(
                ResourceEvent.request_id == need["_request_id"],
                ResourceEvent.event == "embedding_worker_bound",
            ))).all()
            return any(isinstance(event.data, dict) and event.data.get("identity") == worker
                       and event.data.get("generation") == generation
                       and event.data.get("resource_id") == need["resource_id"] for event in bindings)

    async def _request_without_section(self, op, payload, *, request_id=None, cpu_only=False):
        """Submit CPU IPC or IPC already protected by the shared section."""
        if request_id is None and not cpu_only:
            raise RuntimeError("embedding IPC requires a resource section")
        cancelled = threading.Event()
        observed_enabled = await runtime_embedding_enabled_async()
        with self._admission_lock:
            if self._closed:
                raise RuntimeError("embedding_runtime_closed")
            if self._master_override is False or not observed_enabled:
                self.last_error = "embedding_disabled"
                return None
            submitted = self._submit_admitted(op, payload, cancelled, request_id)
            from ..services.shared_resources.boundary import _context
            context = _context.get()
            runtime = context[1] if context else (getattr(self, "shared_resource_runtime", None) or _shared_resource_runtime)
            if runtime is not None and request_id is not None:
                runtime._embedding_ipc_futures[request_id] = (submitted, self.fingerprint)
            future = asyncio.wrap_future(submitted)
        try:
            result = await asyncio.shield(future)
            return None if result is _IPC_SETTLED else result
        except asyncio.CancelledError:
            cancelled.set()
            # The executor callback owns the pending marker; a stuck transport
            # leaves the ledger confirming rather than blocking cancellation.
            try:
                await asyncio.wait_for(asyncio.shield(future), timeout=2.0)
            except (asyncio.CancelledError, Exception):
                pass
            raise

    async def initialize(self):
        if self._closed:
            return False
        # Even the warm fast path is admitted and serialized with release.
        return bool(await self._request("initialize", {"settings": self._settings()}))

    @staticmethod
    def _plan_batches(inputs: list[Any], size: int) -> tuple[list[list[Any]], int]:
        """Cut over-long texts, then group inputs by count and by total characters."""
        bounded: list[Any] = []
        cut = 0
        for item in inputs:
            if isinstance(item, str) and len(item) > MAX_INPUT_CHARS:
                item = item[:MAX_INPUT_CHARS]
                cut += 1
            bounded.append(item)
        batches: list[list[Any]] = []
        current: list[Any] = []
        chars = 0
        for item in bounded:
            length = len(item) if isinstance(item, str) else 0
            if current and (len(current) >= size or chars + length > REQUEST_CHAR_BUDGET):
                batches.append(current)
                current, chars = [], 0
            current.append(item)
            chars += length
        if current:
            batches.append(current)
        return batches, cut

    async def _encode(self, inputs: list[Any], *, mode: str):
        if not inputs:
            return []
        vectors = []
        batches, cut = self._plan_batches(inputs, min(32, max(1, self.config.batch_size)))
        if cut:
            logger.info(
                "EmbeddingGemma 2 input cut before sending: mode=%s texts=%d cut=%d limit_chars=%d",
                mode, len(inputs), cut, MAX_INPUT_CHARS,
            )
        for batch in batches:
            response = await self._request(
                "encode",
                {"inputs": batch, "mode": mode, "batch_size": self.config.batch_size},
            )
            result = response.get("vectors", []) if response else []
            if len(result) != len(batch) or any(
                len(v) != DIMENSION
                or not all(math.isfinite(float(x)) for x in v)
                or abs(sum(float(x) ** 2 for x in v) - 1) > 0.01
                for v in result
            ):
                self.last_error = (
                    self.last_error
                    or "Invalid embedding count, dimension, finite values or norm"
                )
                return []
            vectors.extend(result)
        return vectors

    async def embed(self, texts: list[str], *, titles: list[str] | None = None):
        if titles is not None and len(titles) != len(texts):
            raise ValueError("Each document needs its title")
        return await self._encode(
            [
                document_input(text, titles[i] if titles else None)
                for i, text in enumerate(texts)
            ],
            mode="document",
        )

    async def embed_similarity(self, texts: list[str]):
        """文どうしを比べるためのベクトル。索引の document 形式とは混ぜない。"""
        return await self._encode(
            [f"task: sentence similarity | query: {text}" for text in texts],
            mode="document",
        )

    async def embed_query(self, query: str, *, code: bool = False):
        result = await self._encode(
            [query], mode="CodeRetrieval" if code else "SearchQuery"
        )
        return result[0] if result else None

    @staticmethod
    def _pack_media(item):
        import numpy as np
        from PIL import Image

        packed = {}
        for modality, value in item.items():
            if modality == "image":
                if not isinstance(value, Image.Image):
                    with Image.open(value) as image:
                        value = image.convert("RGB").copy()
                buffer = io.BytesIO()
                value.save(buffer, format="PNG")
                raw = buffer.getvalue()
            elif modality == "audio":
                values = np.asarray(value, dtype="<f4")
                if (
                    values.ndim != 1
                    or not 0 < len(values) <= 480000
                    or not np.isfinite(values).all()
                ):
                    raise ValueError("Invalid mono16k audio chunk")
                raw = values.tobytes()
            elif modality == "video":
                # Host callers obtain this derived clip from MediaPreparationService
                # only after resolving the original's current ACL.
                raw = Path(value).read_bytes()
            else:
                raise ValueError("Unsupported native media key")
            if len(raw) > 64 * 1024 * 1024:
                raise ValueError("Media chunk exceeds IPC limit")
            packed[modality] = {
                "encoding": "base64",
                "data": base64.b64encode(raw).decode("ascii"),
            }
        return packed

    async def encode_media(self, inputs):
        vectors = []
        size = min(32, max(1, self.config.batch_size))
        for offset in range(0, len(inputs), size):
            packed = await run_index_io(
                lambda: [
                    self._pack_media(item) for item in inputs[offset : offset + size]
                ]
            )
            result = await self._encode(packed, mode="media")
            if len(result) != len(packed):
                return []
            vectors.extend(result)
        return vectors

    @classmethod
    def _pack_query(cls, item):
        """Query-only text/list extension; media IPC still carries bytes only."""
        if isinstance(item, str):
            return item
        if not isinstance(item, dict) or not item or set(item) - {"text", "image", "audio", "video"}:
            raise ValueError("invalid_native_query")
        if set(item) == {"text"}:
            if not isinstance(item["text"], str):
                raise ValueError("invalid_query_text")
            return item["text"]
        packed = {}
        for modality, value in item.items():
            if modality == "text":
                if not isinstance(value, str):
                    raise ValueError("invalid_query_text")
                packed[modality] = value
                continue
            values = value if isinstance(value, list) else [value]
            if not values or len(values) > 16:
                raise ValueError("invalid_query_media_list")
            if modality == "image":
                from PIL import Image
                if any(not isinstance(v, Image.Image) for v in values):
                    raise ValueError("query_image_requires_decoded_original")
            elif modality == "audio":
                if any(isinstance(v, (str, Path)) for v in values):
                    raise ValueError("query_audio_requires_decoded_original")
            elif modality == "video":
                from .media_query import require_query_video
                values = [require_query_video(v) for v in values]
            # Video is a server-created clip from MediaQueryPreparer. The
            # worker receives its bytes, never a client path or URL.
            packed[modality] = [cls._pack_media({modality: v})[modality] for v in values]
        return packed

    async def encode_query_inputs(self, inputs, *, max_tokens=8192):
        if type(max_tokens) is not int or not 1 <= max_tokens <= 8192:
            raise ValueError("invalid_query_token_budget")
        size = min(32, max(1, self.config.batch_size))
        from .index_io import run_index_io
        batches = [inputs[i:i + size] for i in range(0, len(inputs), size)]
        # Check every window before any inference. No prefix becomes a
        # successful result when a distant PDF page exceeds the budget.
        for batch in batches:
            packed_holder = [None]
            try:
                await run_index_io(
                    lambda: packed_holder.__setitem__(
                        0, [self._pack_query(item) for item in batch]
                    )
                )
                packed = packed_holder.pop()
            except BaseException:
                packed_holder.clear()
                raise
            try:
                if not await self._request(
                    "validate_query", {"inputs": packed, "max_tokens": max_tokens}
                ):
                    return []
            finally:
                packed_holder.clear()
                del packed
        vectors = []
        for batch in batches:
            packed_holder = [None]
            try:
                await run_index_io(
                    lambda: packed_holder.__setitem__(
                        0, [self._pack_query(item) for item in batch]
                    )
                )
                packed = packed_holder.pop()
            except BaseException:
                packed_holder.clear()
                raise
            try:
                response = await self._request(
                    "encode",
                    {
                        "inputs": packed,
                        "mode": "query",
                        "max_tokens": max_tokens,
                        "batch_size": size,
                    },
                )
            finally:
                packed_holder.clear()
                del packed
            result = response.get("vectors", []) if response else []
            if len(result) != len(batch) or any(len(v) != DIMENSION
                    or not all(math.isfinite(float(x)) for x in v)
                    or abs(sum(float(x)**2 for x in v) - 1) > 0.01 for v in result):
                self.last_error = self.last_error or "invalid_query_embedding_output"
                return []
            vectors.extend(result)
        return vectors

    def _cancel_idle_timer_locked(self):
        self._idle_generation += 1
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _schedule_idle_timer_locked(self):
        """Schedule the release timer that follows completed work.

        The closed/pending/process guards stay in force, so an in-flight or
        queued request is never interrupted. While the master override is
        False the timer is a near-immediate ``disabled`` drain: it fires even
        when ``idle_timeout_seconds`` is 0, because an explicit OFF must unload
        a loaded worker once the last request actually settles. Otherwise the
        regular idle timeout applies unchanged.
        """
        if (self._closed or self._pending_cancellations or self._process is None):
            return
        self._cancel_idle_timer_locked()
        if self._master_override is False:
            delay = 0.001
            reason = "disabled"
        else:
            if self._resident:
                return
            if self._idle_timeout_seconds <= 0 or self._last_used_at is None:
                return
            delay = max(0.001, self._idle_timeout_seconds -
                        (time.monotonic() - self._last_used_at))
            reason = "idle"
        timer = threading.Timer(delay, self._release_if_idle,
                                args=(reason, self._idle_generation))
        timer.name = "embeddinggemma2-idle-release"
        timer.daemon = True
        self._idle_timer = timer
        timer.start()

    def get_status(self):
        """Return an observational snapshot without starting or keeping a worker alive.

        Metrics are the last response's sample, only exposed while that same
        worker is loaded. A crashed process is never reported as loaded.
        """
        with self._admission_lock:
            process = self._process
            exit_code = process.poll() if process is not None else None
            running = process is not None and exit_code is None
            loaded = running and self._initialized and not self._releasing
            pending = len(self._pending_cancellations)
            active = int(self._active_operation is not None)
            error = self.last_error
            if process is not None and not running:
                error = error or f"embedding_worker_exited (exit_code={exit_code})"
            if self._closed:
                state = "closed"
            elif self._releasing:
                state = "releasing"
            elif active and not loaded:
                state = "loading"
            elif pending:
                state = "busy"
            elif loaded:
                state = "loaded"
            else:
                state = "failed" if error else "unloaded"
            return {
                "state": state,
                "loaded": bool(loaded),
                "process_running": running,
                "pid": process.pid if running else None,
                "configured_device": self.configured_device,
                "effective_device": self.effective_device if loaded else None,
                "precision": self.precision if loaded else None,
                "fingerprint": self.fingerprint,
                "dimension": DIMENSION,
                "active_requests": active,
                "queued_requests": max(0, pending - active),
                "pending_requests": pending,
                "idle_timeout_seconds": self._idle_timeout_seconds,
                "idle_seconds": (max(0.0, time.monotonic() - self._last_used_at)
                                 if loaded and not pending and self._last_used_at is not None
                                 else None),
                "metrics": dict(self.metrics) if loaded else {},
                "metrics_source": "last_worker_response" if loaded and self.metrics else None,
                "last_release_reason": self._last_release_reason,
                "last_error": error,
            }

    def _release_if_idle(self, reason="manual", generation=None):
        # Reserve the lifecycle while admission is locked, without ever waiting
        # there. New work may queue afterwards, then lazily reload after teardown.
        with self._admission_lock:
            if self._closed:
                return {"released": False, "reason": "closed", "status": self.get_status()}
            if generation is not None and generation != self._idle_generation:
                return {"released": False, "reason": "superseded", "status": self.get_status()}
            if self._pending_cancellations or not self._lifecycle_lock.acquire(blocking=False):
                return {"released": False, "reason": "busy", "status": self.get_status()}
            self._cancel_idle_timer_locked()
            self._releasing = True
        result_reason = reason
        try:
            process = self._process
            released = process is not None and process.poll() is None
            self._stop()
            with self._admission_lock:
                if released:
                    self._last_release_reason = reason
                else:
                    result_reason = "not_loaded"
        except Exception as exc:
            released = False
            result_reason = "error"
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.error("EmbeddingGemma 2 worker release failed: %s", self.last_error)
        finally:
            with self._admission_lock:
                self._releasing = False
            self._lifecycle_lock.release()
        return {"released": released, "reason": result_reason,
                "status": self.get_status()}

    async def release(self):
        """Unload this private worker only when no inference is active or queued.

        Busy requests are not cancelled. The wrapper stays usable, and its
        next request lazily starts the exact same model and vector identity.
        """
        return await asyncio.to_thread(self._release_if_idle)

    def apply_resident(self, enabled: bool):
        """Keep an already loaded worker until disabled, without interrupting work."""
        with self._admission_lock:
            if self._closed:
                return
            self._resident = enabled
            self._cancel_idle_timer_locked()
            self._schedule_idle_timer_locked()

    def apply_master_enabled(self, enabled: bool):
        """Apply an explicit master switch; never loads and never cancels work.

        ``False`` records an authoritative OFF override and schedules the
        near-immediate ``disabled`` drain timer under the admission lock. No
        pending or in-flight request is cancelled: while work is pending the
        timer is simply not scheduled, and the existing settled callback
        schedules it after the future actually completes, so OFF drains and
        then unloads.

        ``True`` clears the override, cancels any stale ``disabled`` timer and
        restores the regular idle timer. It does not start, load or warm this
        runtime; the next admitted ``_request`` loads lazily as usual.
        """
        with self._admission_lock:
            if self._closed:
                return
            if not enabled:
                self._master_override = False
                self._schedule_idle_timer_locked()
                return
            self._master_override = None
            self._cancel_idle_timer_locked()
            self._schedule_idle_timer_locked()

    @property
    def dimension(self):
        return DIMENSION

    def close(self):
        with self._admission_lock:
            self._closed = True
            self._cancel_idle_timer_locked()
            for cancelled in self._pending_cancellations:
                cancelled.set()
        # Active IPC notices cancellation and exits before teardown; queued
        # calls observe _closed and cannot resurrect a worker after close.
        with self._lifecycle_lock:
            self._stop()
        self._executor.shutdown(wait=False, cancel_futures=True)


_shared_runtime = None
_runtime_lock = threading.Lock()


def peek_embedding_runtime():
    """Return the current wrapper without creating, starting, or refreshing it."""
    with _runtime_lock:
        return _shared_runtime


def get_embedding(config, *, shared_resource_runtime=None):
    global _shared_runtime
    with _runtime_lock:
        if _shared_runtime is None or _shared_runtime._closed:
            _shared_runtime = EmbeddingGemma2Embedding(config, shared_resource_runtime=shared_resource_runtime)
        elif _shared_runtime.config != config:
            raise RuntimeError(
                "Conflicting embedding runtime placement; use one common RAG config"
            )
        if shared_resource_runtime is not None:
            existing = _shared_runtime.shared_resource_runtime
            if existing is not None and existing is not shared_resource_runtime:
                raise RuntimeError("Conflicting embedding resource runtime")
            _shared_runtime.shared_resource_runtime = shared_resource_runtime
        return _shared_runtime
