"""電源制御の設定。

保存先は data root（``AOITALK_DATA_DIR``、既定は ``data/``）の
``power_control/``。電源エージェントと AoiTalk 本体が同じ設定と鍵を読む。
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from src.runtime_paths import HOME_ROOT

DIRECTORY_ENV = "AOITALK_POWER_DIR"
DATA_DIRECTORY_ENV = "AOITALK_DATA_DIR"
CONFIG_NAME = "config.json"
KEY_NAME = "pairing-key"
DEFAULT_LAN_PORT = 6197
DEFAULT_API_ORIGIN = "http://127.0.0.1:3000"
DEFAULT_NEXT_PORT = 3002
# 85_CaddyGateway のローカル専用 listener。scripts/restart_aoitalk.py と同じ
# 正規の起動経路で、AoiTalk の起動は Supervisor が単一実行にする。
DEFAULT_GATEWAY_RUNTIME_URL = "http://127.0.0.1:6044/at/.gateway/mobile/runtime"
START_MODES = ("gateway", "command")

_LAN_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "127.0.0.0/8",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)


class PowerSettingsError(ValueError):
    """設定ファイルが不正。"""


def is_lan_address(value: str) -> bool:
    """宅内（プライベート・リンクローカル・loopback）の IP リテラルか。"""
    try:
        address = ipaddress.ip_address(str(value).split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return any(address in network for network in _LAN_NETWORKS)


def detect_lan_address() -> str | None:
    """既定の経路を持つインターフェースの IPv4 を返す（通信は発生しない）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            value = probe.getsockname()[0]
        except OSError:
            return None
    if value.startswith("127.") or not is_lan_address(value):
        return None
    return value


def power_directory(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    explicit = str(env.get(DIRECTORY_ENV, "") or "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    data_root = str(env.get(DATA_DIRECTORY_ENV, "") or "").strip()
    if data_root:
        return Path(data_root).expanduser().resolve() / "power_control"
    return HOME_ROOT / "data" / "power_control"


@dataclass(frozen=True)
class PowerSettings:
    directory: Path
    enabled: bool = False
    lan_host: str = ""
    lan_port: int = DEFAULT_LAN_PORT
    api_origin: str = DEFAULT_API_ORIGIN
    next_port: int = DEFAULT_NEXT_PORT
    start_mode: str = "gateway"
    gateway_runtime_url: str = DEFAULT_GATEWAY_RUNTIME_URL
    start_command: tuple[str, ...] = ()
    start_cwd: str = ""
    start_timeout_seconds: float = 200.0
    stop_timeout_seconds: float = 120.0

    @property
    def key_path(self) -> Path:
        return self.directory / KEY_NAME

    @property
    def config_path(self) -> Path:
        return self.directory / CONFIG_NAME

    def resolved_lan_host(self) -> str | None:
        return self.lan_host or detect_lan_address()

    def lan_url(self) -> str | None:
        host = self.resolved_lan_host()
        if not host:
            return None
        authority = f"[{host}]" if ":" in host else host
        return f"http://{authority}:{self.lan_port}"


def _loopback_url(value: object, field: str) -> str:
    text = str(value or "").strip().rstrip("/")
    parts = urlsplit(text)
    if (
        parts.scheme != "http"
        or parts.hostname not in ("127.0.0.1", "localhost", "::1")
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise PowerSettingsError(f"{field} は loopback の http URL にしてください")
    return text


def _port(value: object, field: str, *, allow_zero: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PowerSettingsError(f"{field} は整数にしてください")
    if value == 0 and allow_zero:
        return 0
    if not 1 <= value <= 65535:
        raise PowerSettingsError(f"{field} が範囲外です")
    return value


def _seconds(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value <= 1800:
        raise PowerSettingsError(f"{field} は 1〜1800 秒にしてください")
    return float(value)


def parse_settings(directory: Path, raw: Mapping[str, object]) -> PowerSettings:
    defaults = PowerSettings(directory=directory)
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise PowerSettingsError("enabled は true / false にしてください")
    lan_host = str(raw.get("lan_host", "") or "").strip()
    if lan_host and not is_lan_address(lan_host):
        raise PowerSettingsError("lan_host は宅内の IP アドレスにしてください")
    start_mode = str(raw.get("start_mode", defaults.start_mode) or "").strip()
    if start_mode not in START_MODES:
        raise PowerSettingsError("start_mode は gateway か command にしてください")
    command = raw.get("start_command", [])
    if not isinstance(command, list) or any(not isinstance(item, str) or not item for item in command):
        raise PowerSettingsError("start_command は文字列の配列にしてください")
    if start_mode == "command" and not command:
        raise PowerSettingsError("start_mode が command の場合は start_command が必要です")
    return PowerSettings(
        directory=directory,
        enabled=enabled,
        lan_host=lan_host,
        lan_port=_port(raw.get("lan_port", defaults.lan_port), "lan_port"),
        api_origin=_loopback_url(raw.get("api_origin", defaults.api_origin), "api_origin"),
        next_port=_port(raw.get("next_port", defaults.next_port), "next_port", allow_zero=True),
        start_mode=start_mode,
        gateway_runtime_url=_loopback_url(
            raw.get("gateway_runtime_url", defaults.gateway_runtime_url), "gateway_runtime_url"
        ),
        start_command=tuple(command),
        start_cwd=str(raw.get("start_cwd", "") or "").strip(),
        start_timeout_seconds=_seconds(
            raw.get("start_timeout_seconds", defaults.start_timeout_seconds), "start_timeout_seconds"
        ),
        stop_timeout_seconds=_seconds(
            raw.get("stop_timeout_seconds", defaults.stop_timeout_seconds), "stop_timeout_seconds"
        ),
    )


def read_raw_settings(directory: Path) -> dict[str, object]:
    path = directory / CONFIG_NAME
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise PowerSettingsError("電源制御の設定を読めません") from exc
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PowerSettingsError("電源制御の設定が JSON ではありません") from exc
    if not isinstance(value, dict):
        raise PowerSettingsError("電源制御の設定はオブジェクトにしてください")
    return value


def load_settings(directory: Path | None = None) -> PowerSettings:
    target = directory or power_directory()
    return parse_settings(target, read_raw_settings(target))


def update_settings(directory: Path, changes: Mapping[str, object]) -> PowerSettings:
    """既存の項目を保ったまま設定を保存する。不正な値は書き込まない。"""
    merged = {**read_raw_settings(directory), **changes}
    settings = parse_settings(directory, merged)
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / f".{CONFIG_NAME}.{os.getpid()}"
    temporary.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, directory / CONFIG_NAME)
    return settings
