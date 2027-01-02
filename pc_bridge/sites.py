"""PC ブリッジが個別に扱う外部サイトの登録。

何も登録が無ければ、専用タブの自動オープンも個別の読取コマンドも無い。
"""
from __future__ import annotations

#: 切断後の再接続や画面の操作で、専用タブを開いてよい origin。
AUTO_OPEN_ORIGINS: frozenset[str] = frozenset()
#: ``(コマンド,)`` の形の、サイト個別の読取コマンドと、それに要る helper の能力名。
READ_COMMAND_CAPABILITIES: dict[str, str] = {}
#: Bridge の一般ブラウザ操作へ足すコマンド。
BROWSER_COMMANDS: frozenset[str] = frozenset()
#: helper の失敗コードから Bridge の失敗コードへ。
FAILURE_CODES: dict[str, str] = {}

# edition:personal begin crowdworks
AUTO_OPEN_ORIGINS = frozenset({"https://crowdworks.jp", "https://www.crowdworks.jp"})
READ_COMMAND_CAPABILITIES = {"crowdworks-inspect": "crowdworks-inspection-v1"}
BROWSER_COMMANDS = frozenset({"crowdworks_inspect"})
FAILURE_CODES = {
    "CROWDWORKS_SCOPE_UNSUPPORTED": "crowdworks_scope_unsupported",
    "CROWDWORKS_SCOPE_OVERFLOW": "crowdworks_scope_overflow",
    "CROWDWORKS_INSPECTION_UNAVAILABLE": "crowdworks_inspection_unavailable",
}
# edition:personal end crowdworks

READ_COMMANDS = frozenset((name,) for name in READ_COMMAND_CAPABILITIES)
OPEN_TARGET_URLS = frozenset(f"{origin}/" for origin in AUTO_OPEN_ORIGINS)
