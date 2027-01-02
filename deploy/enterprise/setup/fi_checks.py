"""画面確認: 機械で確かめられる分の自動確認と、人が確かめた結果の記録。"""

from __future__ import annotations

import http.cookiejar
import json
import re
import ssl
import stat
import time
import urllib.error
import urllib.request
from pathlib import Path

from fi_common import DATA_ROOT, INSTALL_ROOT, Context, SetupError, read_json
from fi_host import openapi_routes, public_files, release_surface

DUMMY = "00000000-0000-0000-0000-000000000000"
RESULTS = ("pass", "fail")


def load_checklist(context: Context) -> list[dict]:
    document = read_json(context.setup_dir / "screen-checklist.json", what="screen-checklist.json")
    return document["items"]


def state(context: Context) -> dict:
    return context.load("checks.json") if context.exists("checks.json") else {"auto": None, "manual": {}}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Browser:
    """リダイレクトを追わず、状態コードと行き先だけを見る。証明書の検証は省かない。"""

    def __init__(self, base: str, cafile: str | None):
        self.base = base.rstrip("/")
        handlers = [NoRedirect(), urllib.request.ProxyHandler({}),
                    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())]
        if self.base.startswith("https:"):
            handlers.append(urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=cafile)))
        self.opener = urllib.request.build_opener(*handlers)

    def request(self, path: str, payload: dict | None = None) -> tuple[int, str]:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(self.base + path, data=data, method="GET" if data is None else "POST")
        if data is not None:
            request.add_header("Content-Type", "application/json")
            request.add_header("Origin", self.base)
        try:
            with self.opener.open(request, timeout=30) as response:
                return response.status, ""
        except urllib.error.HTTPError as error:
            return error.code, error.headers.get("Location", "")
        except urllib.error.URLError as error:
            raise SetupError(f"{self.base}{path} に接続できません: {error.reason}", step="screens",
                             hint="公開URL・証明書(--cafile)・コンテナの状態を確認する") from None


def read_login(context: Context, path: str) -> dict:
    file = Path(path)
    if context.layout.production and file.is_file() and stat.S_IMODE(file.stat().st_mode) & 0o077:
        raise SetupError("ログイン情報のファイルは mode 0600 にしてください", step="screens")
    values = read_json(file, what="ログイン情報ファイル")
    if set(values) != {"username", "password"}:
        raise SetupError("ログイン情報ファイルは username と password だけを書きます", step="screens")
    return values


def removed_urls(context: Context, extra_openapi: str | None, extra_public: str | None) -> tuple[list[str], list[str], bool]:
    """旧版にあって新版にない API と静的ファイル。3つ目は旧版の一覧が取れたか。"""
    old = context.load("old-surface.json") if context.exists("old-surface.json") else {"routes": [], "public": []}
    old_routes, old_public = set(old["routes"]), set(old["public"])
    if extra_openapi:
        old_routes |= set(openapi_routes(Path(extra_openapi)))
    if extra_public:
        old_public |= set(public_files(Path(extra_public)))
    new = release_surface(context.layout.real(f"{INSTALL_ROOT}/current/source"))
    if not new["routes"]:
        raise SetupError("新しい版の API 一覧がありません", step="screens")
    new_paths = {route.split(" ", 1)[1] for route in new["routes"]}
    routes = sorted({route.split(" ", 1)[1] for route in old_routes} - new_paths)
    public = sorted(old_public - set(new["public"]) - {"/index.html"})
    return routes, public, bool(old_routes)


def default_cafile(context: Context) -> str | None:
    path = context.layout.real(f"{DATA_ROOT}/caddy/data/caddy/pki/authorities/local/root.crt")
    return str(path) if path.is_file() else None


def run_screens(context: Context, url: str, login_file: str, cafile: str | None,
                extra_openapi: str | None = None, extra_public: str | None = None, browser=Browser) -> dict:
    plan = context.load("plan.json", "plan.json(先に構築を実行してください)")
    if url.rstrip("/") != plan["public_url"].rstrip("/"):
        raise SetupError("--url は site.json の public_url と同じにしてください", step="screens")
    client = browser(url, cafile or default_cafile(context))
    rows = []

    def add(identifier: str, ok: bool, detail: str) -> None:
        rows.append({"id": identifier, "ok": ok, "detail": detail})

    for path in ("/", "/login"):
        code, _ = client.request(path)
        add("page " + path, code == 200, f"HTTP {code}")
    code, _ = client.request("/api/auth/login", read_login(context, login_file))
    add("login", code == 200, f"HTTP {code}" + ("" if code == 200 else " (初回パスワード変更が済んでいるか確認)"))

    routes, public, had_old = removed_urls(context, extra_openapi, extra_public)
    add("old-surface", had_old or not plan["previous_commit"],
        "旧版の API 一覧と照合" if had_old else "旧版の API 一覧がありません")
    for route in routes if code == 200 else []:
        target = re.sub(r"\{[^}]*\}", DUMMY, route)
        status_code, _ = client.request(target)
        add("removed-api " + route, status_code == 404, f"HTTP {status_code}")
    for path in public:
        status_code, location = client.request(path)
        # 静的ファイルでないパスは画面側の "/#..." へ送られる。中身は返っていない。
        gone = status_code == 404 or (status_code in (301, 302, 303, 307, 308) and "/#" in location)
        add("removed-file " + path, gone, f"HTTP {status_code}")

    record = state(context)
    record["auto"] = {
        "status": "pass" if all(row["ok"] for row in rows) else "fail", "url": url,
        "removed_api": len(routes), "removed_files": len(public), "plan_id": plan["plan_id"],
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "rows": rows,
    }
    context.save("checks.json", record)
    return record["auto"]


def record_result(context: Context, identifier: str, result: str, note: str, who: str) -> dict:
    items = {item["id"]: item for item in load_checklist(context)}
    if identifier not in items:
        raise SetupError(f"確認項目がありません: {identifier} (checklist コマンドで一覧)", step="record")
    if result not in RESULTS:
        raise SetupError("--result は pass か fail です", step="record")
    if not note.strip() or not who.strip():
        raise SetupError("--note(何を見たか)と --by(誰が確かめたか)は必須です", step="record")
    plan = context.load("plan.json")
    record = state(context)
    record["manual"][identifier] = {
        "result": result, "note": note.strip(), "by": who.strip(), "plan_id": plan["plan_id"],
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    context.save("checks.json", record)
    return record["manual"][identifier]


def gate(context: Context) -> list[str]:
    """finalize を止める理由の一覧。空なら合格。"""
    plan = context.load("plan.json")
    record = state(context)
    problems = []
    auto = record["auto"]
    if not auto or auto.get("plan_id") != plan["plan_id"]:
        problems.append("screens(自動確認)が未実施")
    elif auto["status"] != "pass":
        problems.append("screens(自動確認)が不合格")
    for item in load_checklist(context):
        if not item["required"]:
            continue
        entry = record["manual"].get(item["id"])
        if not entry or entry.get("plan_id") != plan["plan_id"]:
            problems.append(f"{item['id']} が未確認")
        elif entry["result"] != "pass":
            problems.append(f"{item['id']} が不合格")
    return problems


def render_checklist(context: Context) -> str:
    record = state(context) if context.layout.real(context.work).is_dir() else {"manual": {}}
    roles = {"operator": "導入担当", "admin": "管理者アカウント", "employee": "一般社員アカウント"}
    lines = ["# 画面確認チェックリスト", ""]
    for role, title in roles.items():
        lines += [f"## {title}", ""]
        for item in load_checklist(context):
            if item["role"] != role:
                continue
            entry = record["manual"].get(item["id"])
            mark = {"pass": "x", "fail": "!"}.get((entry or {}).get("result"), " ")
            optional = "" if item["required"] else "(任意)"
            lines.append(f"- [{mark}] `{item['id']}` {item['title']}{optional}")
            lines.extend(f"  - {step}" for step in item["steps"])
        lines.append("")
    return "\n".join(lines)
