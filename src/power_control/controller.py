"""AoiTalk の状態確認・起動・停止の状態機械。

起動は 85_CaddyGateway の Supervisor（または設定したコマンド）へ依頼し、停止は
稼働中の AoiTalk へ正常終了を依頼する。このモジュールはプロセスを kill しない。
"""

from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from . import protocol
from .settings import PowerSettings

logger = logging.getLogger(__name__)

STOPPED = "stopped"
STARTING = "starting"
RUNNING = "running"
STOPPING = "stopping"
ERROR = "error"

LOCAL_STOP_PATH = "/api/power/local-stop"
_MAX_RESPONSE_BYTES = 64 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - urllib hook
        return None


# loopback 通信に環境のプロキシやリダイレクトを使わない。
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _http(
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 3.0,
) -> tuple[int, dict]:
    """HTTP status と JSON オブジェクト。応答が無いときは status 0。"""
    request = urllib.request.Request(url, data=body, method=method, headers=dict(headers or {}))
    try:
        try:
            response = _OPENER.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            status = int(response.status if hasattr(response, "status") else response.code)
            raw = response.read(_MAX_RESPONSE_BYTES)
    except (OSError, ValueError):
        return 0, {}
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        value = {}
    return status, value if isinstance(value, dict) else {}


def port_is_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class AoiTalkProbe:
    def __init__(self, api_origin: str, next_port: int, *, timeout: float = 3.0) -> None:
        parts = urlsplit(api_origin)
        self._origin = api_origin.rstrip("/")
        self._host = parts.hostname or "127.0.0.1"
        self._api_port = parts.port or 80
        self._next_port = next_port
        self._timeout = timeout

    def health(self) -> tuple[bool, str | None]:
        status, body = _http("GET", f"{self._origin}/api/health", timeout=self._timeout)
        boot_id = body.get("boot_id")
        if (
            status in (200, 503)
            and body.get("status") in ("ok", "degraded")
            and isinstance(boot_id, str)
            and boot_id
        ):
            return True, boot_id
        return False, None

    def listening(self) -> bool:
        ports = [self._api_port, *([self._next_port] if self._next_port else [])]
        return any(port_is_open(self._host, port) for port in ports)

    def web_ready(self) -> bool:
        return not self._next_port or port_is_open(self._host, self._next_port)


class Starter(Protocol):
    def state(self) -> tuple[str | None, str | None]: ...

    def start(self) -> tuple[bool, str | None]: ...


class GatewayStarter:
    """85 の Supervisor runtime。GET は読取だけ、POST は停止中だけ起動する。"""

    def __init__(self, runtime_url: str, *, timeout: float = 10.0, state_timeout: float = 6.0) -> None:
        self._url = runtime_url
        self._timeout = timeout
        self._state_timeout = min(timeout, state_timeout)

    @staticmethod
    def _interpret(status: int, body: Mapping[str, object]) -> tuple[str | None, str | None]:
        state = body.get("state")
        if state in ("ready", "starting", "stopped"):
            return str(state), None
        if state == "failed":
            return "failed", str(body.get("error_code") or "startup_failed")[:64]
        if status == 0:
            return None, "gateway_unreachable"
        return None, str(body.get("error_code") or f"gateway_http_{status}")[:64]

    def state(self) -> tuple[str | None, str | None]:
        state, code = self._interpret(*_http("GET", self._url, timeout=self._state_timeout))
        return (state, code) if state else (None, None)

    def start(self) -> tuple[bool, str | None]:
        state, code = self._interpret(
            *_http(
                "POST",
                self._url,
                body=b"",
                headers={"Content-Length": "0"},
                timeout=self._timeout,
            )
        )
        if state in ("ready", "starting"):
            return True, None
        return False, code or "start_rejected"


class CommandStarter:
    """Gateway を使わない環境向け。設定した固定コマンドだけを起動する。"""

    def __init__(self, command: tuple[str, ...], cwd: str, log_path: Path) -> None:
        self._command = command
        self._cwd = cwd or None
        self._log_path = log_path
        self._process: subprocess.Popen | None = None

    def state(self) -> tuple[str | None, str | None]:
        process = self._process
        if process is None:
            return None, None
        code = process.poll()
        if code is None or code == 0:
            return None, None
        return "failed", "start_failed"

    def start(self) -> tuple[bool, str | None]:
        if self._process is not None and self._process.poll() is None:
            return False, "previous_instance_exiting"
        creation = 0
        if os.name == "nt":
            creation = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._log_path.open("ab") as output:
                self._process = subprocess.Popen(
                    list(self._command),
                    cwd=self._cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    creationflags=creation,
                    start_new_session=os.name != "nt",
                )
        except (OSError, ValueError):
            logger.exception("AoiTalk の起動コマンドを実行できませんでした")
            self._process = None
            return False, "start_command_failed"
        return True, None


class LocalStopper:
    """稼働中の AoiTalk へ、署名した正常終了の依頼を送る。"""

    def __init__(self, api_origin: str, key: Callable[[], str | None], *, timeout: float = 20.0) -> None:
        self._url = api_origin.rstrip("/") + LOCAL_STOP_PATH
        self._key = key
        self._timeout = timeout

    def stop(self, boot_id: str, operation_id: str) -> tuple[int, dict]:
        key = self._key()
        if not key:
            return 401, {}
        body = json.dumps(
            {"expected_boot_id": boot_id, "operation_id": operation_id},
            separators=(",", ":"),
        ).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            **protocol.sign_request(key, "POST", LOCAL_STOP_PATH, body),
        }
        return _http("POST", self._url, body=body, headers=headers, timeout=self._timeout)


@dataclass(frozen=True)
class _Operation:
    kind: str
    started: float
    boot_id: str | None = None


class PowerController:
    def __init__(
        self,
        probe,
        starter: Starter,
        stopper,
        *,
        start_timeout: float = 200.0,
        stop_timeout: float = 120.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._probe = probe
        self._starter = starter
        self._stopper = stopper
        self._start_timeout = start_timeout
        self._stop_timeout = stop_timeout
        self._clock = clock
        # 起動・停止の判断と依頼を直列にし、重複起動を作らない。
        self._lock = threading.Lock()
        self._operation: _Operation | None = None
        self._last_error: str | None = None

    @staticmethod
    def _view(state: str, *, boot_id: str | None = None, error: str | None = None, **extra) -> dict:
        return {
            "protocol": protocol.PROTOCOL_VERSION,
            "state": state,
            "boot_id": boot_id,
            "error": error,
            **extra,
        }

    def _fail(self, code: str) -> dict:
        self._operation = None
        self._last_error = code
        return self._view(ERROR, error=code)

    def _observe(self) -> dict:
        # 何も待ち受けていなければ health を呼ばない。Windows では閉じたポートへの
        # 接続が数秒かかり、停止中の状態確認が遅くなる。
        listening = self._probe.listening()
        healthy, boot_id = self._probe.health() if listening else (False, None)
        operation = self._operation
        if operation is not None and operation.kind == "stop":
            if healthy and boot_id != operation.boot_id:
                self._operation = None  # 停止後に別の経路で起動し直された
            elif not listening:
                self._operation = None
                self._last_error = None
                return self._view(STOPPED)
            elif self._clock() - operation.started > self._stop_timeout:
                return self._fail("stop_timeout")
            else:
                return self._view(STOPPING, boot_id=operation.boot_id)
        elif operation is not None:
            if healthy and self._probe.web_ready():
                self._operation = None
                self._last_error = None
                return self._view(RUNNING, boot_id=boot_id)
            state, code = self._starter.state()
            if state == "failed":
                return self._fail(code or "startup_failed")
            if self._clock() - operation.started > self._start_timeout:
                return self._fail("start_timeout")
            return self._view(STARTING)
        if healthy:
            self._last_error = None
            return self._view(RUNNING, boot_id=boot_id)
        state, code = self._starter.state()
        if state == "starting":
            return self._view(STARTING)
        # 終了途中の片肺状態を Gateway が port_conflict として覚え続けることがある。
        # 何も待ち受けていなければ停止している（次の起動で Gateway が再確認する）。
        if state == "failed" and not (code == "port_conflict" and not listening):
            return self._view(ERROR, error=code or "startup_failed")
        if listening:
            return self._view(ERROR, error="unresponsive")
        return self._view(STOPPED, error=self._last_error)

    def status(self) -> tuple[int, dict]:
        with self._lock:
            return 200, self._observe()

    def start(self) -> tuple[int, dict]:
        with self._lock:
            current = self._observe()
            state = current["state"]
            if state == RUNNING:
                return 200, {**current, "changed": False}
            if state == STARTING:
                return 202, {**current, "changed": False}
            if state == STOPPING:
                return 409, {**current, "error": "stop_in_progress"}
            if self._probe.listening():
                # 応答しないプロセスが残っている。2 つ目は起動しない。
                return 409, {**current, "state": ERROR, "error": "port_in_use"}
            accepted, code = self._starter.start()
            if not accepted:
                return 503, self._fail(code or "start_rejected")
            self._operation = _Operation("start", self._clock())
            self._last_error = None
            logger.info("AoiTalk の起動を依頼しました")
            return 202, self._view(STARTING, changed=True)

    def stop(self) -> tuple[int, dict]:
        with self._lock:
            current = self._observe()
            state = current["state"]
            if state == STOPPED:
                return 200, {**current, "changed": False}
            if state == STOPPING:
                return 202, {**current, "changed": False}
            if state == STARTING:
                return 409, {**current, "error": "start_in_progress"}
            if state == ERROR:
                if not self._probe.listening():
                    return 200, self._view(STOPPED, changed=False)
                return 409, {**current, "error": current.get("error") or "unresponsive"}
            boot_id = current["boot_id"]
            status, body = self._stopper.stop(boot_id, f"power-stop-{uuid.uuid4().hex}")
            if status in (200, 202) and body.get("success") is True:
                self._operation = _Operation("stop", self._clock(), boot_id)
                self._last_error = None
                logger.info("AoiTalk の正常終了を受け付けました")
                return 202, self._view(STOPPING, boot_id=boot_id, changed=True)
            reason = str(body.get("error") or "")[:64]
            if status == 409:
                reasons = body.get("busy_reasons")
                return 409, self._view(
                    RUNNING,
                    boot_id=boot_id,
                    error=reason or "stop_rejected",
                    busy_reasons=[str(item)[:64] for item in reasons][:16]
                    if isinstance(reasons, list)
                    else [],
                )
            if status == 503:
                return 503, self._view(RUNNING, boot_id=boot_id, error=reason or "shutdown_unavailable")
            if status in (401, 403, 404):
                return 502, self._view(RUNNING, boot_id=boot_id, error="stop_not_authorized")
            return 502, self._view(RUNNING, boot_id=boot_id, error="stop_unconfirmed")


def build_controller(settings: PowerSettings, *, log_directory: Path | None = None) -> PowerController:
    if settings.start_mode == "command":
        starter: Starter = CommandStarter(
            settings.start_command,
            settings.start_cwd,
            (log_directory or settings.directory) / "power_start.log",
        )
    else:
        starter = GatewayStarter(settings.gateway_runtime_url)
    return PowerController(
        AoiTalkProbe(settings.api_origin, settings.next_port),
        starter,
        LocalStopper(settings.api_origin, lambda: protocol.read_pairing_key(settings.key_path)),
        start_timeout=settings.start_timeout_seconds,
        stop_timeout=settings.stop_timeout_seconds,
    )
