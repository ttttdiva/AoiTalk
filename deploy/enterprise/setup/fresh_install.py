#!/usr/bin/env python3
"""会社サーバーを、まっさらな状態から新規構築する。手順は START_HERE.md のとおり。

    inspect → verify → plan → execute → screens / record → finalize
    失敗したら restore。どの段階も、失敗すると診断ファイルを書いて止まる。
    notes は、持ち主へ返す作業メモを作る。

検査を飛ばす指定や、依存を別の場所から集める指定はない。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

SETUP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SETUP_DIR))  # -I で起動しても同じ場所の部品を読めるようにする
sys.dont_write_bytecode = True      # 検証済みの一式に余分なファイルを作らない

import fi_apply  # noqa: E402
import fi_checks  # noqa: E402
import fi_notes  # noqa: E402
from fi_common import (  # noqa: E402
    CONFIG_ROOT, DATA_ROOT, INSTALL_ROOT, WORK_ROOT, Context, Layout, Runner, SetupError,
    human, require_narrow, sha256_file, within, write_diagnosis,
)
from fi_host import inspect_host, router_request  # noqa: E402
from fi_plan import build_plan, load_models, load_site, verify_release  # noqa: E402

HF_BASE = "https://huggingface.co"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    parser.add_argument("--work", default=WORK_ROOT, help="計画・記録・診断を置く場所")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, help_text: str, *, site: bool = False, confirm: bool = False):
        sub = commands.add_parser(name, help=help_text, allow_abbrev=False)
        if site:
            sub.add_argument("--site", required=True, help="site.json")
        if confirm:
            sub.add_argument("--confirm", required=True, help="plan.md に書かれた計画 ID")
        return sub

    fetch = add("fetch-models", "インターネットにつながる PC で、固定版のモデルを取得して検査する")
    fetch.add_argument("--out", required=True)
    fetch.add_argument("--only", action="append", default=[], help="取得するモデル ID(省略時は required と --candidate)")
    fetch.add_argument("--candidate", action="append", default=[], help="主モデル候補の ID")
    add("inspect", "現状確認(何も変えない)", site=True)
    verify = add("verify", "配布物・モデル・サーバーの前提を検査する(何も変えない)", site=True)
    verify.add_argument("--release", required=True, help="handoff と companion の ZIP があるフォルダ")
    verify.add_argument("--trusted-sha256", required=True, help="持ち主から別経路で受け取った handoff の SHA-256")
    verify.add_argument("--model-source", help="持ち込んだモデルのフォルダ")
    add("plan", "消すもの・残すもの・入れるものを表示する(何も変えない)", site=True)
    add("execute", "計画を実行する", site=True, confirm=True)
    screens = add("screens", "画面と旧 URL の自動確認")
    screens.add_argument("--url", required=True)
    screens.add_argument("--login-file", required=True, help='{"username":..,"password":..} を書いた mode 0600 のファイル')
    screens.add_argument("--cafile", help="サーバー証明書の CA(省略時は同梱 Caddy の CA)")
    screens.add_argument("--also-old-openapi", help="追加で 404 を確かめる旧 OpenAPI")
    screens.add_argument("--also-old-public", help="追加で 404 を確かめる旧静的ファイルのフォルダ")
    record = add("record", "人が確かめた結果を1件記録する")
    record.add_argument("--item", required=True)
    record.add_argument("--result", required=True)
    record.add_argument("--note", required=True)
    record.add_argument("--by", required=True)
    add("checklist", "画面確認の一覧を表示する")
    add("finalize", "画面確認の合格後に、退避した旧環境と古い部品を削除する", confirm=True)
    add("restore", "失敗時に旧環境へ戻す", confirm=True)
    add("status", "どこまで進んだかを表示する")
    add("notes", "持ち主へ返す作業メモを作り、自動記録の欄を書き直す")
    return parser


def download(url: str, target: Path, size: int, opener=urllib.request.urlopen) -> None:
    partial = target.with_name(target.name + ".partial")
    offset = partial.stat().st_size if partial.exists() else 0
    if offset > size:
        partial.unlink()
        offset = 0
    request = urllib.request.Request(url, headers={"Range": f"bytes={offset}-"} if offset else {})
    if offset < size:
        with opener(request, timeout=120) as response, open(partial, "ab" if offset and response.status == 206 else "wb") as out:
            while chunk := response.read(8 * 1024 * 1024):
                out.write(chunk)
    os.replace(partial, target)


def fetch_models(context: Context, out: str, only: list, candidates: list, opener=urllib.request.urlopen) -> int:
    models = load_models(SETUP_DIR)
    for identifier in [*only, *candidates]:
        if identifier not in models:
            raise SetupError(f"models.json にないモデルです: {identifier}", step="fetch-models")
    wanted = only or [key for key, model in models.items() if model["role"] == "required"] + candidates
    for identifier in wanted:
        model = models[identifier]
        for file in model["files"]:
            target = Path(out) / identifier / file["name"]
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file() and target.stat().st_size == file["size"] and sha256_file(target) == file["sha256"]:
                context.say(f"取得済み: {identifier}/{file['name']}")
                continue
            context.say(f"取得中: {identifier}/{file['name']} ({human(file['size'])})")
            download(f"{HF_BASE}/{model['repository']}/resolve/{model['revision']}/{file['path']}", target, file["size"], opener)
            if target.stat().st_size != file["size"] or sha256_file(target) != file["sha256"]:
                target.unlink()
                raise SetupError(f"SHA-256 が一致しません: {file['name']}。もう一度実行してください", step="fetch-models")
    context.say("すべて固定版と一致しました。")
    return 0


def prepare_work(context: Context) -> None:
    require_narrow(context.work, "--work")
    for root in (INSTALL_ROOT, CONFIG_ROOT, DATA_ROOT):
        if within(context.work, root) or within(root, context.work):
            raise SetupError("--work は構築対象の場所の外にしてください", step="work")
    folder = context.layout.real(context.work)
    if folder.is_symlink():
        raise SetupError("--work がシンボリックリンクです", step="work")
    folder.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(folder, 0o700)
    context.work_ready = True


def acquire_lock(context: Context):
    try:
        import fcntl
    except ImportError:  # 試験をする Windows
        return None
    handle = open(context.work_path("lock"), "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SetupError("別のセットアップが実行中です", step="lock") from None
    return handle


def dispatch(context: Context, arguments, hooks: dict) -> int:
    command = arguments.command
    say = context.say
    fetch = hooks.get("fetch", router_request)
    if command == "inspect":
        site = load_site(context, arguments.site)
        report = inspect_host(context, site, fetch)
        context.save("inspect.json", report)
        say(json.dumps({key: report[key] for key in ("os", "machine", "docker", "release", "router")}, ensure_ascii=False, indent=2))
        say(f"コンテナ {len(report['containers'])} 件 / モデル置き場のファイル {len(report['model_files'])} 件")
        for name, root in report["roots"].items():
            say(f"{name}: {root['path']} {'あり ' + human(root['bytes']) if root['exists'] else 'なし'}")
        say(f"詳細: {context.work}/inspect.json")
        say("次: verify")
        return 0
    if command == "verify":
        site = load_site(context, arguments.site)
        result = verify_release(context, site, arguments.release, arguments.trusted_sha256, arguments.model_source)
        context.save("verify.json", result)
        for row in result["checks"]:
            say(f"[{'OK' if row['ok'] else 'NG'}] {row['id']}: {row['detail']}")
        if result["status"] != "pass":
            raise SetupError("検査が不合格です。何も変更していません", step="verify",
                             hint=" / ".join(row["id"] for row in result["checks"] if not row["ok"]))
        say("次: plan")
        return 0
    if command == "plan":
        site = load_site(context, arguments.site)
        if context.exists("journal.json") and context.load("journal.json")["state"] not in ("RESTORED", "FINALIZED"):
            raise SetupError("実行中の記録があります。status を確認し、execute の再実行か restore をしてください", step="plan")
        archive_journal(context)
        plan = build_plan(context, site, fetch)
        say(context.work_path("plan.md").read_text(encoding="utf-8"))
        say(f"計画 ID: {plan['plan_id']}")
        return 0
    if command == "execute":
        site = load_site(context, arguments.site)
        fi_apply.execute(context, site, arguments.confirm, load_models(SETUP_DIR),
                         runtime_factory=hooks.get("runtime_factory", fi_apply.production_runtime),
                         fetch=fetch, sleep=hooks.get("sleep", time.sleep))
        say("構築と機械検査が終わりました。次: screens と checklist(画面確認)。合格するまで旧環境は残っています。")
        return 0
    if command == "screens":
        result = fi_checks.run_screens(context, arguments.url, arguments.login_file, arguments.cafile,
                                       arguments.also_old_openapi, arguments.also_old_public,
                                       browser=hooks.get("browser", fi_checks.Browser))
        for row in result["rows"]:
            if not row["ok"]:
                say(f"[NG] {row['id']}: {row['detail']}")
        say(f"自動確認: {result['status']} (旧 API {result['removed_api']} 件、旧ファイル {result['removed_files']} 件)")
        if result["status"] != "pass":
            raise SetupError("画面の自動確認が不合格です", step="screens")
        return 0
    if command == "record":
        fi_checks.record_result(context, arguments.item, arguments.result, arguments.note, arguments.by)
        remaining = fi_checks.gate(context)
        say("記録しました。" + (f"残り: {', '.join(remaining)}" if remaining else "すべて合格です。次: finalize"))
        return 0
    if command == "finalize":
        journal = fi_apply.finalize(context, arguments.confirm, fi_checks.gate)
        say(f"完了しました。削除 {len(journal.get('removed', []))} 件、削除できなかったもの {journal.get('not_removed', [])}")
        return 0
    if command == "restore":
        journal = fi_apply.restore(context, arguments.confirm,
                                   runtime_factory=hooks.get("runtime_factory", fi_apply.production_runtime))
        if journal.get("kept_for_diagnosis"):
            say("調査用に残した新環境: " + ", ".join(journal["kept_for_diagnosis"]))
        return 0
    if command == "notes":
        say(f"作業メモ: {fi_notes.update_notes(context)}")
        say("自動記録の下の欄を書いてください。書いた内容は、もう一度実行しても残ります。")
        return 0
    say(json.dumps(fi_apply.status(context), ensure_ascii=False, indent=2))
    return 0


def archive_journal(context: Context) -> None:
    """戻した後や完了後にやり直す時は、前の記録を残して新しく始める。"""
    if not context.exists("journal.json"):
        return
    stamp = time.strftime("%Y%m%dT%H%M%S")
    for name in ("journal.json", "checks.json", "frozen-runtime.json"):
        if context.exists(name):
            os.replace(context.work_path(name), context.work_path(f"{stamp}-{name}"))


def main(argv=None, *, layout: Layout | None = None, runner: Runner | None = None, hooks: dict | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    hooks = hooks or {}
    context = Context(layout or Layout(), runner or Runner(), arguments.work, hooks.get("setup_dir", SETUP_DIR))
    if arguments.command == "fetch-models":  # 会社 PC で動く。診断もサーバー用の場所ではなく保存先へ書く。
        context.work, context.layout, context.work_ready = str(Path(arguments.out).resolve()), Layout(), True
    started = time.monotonic()
    code = run_command(context, arguments, hooks)
    if context.work_ready and arguments.command not in ("checklist", "notes", "status"):
        try:
            fi_notes.record_run(context, arguments.command, code, time.monotonic() - started)
        except OSError as error:
            context.say(f"実行の記録を書けません: {error}")
    return code


def run_command(context: Context, arguments, hooks: dict) -> int:
    try:
        if arguments.command == "fetch-models":
            return fetch_models(context, arguments.out, arguments.only, arguments.candidate,
                                hooks.get("opener", urllib.request.urlopen))
        if arguments.command == "checklist":
            context.say(fi_checks.render_checklist(context))
            return 0
        prepare_work(context)
        lock = acquire_lock(context)
        try:
            return dispatch(context, arguments, hooks)
        finally:
            if lock:
                lock.close()
    except SetupError as error:
        context.say(f"停止しました: {error}")
        if error.hint:
            context.say(f"  次の手がかり: {error.hint}")
        report_failure(context, arguments.command, error)
        return 1
    except KeyboardInterrupt:
        context.say("中断しました。status で状態を確認してください")
        return 130
    except Exception as error:  # 想定外も診断を残して止める
        context.say(f"停止しました(想定外): {type(error).__name__}: {error}")
        report_failure(context, arguments.command, error)
        return 2


def report_failure(context: Context, command: str, error: BaseException) -> None:
    if not context.work_ready:
        context.say("作業場所を使えないため、診断ファイルは書いていません。")
        return
    try:
        path = write_diagnosis(context, command, error)
    except (OSError, SetupError) as failure:
        context.say(f"診断ファイルを書けません: {failure}")
    else:
        context.say(f"診断ファイル: {path}")
        context.say("notes で作業メモに残し、持ち主へ伝えてください。手順にない操作で先へ進めないでください。")


if __name__ == "__main__":
    sys.exit(main())
