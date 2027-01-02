"""Managed Windows-native Torchcast decision process, independent of chat LLMs."""
from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any, Literal

import httpx
import psutil

from src.runtime_paths import SOURCE_ROOT
from .jev_decision_service import MAX_RESPONSE_BYTES, JevError
from .local_llm_paths import repository_root, resolve_llama_cpp_model_root, validate_managed_child

TORCHCAST_MODEL = "torchcast-decision-4b-v1.3"
TORCHCAST_DIRECTORY = "torchcast-decision-4b-v1.3.1"
REVISION = "492bfb19662f3c6e601cc9c4bd2911ac95609ed4"
RuntimeStatus = Literal["stopped", "downloading", "starting", "running", "error"]


def model_path(config: Any, *, create: bool = False) -> Path:
    root = resolve_llama_cpp_model_root(config, create=create).path
    return validate_managed_child(root, root / TORCHCAST_DIRECTORY, kind="model", create_parent=create)


def runtime_env() -> dict[str, str]:
    allowed = {"path", "systemroot", "windir", "temp", "tmp", "tmpdir", "ld_library_path"}
    env = {name: value for name, value in os.environ.items() if name.lower() in allowed}
    # Do not inherit the AoiTalk/TypeSafe/API credentials into the child.
    # torch._dynamo initializes a compiler cache via getpass.getuser().
    # Windows has no pwd module: stripping every username variable makes
    # the first import fail, then Transformers can retry a half-initialized
    # module and report a misleading duplicate-artifact assertion.
    for name in ("USERPROFILE", "LOCALAPPDATA", "APPDATA", "HOME", "CUDA_PATH",
                 "USERNAME", "USER", "LOGNAME", "LNAME", "COMSPEC"):
        if name in os.environ:
            env[name] = os.environ[name]
    env.update(HF_HUB_DISABLE_IMPLICIT_TOKEN="1", HF_HUB_DISABLE_TELEMETRY="1",
               PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", TC_ALLOW_SLOW="1", TC_GRAPHS="0")
    return env


def _shared_settings():
    from ..decision_client.config import Settings

    return Settings.load(None, os.environ)


class TorchcastDecisionRuntime:
    """One managed, loopback-only subprocess; never use llama.cpp.

    The model is loaded once per user. This process either owns it (holding the
    shared ``serve.lock`` and publishing ``runtime.json`` with owner ``aoitalk``)
    or adopts the standalone runtime another application already started.
    """

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None
        self._process: subprocess.Popen | None = None
        self._path: Path | None = None
        self._port: int | None = None
        self._key = ""
        self._serve_lock = None
        self._adopted = False
        self.status: RuntimeStatus = "stopped"
        self.error: str | None = None

    def snapshot(self, config: Any) -> dict[str, Any]:
        if self.status == "running" and self._process is not None and self._process.poll() is not None:
            self._clear_process()
            self.status, self.error = "error", "torchcast_runtime_exited"
        if self.status == "running" and self._adopted:
            from ..decision_client import torchcast_runtime as shared

            if not shared.served_by_someone(_shared_settings()):
                self._clear_process()
                self.status, self.error = "error", "torchcast_runtime_exited"
        try:
            path = str(model_path(config))
        except ValueError:
            path = None
        return {"local_status": self.status, "local_error": self.error, "model_path": path}

    def start(self, config: Any) -> None:
        self.snapshot(config)
        if self.status in {"downloading", "starting", "running"}:
            return
        self.status, self.error = "starting", None
        self._task = asyncio.create_task(self._start(config), name="decision-torchcast-4b")

    async def stop(self) -> None:
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._task = None
        self._clear_process()
        self.status, self.error = "stopped", None

    def _client(self, *, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{self._port}",
            headers={"Authorization": f"Bearer {self._key}"},
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
        )

    def _spawn(self, args: list[str], env: dict[str, str], log_name: str) -> None:
        root = repository_root()
        log_dir = root / "logs"
        log_dir.mkdir(exist_ok=True)
        with (log_dir / log_name).open("wb") as log:
            self._process = subprocess.Popen(
                [sys.executable, "-u", *args], cwd=root, env=env,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )

    def _clear_process(self, *, keep_lock: bool = False) -> None:
        # The installer can spawn download workers. Stop its owned children
        # before clearing the parent so cancellation cannot orphan transfers.
        process = self._process
        children = []
        if process is not None and process.poll() is None:
            try:
                children = psutil.Process(process.pid).children(recursive=True)
                for child in reversed(children):
                    try:
                        child.terminate()
                    except psutil.NoSuchProcess:
                        pass
            except psutil.Error:
                pass
        if self._serve_lock is not None:
            from ..decision_client import torchcast_runtime as shared

            if process is not None:
                shared.withdraw(_shared_settings(), pid=process.pid)
        self._process = None
        self._path, self._port, self._key = None, None, ""
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        self._adopted = False
        if not keep_lock:
            lock, self._serve_lock = self._serve_lock, None
            if lock is not None:
                lock.release()
        _, alive = psutil.wait_procs(children, timeout=2)
        for child in alive:
            try:
                child.kill()
            except psutil.Error:
                pass

    async def _start(self, config: Any) -> None:
        fallback = "torchcast_model_root_invalid"
        from ..decision_client import torchcast_runtime as shared

        settings = _shared_settings()
        try:
            lock = shared.ServeLock(shared.runtime_dir(settings))
            if not await asyncio.to_thread(lock.acquire):
                # Someone already serves (or is loading) the model: share it, never load twice.
                fallback = "torchcast_shared_runtime_unavailable"
                deadline = asyncio.get_running_loop().time() + 600
                while True:
                    runtime = await asyncio.to_thread(shared.locate, settings)
                    if runtime is not None:
                        break
                    if (
                        asyncio.get_running_loop().time() >= deadline
                        or not await asyncio.to_thread(shared.served_by_someone, settings)
                    ):
                        raise JevError(fallback)
                    await asyncio.sleep(1)
                self._path = model_path(config)
                self._port, self._key = int(runtime.url.rsplit(":", 1)[1]), runtime.key
                self._adopted = True
                self.status = "running"
                return
            self._serve_lock = lock
            path = model_path(config, create=True)
            root = repository_root()
            if path == root or path.is_relative_to(root):
                raise JevError("torchcast_model_root_invalid")
            marker = path / ".verified-revision"
            installed = marker.is_file() and marker.read_text(encoding="ascii").strip() == REVISION
            if not installed and shutil.disk_usage(path.parent).free < 22_000_000_000:
                raise JevError("torchcast_model_disk_full")
            self.status = "starting" if installed else "downloading"
            fallback = "torchcast_model_integrity_failed" if installed else "torchcast_model_download_failed"
            self._spawn([str(SOURCE_ROOT / "scripts/prepare_torchcast_decision.py"), "--model-dir", str(path)],
                        runtime_env(), "torchcast-decision-prepare.log")
            while self._process.poll() is None:
                await asyncio.sleep(0.25)
            if self._process.returncode:
                raise JevError(fallback)
            self._clear_process(keep_lock=True)
            self.status = "starting"
            fallback = "torchcast_runtime_start_failed"
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            key = secrets.token_urlsafe(32)
            env = runtime_env()
            env.update(AOITALK_TORCHCAST_KEY=key, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
            server_args = [str(SOURCE_ROOT / "scripts/serve_torchcast_decision.py"), "--model-dir", str(path),
                           "--port", str(port)]
            # Preserve the working reference runtime if native GPU compilation
            # or the startup parity check fails. The failed fast log is retained.
            fast_site = root / "cache/local-llm-runtime/torchcast-kernels/py312-torch210-cu128/site"
            self._spawn(server_args, env, "torchcast-decision-server.log")
            self._path, self._port, self._key = path, port, key
            try:
                await self._wait_ready()
            except JevError as exc:
                if not fast_site.is_dir() or exc.code not in {
                    "torchcast_runtime_exited", "torchcast_runtime_start_timeout",
                }:
                    raise
                self._clear_process(keep_lock=True)
                self._spawn(server_args + ["--no-fast-kernels"], env,
                            "torchcast-decision-server-fallback.log")
                self._path, self._port, self._key = path, port, key
                await self._wait_ready()
            try:
                await asyncio.to_thread(
                    shared.publish, settings, url=f"http://127.0.0.1:{port}", key=key,
                    owner="aoitalk", pid=self._process.pid,
                )
            except OSError:
                pass  # Sharing is best effort; 41's own use never depends on it.
            self.status = "running"
        except asyncio.CancelledError:
            self._clear_process()
            raise
        except (JevError, OSError, ValueError, RuntimeError, httpx.HTTPError) as exc:
            self._clear_process()
            self.status, self.error = "error", exc.code if isinstance(exc, JevError) else fallback

    async def _wait_ready(self) -> None:
        async with self._client(timeout=2) as client:
            # Cold Windows imports and external-disk checkpoint reads can exceed 180s.
            deadline = asyncio.get_running_loop().time() + 600
            while asyncio.get_running_loop().time() < deadline:
                if self._process is None or self._process.poll() is not None:
                    raise JevError("torchcast_runtime_exited")
                try:
                    response = await client.get("/health")
                    if response.status_code == 200:
                        data = response.json()
                        if data.get("status") == "ok" and data.get("model") == TORCHCAST_MODEL:
                            return
                        raise JevError("torchcast_runtime_incompatible")
                    raise JevError("torchcast_runtime_incompatible")
                except (httpx.ConnectError, httpx.TimeoutException):
                    pass
                await asyncio.sleep(0.5)
        raise JevError("torchcast_runtime_start_timeout")

    async def evaluate(self, config: Any, payload: bytes, *, timeout: float) -> Any:
        snapshot = self.snapshot(config)
        if self.status != "running" or self._path is None:
            raise JevError("torchcast_not_running")
        if snapshot["model_path"] != str(self._path):
            raise JevError("torchcast_model_root_changed")
        try:
            async with self._client(timeout=timeout) as client, client.stream(
                "POST", "/v1/systemone", content=payload, headers={"Content-Type": "application/json"}
            ) as response:
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise JevError("torchcast_invalid_response")
                return httpx.Response(200, content=bytes(body)).json()
        except httpx.TimeoutException:
            raise JevError("torchcast_timeout") from None
        except httpx.HTTPError:
            raise JevError("torchcast_request_failed") from None
        except ValueError:
            raise JevError("torchcast_invalid_response") from None


torchcast_runtime = TorchcastDecisionRuntime()
