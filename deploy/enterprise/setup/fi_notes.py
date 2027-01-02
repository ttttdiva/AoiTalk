"""会社側の作業メモ。人が書く欄は残し、環境と各段階の結果だけを自動で書き直す。"""

from __future__ import annotations

import json
import re
import time
import urllib.parse

import fi_checks
from fi_common import Context, SetupError, human, redact, sha256_file, write_text

NOTES_NAME = "field-notes.md"
RUNS_NAME = "runs.jsonl"
BEGIN, END = "<!-- auto:begin -->", "<!-- auto:end -->"
_HOST_KEY_RE = re.compile(
    r"_(PUBLIC_HOST|AD_(?:SERVERS|SRV_RECORD|ALLOWED_DNS_SUFFIXES|BASE_DN|DOMAIN|AUTHORITY|BIND_TEMPLATE))$")
_GENERIC_WORDS = frozenset("ldap ldaps _ldap _tcp dc ou cn uid username user users com net org co jp local lan".split())
_IPV4_RE = re.compile(r"(?<![\d.])(?!127\.0\.0\.1(?!\d))\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")


def record_run(context: Context, command: str, code: int, seconds: float) -> None:
    """1回の実行を1行で残す。手順を何度やり直したかも後で分かる。"""
    path = context.work_path(RUNS_NAME)
    if not path.parent.is_dir():
        return
    row = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "command": command, "exit": code, "seconds": round(seconds, 1)}
    with open(path, "a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def _optional(context: Context, name: str) -> dict:
    if not context.exists(name):
        return {}
    try:
        return context.load(name)
    except SetupError:
        return {}


def _runs(context: Context) -> list[dict]:
    path = context.work_path(RUNS_NAME)
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:  # 書きかけの行。ほかの記録は使える。
            continue
    return rows


def _hosts(plan: dict, report: dict) -> list[str]:
    """メモに残さない会社の名前。公開 URL と、環境設定のホスト・AD の値から集める。"""
    found = {urllib.parse.urlsplit(plan.get("public_url", "")).hostname or ""}
    for values in (plan.get("env") or {}, report.get("environment") or {}):
        for key, value in values.items():
            match = _HOST_KEY_RE.search(key)
            if not match:
                continue
            words = re.findall(r"[\w.-]+", value)  # URL・user@domain・DOMAIN\\user・DC=... のどの形でも名前だけを拾う
            found.update(word.strip(".") for word in words if "." in word)
            if match[1] != "PUBLIC_HOST":
                found.update(word for word in words if word.casefold() not in _GENERIC_WORDS and not word.isdigit())
            found.add(".".join(re.findall(r"(?i)\bDC=([^,\s]+)", value)))
    return sorted((name for name in found if len(name) >= 2 and name not in ("localhost", "127.0.0.1")),
                  key=len, reverse=True)


def _neutral(text: str, hosts: list[str]) -> str:
    text = redact(text)
    for host in hosts:
        text = re.sub(rf"(?i)(?<![A-Za-z0-9]){re.escape(host)}(?![A-Za-z0-9])", "<会社のホスト>", text)
    return _IPV4_RE.sub("<IP>", text)


def _cell(text) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def render_auto(context: Context) -> str:
    report, verify, plan, journal, checks = (
        _optional(context, name) for name in ("inspect.json", "verify.json", "plan.json", "journal.json", "checks.json"))
    lines = [f"更新: {time.strftime('%Y-%m-%d %H:%M')}", ""]

    lines += ["### 版と環境", "", f"- 新しい版: {verify.get('commit') or '未検証'}",
              f"- 旧版: {(report.get('release') or {}).get('commit') or 'なし / 不明'}"]
    if report:
        docker = report["docker"]
        router = report["router"]
        lines += [
            f"- OS: {report['os']} {report['machine']} / Python {report['python']}",
            f"- Docker: {docker.get('engine') or '応答なし'} / Compose {docker.get('compose') or 'なし'}",
            f"- router: {'応答あり' if router['reachable'] else '応答なし: ' + router.get('error', '')}"
            f" / モデル {', '.join(router['models']) or 'なし'}",
            f"- モデル置き場: {len(report['model_files'])} ファイル、"
            f"{human(sum(item['size'] for item in report['model_files']))}",
            f"- 旧コンテナ: {len(report['containers'])} 件(動作中 {sum(item['running'] for item in report['containers'])} 件)",
        ]
        lines += [f"- {name}: {human(root['bytes']) if root['exists'] else 'なし'}" for name, root in report["roots"].items()]
    else:
        lines.append("- inspect は未実施")

    lines += ["", "### 実行したコマンド", "", "| 時刻 | コマンド | exit | 秒 |", "| --- | --- | --- | --- |"]
    lines += [f"| {row.get('at', '')} | {_cell(row.get('command', ''))} | {row.get('exit', '')} | {row.get('seconds', '')} |"
              for row in _runs(context)]

    failed = [row for row in verify.get("checks", []) if not row["ok"]]
    lines += ["", "### 検証(verify)", "", f"- 結果: {verify.get('status') or '記録なし'}"]
    lines += [f"- NG {row['id']}: {_cell(row['detail'])}" for row in failed]

    lines += ["", "### 実行(execute)", "", f"- 計画 ID: {plan.get('plan_id') or 'なし'}",
              f"- 状態: {journal.get('state') or '未実施'}"]
    if journal:
        lines += [f"- 終わった段階: {', '.join(journal['done']) or 'なし'}", f"- 止まった段階: {journal.get('failed_step') or 'なし'}"]

    auto, manual = checks.get("auto") or {}, checks.get("manual") or {}
    lines += ["", "### 画面確認", "", f"- 自動確認: {auto.get('status') or '未実施'}"]
    lines += [f"- 自動確認 NG {row['id']}: {row['detail']}" for row in auto.get("rows", []) if not row["ok"]]
    lines += [f"- {identifier}: {row['result']}({_cell(row['note'])})" for identifier, row in sorted(manual.items())]

    unseen = [item["id"] + ("" if item["required"] else "(任意)") for item in fi_checks.load_checklist(context)
              if item["id"] not in manual]
    lines.append(f"- 未確認の項目: {', '.join(unseen) or 'なし'}")

    lines += ["", "### 診断ファイル", ""]
    folder = context.work_path("diagnostics")
    files = sorted(folder.glob("failure-*.json")) if folder.is_dir() else []
    for path in files:
        try:
            detail = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            detail = {}
        lines.append(f"- {path.name}(sha256 {sha256_file(path)[:16]}): {detail.get('command', '')} / "
                     f"{detail.get('step') or '段階不明'} / {_cell(detail.get('error', ''))[:400]}")
    if not files:
        lines.append("- なし")
    return _neutral("\n".join(lines), _hosts(plan, report))


def update_notes(context: Context) -> str:
    """作業場所のメモを作る。既にあれば、自動記録の欄だけを書き直す。"""
    path = context.work_path(NOTES_NAME)
    source = path if path.is_file() else context.setup_dir / "FIELD_NOTES.template.md"
    text = source.read_text(encoding="utf-8")
    if text.count(BEGIN) != 1 or text.count(END) != 1 or text.index(BEGIN) > text.index(END):
        raise SetupError(f"メモの自動記録の目印({BEGIN} と {END})が崩れています: {path}", step="notes",
                         hint="目印を1組だけに直す。書いた内容は消していません")
    head, rest = text.split(BEGIN, 1)
    write_text(path, f"{head}{BEGIN}\n{render_auto(context)}\n{END}{rest.split(END, 1)[1]}")
    return f"{context.work}/{NOTES_NAME}"
