"""AoiTalk の電源エージェント（宅内 LAN からの状態確認・起動・停止）。

    venv\\Scripts\\python.exe scripts\\aoitalk_power_agent.py            # 常駐して待ち受ける
    venv\\Scripts\\python.exe scripts\\aoitalk_power_agent.py --configure # 有効化して鍵を用意する
    venv\\Scripts\\python.exe scripts\\aoitalk_power_agent.py --disable   # 無効化する
    venv\\Scripts\\python.exe scripts\\aoitalk_power_agent.py --check     # 設定と本体の状態を表示する

通常は scripts\\Register-AoiTalkPowerAgent.ps1 でログオン時の常駐を登録する。
AoiTalk 本体とは別のプロセスで、本体が停止中でも応答する。鍵は表示しない。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.runtime_paths import HOME_ROOT

from src.power_control import protocol  # noqa: E402
from src.power_control.controller import build_controller, port_is_open  # noqa: E402
from src.power_control.server import PowerAgentServer  # noqa: E402
from src.power_control.settings import (  # noqa: E402
    PowerSettings,
    PowerSettingsError,
    load_settings,
    power_directory,
    update_settings,
)

logger = logging.getLogger("aoitalk.power_agent")


def _configure_logging(log_directory: Path) -> None:
    handlers: list[logging.Handler] = []
    try:
        log_directory.mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(
                log_directory / "power_agent.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
            )
        )
    except OSError:
        pass
    # pythonw には stderr が無い。
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers or None
    )


def _describe(settings: PowerSettings) -> dict:
    host = settings.resolved_lan_host()
    return {
        "enabled": settings.enabled,
        "config": str(settings.config_path),
        "lan_url": settings.lan_url(),
        "start_mode": settings.start_mode,
        "paired_key": protocol.read_pairing_key(settings.key_path) is not None,
        "agent_listening": bool(host) and port_is_open(host, settings.lan_port),
    }


def serve(settings: PowerSettings, log_directory: Path) -> int:
    if not settings.enabled:
        logger.error("電源エージェントは無効です（--configure で有効化）: %s", settings.config_path)
        return 2
    host = settings.resolved_lan_host()
    if not host:
        logger.error("宅内 LAN の IP アドレスを特定できません。lan_host を設定してください")
        return 3
    protocol.ensure_pairing_key(settings.key_path)
    controller = build_controller(settings, log_directory=log_directory)
    try:
        server = PowerAgentServer(
            (host, settings.lan_port),
            controller,
            lambda: protocol.read_pairing_key(settings.key_path),
        )
    except OSError as exc:
        logger.error("%s:%s で待ち受けられません: %s", host, settings.lan_port, exc)
        return 4
    logger.info("電源エージェントを開始しました: %s", settings.lan_url())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--configure", action="store_true", help="有効化して鍵を用意する")
    action.add_argument("--disable", action="store_true", help="無効化する")
    action.add_argument("--check", action="store_true", help="設定と本体の状態を表示する")
    parser.add_argument("--config-dir", type=Path, help="設定と鍵の保存先（既定は data/power_control）")
    parser.add_argument("--log-dir", type=Path, default=HOME_ROOT / "logs", help="ログの保存先")
    parser.add_argument("--lan-host", help="待ち受ける宅内 IP（--configure。空文字は自動判定）")
    parser.add_argument("--port", type=int, help="待ち受けポート（--configure）")
    args = parser.parse_args(argv)

    if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    directory = args.config_dir.resolve() if args.config_dir else power_directory()
    resident = not (args.configure or args.disable or args.check)
    if resident:
        _configure_logging(args.log_dir)
    try:
        if args.configure or args.disable:
            changes: dict[str, object] = {"enabled": not args.disable}
            if args.lan_host is not None:
                changes["lan_host"] = args.lan_host.strip()
            if args.port is not None:
                changes["lan_port"] = args.port
            settings = update_settings(directory, changes)
            if settings.enabled:
                protocol.ensure_pairing_key(settings.key_path)
            print(json.dumps(_describe(settings), ensure_ascii=False))
            return 0
        settings = load_settings(directory)
        if args.check:
            summary = _describe(settings)
            summary["server"] = build_controller(settings, log_directory=args.log_dir).status()[1]
            print(json.dumps(summary, ensure_ascii=False))
            return 0
    except PowerSettingsError as exc:
        if resident:
            logger.error("%s", exc)
        else:
            print(str(exc), file=sys.stderr)
        return 2
    return serve(settings, args.log_dir)


if __name__ == "__main__":
    raise SystemExit(main())
