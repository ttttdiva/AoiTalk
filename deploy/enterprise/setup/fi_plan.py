"""site.json の検査、配布物の検証、構築計画の作成。どれも対象サーバーの状態は変えない。"""

from __future__ import annotations

import importlib.util
import os
import platform
import posixpath
import re
import shutil
import sys
import urllib.parse
from pathlib import Path

from fi_common import (
    CONFIG_ROOT, DATA_ROOT, ENV_PREFIX, INSTALL_ROOT, SECRET_KEY_RE, Context, SetupError,
    assert_no_link, device_of, digest_of, free_bytes, human, parse_env, read_json, require_narrow,
    sha256_file, within, write_text,
)
from fi_host import HashCache, docker_versions, inspect_host, router_request

SITE_KEYS = ("schema", "public_url", "env", "router", "candidate_models", "keep", "remove", "carry_over")
ENV_KEYS = frozenset(
    ENV_PREFIX + name for name in (
        "PUBLIC_HOST PUBLIC_BIND_ADDRESS PUBLIC_BASE_PATH HTTPS_PORT HTTP_PORT BOOTSTRAP_HTTPS_PORT"
        " TIMEZONE EXTERNAL_MODEL BOOTSTRAP_ADMIN_USERNAME CADDY_TLS_DIRECTIVE"
        " FIELD_CRYPTO_ALLOW_LOCAL_KEY_FILE FIELD_CRYPTO_LOCAL_KEY_FILE"
        " AD_ENABLED AD_DISCOVERY_MODE AD_SERVERS AD_SRV_RECORD AD_ALLOWED_DNS_SUFFIXES AD_PORT"
        " AD_BASE_DN AD_DOMAIN AD_AUTHORITY AD_LOGIN_ATTRIBUTE AD_BIND_TEMPLATE AD_CA_FILE"
        " AD_USE_SYSTEM_CA AD_CONNECT_TIMEOUT_SECONDS AD_OPERATION_TIMEOUT_SECONDS AD_MAX_ENDPOINTS"
    ).split()
)
GIB = 1024 ** 3
MARGIN = 5 * GIB
MIN_PYTHON = (3, 10)
MIN_ENGINE = (24, 0)
MIN_COMPOSE = (2, 30)
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


# --- site.json と models.json -------------------------------------------------

def _require(condition, message: str) -> None:
    if not condition:
        raise SetupError(message, step="site")


def _relative(value: str, what: str) -> str:
    _require(
        isinstance(value, str) and value and not value.startswith("/") and "\\" not in value
        and posixpath.normpath(value) == value and value not in (".", "..") and not value.startswith("../"),
        f"{what} は相対パスにしてください: {value!r}",
    )
    return value


def load_models(setup_dir: Path) -> dict[str, dict]:
    document = read_json(setup_dir / "models.json", what="models.json")
    _require(document.get("schema") == 1, "models.json の schema が違います")
    models: dict[str, dict] = {}
    for model in document.get("models", []):
        identifier = model.get("id", "")
        _require(MODEL_ID_RE.match(identifier or "") and identifier not in models, f"models.json の id が不正です: {identifier!r}")
        _require(model.get("role") in ("required", "candidate"), f"{identifier}: role が不正です")
        _require(model.get("repository") and re.fullmatch(r"[0-9a-f]{40}", model.get("revision", "")), f"{identifier}: 取得元と版を固定してください")
        _require(model.get("files"), f"{identifier}: files がありません")
        for file in model["files"]:
            _require(
                SHA_RE.match(file.get("sha256", "")) and isinstance(file.get("size"), int) and file["size"] > 0
                and "/" not in file.get("name", "/") and file.get("path"),
                f"{identifier}: ファイル定義が不正です",
            )
        models[identifier] = model
    return models


def selected_models(site: dict, models: dict) -> list[dict]:
    chosen = [model for model in models.values() if model["role"] == "required"]
    for identifier in site["candidate_models"]:
        _require(identifier in models and models[identifier]["role"] == "candidate", f"candidate_models にない候補です: {identifier}")
        chosen.append(models[identifier])
    return chosen


def load_site(context: Context, path: str) -> dict:
    site = read_json(Path(path), what="site.json")
    _require(isinstance(site, dict) and sorted(site) == sorted(SITE_KEYS),
             f"site.json のキーは {', '.join(SITE_KEYS)} だけです(過不足を直してください)")
    _require(site["schema"] == 1, "site.json の schema が違います")

    env = site["env"]
    _require(isinstance(env, dict), "env はオブジェクトです")
    for key, value in env.items():
        _require(key in ENV_KEYS, f"env に指定できないキーです: {key}")
        _require(isinstance(value, str) and "\n" not in value and "\r" not in value, f"env の値が不正です: {key}")
        _require(not SECRET_KEY_RE.search(key) or key.endswith("KEY_FILE"), f"秘密の値は site.json に書けません: {key}")

    url = urllib.parse.urlsplit(site["public_url"])
    _require(url.scheme == "https" and url.hostname and url.path in ("", "/") and not url.query and not url.username,
             "public_url は https://ホスト:ポート の形にしてください")
    _require(env.get(ENV_PREFIX + "PUBLIC_HOST") == url.hostname, "public_url のホストと PUBLIC_HOST が一致しません")
    _require(str(url.port or 443) == env.get(ENV_PREFIX + "HTTPS_PORT", "6002"), "public_url のポートと HTTPS_PORT が一致しません")

    router = site["router"]
    _require(isinstance(router, dict) and set(router) == {"url", "models_dir", "preset_file", "restart_command", "api_key_file"},
             "router のキーは url, models_dir, preset_file, restart_command, api_key_file です")
    target = urllib.parse.urlsplit(router["url"])
    _require(target.scheme in ("http", "https") and target.hostname in ("127.0.0.1", "localhost"), "router.url はサーバー内(127.0.0.1)にしてください")
    require_narrow(router["models_dir"], "router.models_dir")
    for key in ("preset_file", "api_key_file"):
        if router[key] is not None:
            require_narrow(router[key], f"router.{key}")
    # 構築対象の中に置くと、退避した瞬間に router が読めなくなる。
    for key in ("models_dir", "preset_file", "api_key_file"):
        if router[key] is not None:
            _require(not any(within(router[key], root) or within(root, router[key])
                             for root in (INSTALL_ROOT, CONFIG_ROOT, DATA_ROOT, context.work)),
                     f"router.{key} は構築対象と作業場所の外にしてください: {router[key]}")
    command = router["restart_command"]
    _require(isinstance(command, list) and command and all(isinstance(part, str) and part for part in command)
             and (command[0] == "systemctl" or command[0].startswith("/")),
             "router.restart_command は systemctl か絶対パスで始まる配列にしてください")

    _require(isinstance(site["candidate_models"], list), "candidate_models は配列です")
    _require(isinstance(site["keep"], dict) and set(site["keep"]) == {"router_files"}, "keep のキーは router_files です")
    for item in site["keep"]["router_files"]:
        _relative(item, "keep.router_files")

    remove = site["remove"]
    _require(isinstance(remove, dict) and set(remove) == {"extra_paths", "docker_images", "build_cache"},
             "remove のキーは extra_paths, docker_images, build_cache です")
    _require(isinstance(remove["build_cache"], bool), "remove.build_cache は true/false です")
    _require(all(isinstance(ref, str) and re.fullmatch(r"[\w./:@-]+", ref) for ref in remove["docker_images"]), "remove.docker_images が不正です")
    reserved = [INSTALL_ROOT, CONFIG_ROOT, DATA_ROOT, context.work, router["models_dir"]]
    for path_ in remove["extra_paths"]:
        require_narrow(path_, "remove.extra_paths")
        _require(not any(within(path_, root) or within(root, path_) for root in reserved),
                 f"remove.extra_paths が管理対象・作業場所・モデル置き場と重なっています: {path_}")

    for item in site["carry_over"]:
        _require(isinstance(item, dict) and set(item) == {"root", "path"} and item["root"] in ("config", "data"), "carry_over の書き方が違います")
        _relative(item["path"], "carry_over.path")

    models = load_models(context.setup_dir)
    chosen = [model["id"] for model in selected_models(site, models)]
    main = env.get(ENV_PREFIX + "EXTERNAL_MODEL")
    _require(main is None or main in chosen, f"EXTERNAL_MODEL は置くモデルから選んでください: {main}")
    return site


# --- 配布物の検証 -------------------------------------------------------------

def find_handoff(release: Path, trusted: str) -> Path | None:
    """持ち主の SHA-256 と一致する ZIP を探す。handoff は小さいので小さい順に数える。"""
    archives = [path for path in release.glob("*.zip") if path.is_file() and not path.is_symlink()]
    for path in sorted(archives, key=lambda path: (path.stat().st_size, path.name)):
        if sha256_file(path) == trusted:
            return path
    return None


def source_tree_digest(context: Context, source: Path) -> str:
    """source/ の hash。定義は製品の offline_inputs(ビルダーと同じ値)に合わせる。

    読み込むのはセットアップ一式の隣にある実装で、ZIP の中身と同一であることは tool-integrity が確かめる。
    """
    spec = importlib.util.spec_from_file_location("enterprise_offline_inputs", context.setup_dir.parent / "offline_inputs.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    # 実装が同じフォルダの部品を読み込む版でも動くようにする。
    folder = str(context.setup_dir.parent)
    sys.path.insert(0, folder)
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(folder)
    return module.source_tree_digest(source)


def tool_matches(tool_root: Path, staged_root: Path) -> list[str]:
    """いま実行している deploy 一式が、検証済み ZIP の中身と同一か。違うファイルを返す。"""
    different = []
    for path in sorted(tool_root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        relative = path.relative_to(tool_root)
        twin = staged_root / relative
        if not twin.is_file() or sha256_file(twin) != sha256_file(path):
            different.append(relative.as_posix())
    return different


def stage_handoff(context: Context, handoff: Path, target: Path) -> Path:
    """製品の updater が持つ検証(ZIP 構造・manifest・SHA256SUMS)をそのまま使う。"""
    updater = context.setup_dir.parent / "update-on-server.sh"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, mode=0o700)
    context.runner.run(
        ["bash", "-c", 'source "$1"; stage_handoff "$2" "$3"', "_", updater, handoff, target],
        step="verify-handoff", timeout=3600,
    )
    stage = target / "stage"
    if not (stage / "bundle-manifest.json").is_file():
        raise SetupError("配布物の展開結果がありません", step="verify-handoff")
    return stage


def locate_models(context: Context, site: dict, chosen: list[dict], sources: str | None) -> tuple[list[dict], list[str]]:
    """各ファイルが router に既にあるか、持ち込みフォルダにあるかを SHA-256 で確かめる。"""
    cache = HashCache(context)
    server = context.layout.real(site["router"]["models_dir"])
    by_size: dict[int, list[Path]] = {}
    if server.is_dir():
        for folder, _, files in os.walk(server):
            for name in files:
                path = Path(folder) / name
                if not path.is_symlink():
                    by_size.setdefault(path.stat().st_size, []).append(path)
    incoming: dict[str, list[Path]] = {}
    if sources:
        for folder, _, files in os.walk(sources):
            for name in files:
                incoming.setdefault(name, []).append(Path(folder) / name)
    placements, missing = [], []
    for model in chosen:
        for file in model["files"]:
            entry = {"model": model["id"], "name": file["name"], "size": file["size"], "sha256": file["sha256"],
                     "arg": file.get("arg", ""), "existing": None, "source": None}
            for path in sorted(by_size.get(file["size"], [])):
                if cache.sha256(path) == file["sha256"]:
                    entry["existing"] = path.relative_to(server).as_posix()
                    break
            if entry["existing"] is None:
                for path in incoming.get(file["name"], []):
                    if path.stat().st_size == file["size"] and cache.sha256(path) == file["sha256"]:
                        entry["source"] = str(path.resolve())
                        break
            if entry["existing"] is None and entry["source"] is None:
                missing.append(f"{model['id']}: {file['name']} ({human(file['size'])})")
            placements.append(entry)
    return placements, missing


class Checks:
    def __init__(self):
        self.rows: list[dict] = []

    def add(self, identifier: str, ok: bool, detail: str = "") -> bool:
        self.rows.append({"id": identifier, "ok": bool(ok), "detail": detail})
        return bool(ok)

    @property
    def passed(self) -> bool:
        return all(row["ok"] for row in self.rows)


def _version(text: str) -> tuple:
    match = re.match(r"v?(\d+)\.(\d+)", text or "")
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


def check_server(context: Context, checks: Checks) -> None:
    checks.add("python", sys.version_info[:2] >= MIN_PYTHON, f"{platform.python_version()} (3.10 以上)")
    if context.layout.production:
        checks.add("linux", platform.system() == "Linux" and platform.machine() in ("x86_64", "amd64"),
                   f"{platform.system()} {platform.machine()} (linux/amd64)")
        checks.add("root", hasattr(os, "geteuid") and os.geteuid() == 0, "root で実行する")
        for name in ("bash", "docker", "flock", "sha256sum", "curl"):
            checks.add("command-" + name, shutil.which(name) is not None, name)
    versions = docker_versions(context)
    checks.add("docker-engine", _version(versions["engine"]) >= MIN_ENGINE, versions["engine"] or "応答なし")
    checks.add("docker-compose", _version(versions["compose"]) >= MIN_COMPOSE, versions["compose"] or "Compose v2 がありません")


def verify_release(context: Context, site: dict, release: str, trusted_sha256: str, model_source: str | None) -> dict:
    checks = Checks()
    models = load_models(context.setup_dir)
    chosen = selected_models(site, models)
    release_dir = Path(release).resolve()
    result = {"status": "fail", "checks": checks.rows, "release_dir": str(release_dir),
              "site_digest": digest_of(site), "models_digest": digest_of(models)}

    def record(label: str, path: Path, sha: str) -> None:
        info = path.stat()
        result[label] = {"path": str(path), "sha256": sha, "size": info.st_size, "mtime_ns": info.st_mtime_ns}

    trusted = trusted_sha256.strip().lower()
    handoff = find_handoff(release_dir, trusted) if SHA_RE.match(trusted) else None
    checks.add("trusted-hash", handoff is not None,
               handoff.name if handoff else "受け渡し時に別経路で受け取った SHA-256 と一致する handoff ZIP がありません")
    check_server(context, checks)
    # ここまでが崩れていたら、中身は展開も実行もしない。
    if not checks.passed:
        return result
    record("handoff", handoff, trusted)

    stage = stage_handoff(context, handoff, context.work_path("stage"))
    result["stage"] = str(stage)
    different = tool_matches(context.setup_dir.parent, stage / "source" / "deploy" / "enterprise")
    checks.add("tool-integrity", not different,
               "セットアップ一式は検証済み ZIP と同一" if not different else "ZIP と違うファイル: " + ", ".join(different[:5]))
    guide, shipped = stage / "START_HERE.md", stage / "source/deploy/enterprise/setup/START_HERE.md"
    checks.add("start-here", guide.is_file() and shipped.is_file() and sha256_file(guide) == sha256_file(shipped),
               "ZIP 直下の手順書が、このセットアップ一式の手順書と同一")
    manifest = read_json(stage / "bundle-manifest.json", what="bundle-manifest.json")
    result["commit"] = manifest.get("source_commit", "")
    # companion の名前と SHA-256 は、認証済み handoff の manifest が指す。
    offline = manifest.get("offline_build") or {}
    name, expected = str(offline.get("companion_archive") or ""), str(offline.get("companion_sha256") or "")
    bound = bool(offline.get("enabled") is True and re.fullmatch(r"[A-Za-z0-9_.-]+\.zip", name) and SHA_RE.match(expected))
    checks.add("offline-bound", bound, "依存を同梱した(offline) handoff" if bound else "この handoff は依存を同梱していません")
    companion = release_dir / name
    found = bound and companion.is_file() and not companion.is_symlink()
    if not checks.add("companion-sha256", found and sha256_file(companion) == expected,
                      name if found else f"{name or 'companion'} がありません"):
        return result
    record("companion", companion, expected)
    edition = manifest.get("edition_verification") or {}
    checks.add("edition-verification",
               edition.get("status") == "pass" and edition.get("findings") == 0
               and edition.get("source_tree_sha256") == source_tree_digest(context, stage / "source"),
               "配布検査(edition verify)の合格記録がこの source と一致する" if edition else "配布検査の合格記録がありません")

    router = manifest.get("router") or {}
    by_id = {model["id"]: model for model in chosen}
    described = {row.get("id"): row for row in router.get("models", []) if isinstance(row, dict)}
    for identifier in router.get("required_models", []):
        model = by_id.get(identifier)
        expected = (described.get(identifier) or {}).get("filename")
        checks.add("router-contract-" + identifier,
                   model is not None and (expected is None or model["files"][0]["name"] == expected),
                   "配布版が要求するモデルを固定一覧が満たす")

    if checks.passed:
        hydrated = context.work_path("companion-check")
        if hydrated.exists():
            shutil.rmtree(hydrated)
        helper = stage / "source" / "deploy" / "enterprise" / "offline_inputs.py"
        try:
            for arguments in (["hydrate", "--archive", companion, "--destination", hydrated],
                              ["verify", "--root", hydrated, "--handoff", stage / "bundle-manifest.json", "--archive", companion]):
                done = context.runner.run([sys.executable, "-B", helper, *arguments], check=False, timeout=7200)
                if done.code != 0:
                    checks.add("companion-contract", False, (done.stderr or done.stdout)[-300:])
                    break
            else:
                checks.add("companion-contract", True, "companion の中身を製品の検査器が受理")
        finally:
            shutil.rmtree(hydrated, ignore_errors=True)

    placements, missing = locate_models(context, site, chosen, model_source)
    result["models"] = placements
    checks.add("model-files", not missing,
               "必要なモデルは全て揃っている" if not missing else "不足: " + " / ".join(missing))

    models_dir = context.layout.real(site["router"]["models_dir"])
    copy_bytes = sum(item["size"] for item in placements if item["existing"] is None)
    checks.add("space-models", free_bytes(models_dir) >= copy_bytes + MARGIN,
               f"モデル置き場の空き {human(free_bytes(models_dir))} / 必要 {human(copy_bytes + MARGIN)}")
    needed = companion.stat().st_size * 3 + MARGIN
    data = context.layout.real(DATA_ROOT)
    checks.add("space-install", free_bytes(data) >= needed, f"データ領域の空き {human(free_bytes(data))} / 目安 {human(needed)}")
    result["status"] = "pass" if checks.passed else "fail"
    return result


def require_verified(context: Context, site: dict) -> dict:
    if not context.exists("verify.json"):
        raise SetupError("先に verify を実行してください", step="plan")
    verify = context.load("verify.json")
    if verify.get("status") != "pass":
        raise SetupError("verify が合格していません", step="plan", hint="verify の NG を直してから、もう一度 verify を実行する")
    if verify.get("site_digest") != digest_of(site) or verify.get("models_digest") != digest_of(load_models(context.setup_dir)):
        raise SetupError("verify の後で site.json か models.json が変わっています。verify からやり直してください", step="plan")
    for label in ("handoff", "companion"):
        record = verify[label]
        path = Path(record["path"])
        if not path.is_file() or (path.stat().st_size, path.stat().st_mtime_ns) != (record["size"], record["mtime_ns"]):
            raise SetupError(f"verify の後で {label} が変わっています。verify からやり直してください", step="plan")
    if sha256_file(Path(verify["handoff"]["path"])) != verify["handoff"]["sha256"]:
        raise SetupError("handoff の内容が変わっています", step="plan")
    return verify


# --- 計画 ---------------------------------------------------------------------

def assert_movable(context: Context, path: str) -> None:
    """同じディスク内の名前変更で退避できる場所だけを対象にする。"""
    assert_no_link(context.layout, path, path)
    real = context.layout.real(path)
    if not real.exists():
        return
    if context.layout.production and os.path.ismount(real):
        raise SetupError(f"{path} はマウントポイントのため退避できません。持ち主の判断が必要です", step="plan")
    if device_of(real) != device_of(real.parent):
        raise SetupError(f"{path} は親と別のディスクにあります。持ち主の判断が必要です", step="plan")


def old_images(site: dict, report: dict) -> list[str]:
    found = {item["image"] for item in report["containers"] if item["image"]}
    for key, value in report["environment"].items():
        if key.startswith(ENV_PREFIX) and key.endswith("_IMAGE") and value and value != "***":
            found.add(value)
    found.update(ref for ref in report["images"] if re.search(r"/enterprise:handoff-[0-9a-f]{40}$", ref))
    found.update(site["remove"]["docker_images"])
    return sorted(found)


def build_plan(context: Context, site: dict, fetch=router_request) -> dict:
    verify = require_verified(context, site)
    report = inspect_host(context, site, fetch)
    context.save("inspect.json", report)
    router = site["router"]

    if report["volumes"]:
        raise SetupError("Compose の名前付き volume があります。退避と復元ができないため進めません: " + ", ".join(report["volumes"]), step="plan")
    # モデル置き場も、隣の退避先へ名前変更できる必要がある。
    for path in (INSTALL_ROOT, CONFIG_ROOT, DATA_ROOT, router["models_dir"], *site["remove"]["extra_paths"]):
        assert_movable(context, path)
    if not report["models_dir_exists"]:
        raise SetupError(f"router のモデル置き場がありません: {router['models_dir']}", step="plan")
    links = [item["path"] for item in report["model_files"] if item["link"]]
    keep = set(site["keep"]["router_files"])
    unhandled = [path for path in links if path not in keep]
    if unhandled:
        raise SetupError("モデル置き場にシンボリックリンクがあります。keep.router_files に書くか外してください: "
                         + ", ".join(unhandled[:5]), step="plan")

    preset = router["preset_file"]
    preset_inside = ""
    if preset and within(preset, router["models_dir"]):
        preset_inside = posixpath.relpath(preset, router["models_dir"])
    reused = {item["existing"] for item in verify["models"] if item["existing"]}
    retire_files, kept_files = [], []
    for item in report["model_files"]:
        path = item["path"]
        if path in reused or path in keep or any(path.startswith(k + "/") for k in keep) or path == preset_inside:
            kept_files.append(path)
        elif not item["link"]:
            retire_files.append({"path": path, "size": item["size"]})

    placements = []
    for item in verify["models"]:
        destination = item["existing"] or f"{item['model']}/{item['name']}"
        if item["existing"] is None and context.layout.real(f"{router['models_dir']}/{destination}").exists() \
                and not any(row["path"] == destination for row in retire_files):
            raise SetupError(f"置き先に別のファイルがあります: {destination}", step="plan")
        placements.append({key: item[key] for key in ("model", "name", "size", "sha256", "arg", "source")} |
                          {"destination": destination, "copy": item["existing"] is None})

    roots = {}
    for name, path in (("install", INSTALL_ROOT), ("config", CONFIG_ROOT), ("data", DATA_ROOT)):
        entries = report["roots"][name]["entries"]
        if name == "install":
            entries = [entry for entry in entries if entry != ".operation.lock"]
        roots[name] = {"path": path, "exists": report["roots"][name]["exists"], "entries": entries}

    service_names = {item["service"] for item in report["containers"] if item["running"]}
    remove_images = old_images(site, report)
    plan = {
        "schema": 1,
        "commit": verify["commit"],
        "handoff_sha256": verify["handoff"]["sha256"],
        "companion_sha256": verify["companion"]["sha256"],
        "previous_commit": report["release"].get("commit", ""),
        "site_digest": verify["site_digest"],
        "models_digest": verify["models_digest"],
        "public_url": site["public_url"],
        "env": dict(sorted(site["env"].items())),
        "roots": roots,
        "containers": [{"name": item["name"], "service": item["service"], "image": item["image"], "running": item["running"]}
                       for item in report["containers"]],
        # postgres と qdrant が動いていれば、旧環境のコンテナ設定を控えて元どおりに起動できる。
        "runtime_restorable": {"postgres", "qdrant"} <= service_names,
        "model_dir": router["models_dir"],
        "retire_model_files": retire_files,
        "keep_model_files": sorted(kept_files),
        "place_models": placements,
        "preset_file": preset,
        "restart_command": router["restart_command"],
        "remove_after_screens": {
            "images": remove_images,
            "extra_paths": [item["path"] for item in report["extra_paths"] if item["exists"]],
            "build_cache": site["remove"]["build_cache"],
        },
        "untouched_images": sorted(set(report["images"]) - set(remove_images)),
        "carry_over": site["carry_over"],
    }
    plan["plan_id"] = digest_of(plan)[:16]
    context.save("plan.json", plan)
    context.save("old-surface.json", report["surface"])
    write_text(context.work_path("plan.md"), render_plan(plan, report))
    return plan


def render_plan(plan: dict, report: dict) -> str:
    lines = [f"# 構築計画 {plan['plan_id']}", "",
             f"- 新しい版: {plan['commit']}", f"- 今の版: {plan['previous_commit'] or 'なし'}",
             f"- 公開URL: {plan['public_url']}",
             f"- 失敗時に旧環境を起動まで戻せるか: {'はい' if plan['runtime_restorable'] else 'いいえ(データと配置だけ戻せる)'}", "",
             "## 退避する(画面確認の合格後に削除する)", ""]
    for name, root in plan["roots"].items():
        size = human(report["roots"][name]["bytes"])
        lines.append(f"- {root['path']} ({size}): {', '.join(root['entries']) or 'なし'}")
    lines.append(f"- 古いモデルのファイル {len(plan['retire_model_files'])} 件")
    lines.extend(f"  - {item['path']} ({human(item['size'])})" for item in plan["retire_model_files"])
    lines += ["", "## 画面確認の合格後に削除する", ""]
    remove = plan["remove_after_screens"]
    lines.extend(f"- Docker イメージ {ref}" for ref in remove["images"])
    lines.extend(f"- {path}" for path in remove["extra_paths"])
    lines.append(f"- Docker のビルドキャッシュ: {'全部(このサーバーの全プロジェクト分)' if remove['build_cache'] else '残す'}")
    lines += ["", "## 置くモデル", ""]
    lines.extend(f"- {item['model']}: {item['destination']} ({'コピー' if item['copy'] else '既存を使う'})"
                 for item in plan["place_models"])
    lines += ["", "## 触らない", ""]
    lines.extend(f"- モデル置き場の {path}" for path in plan["keep_model_files"])
    lines.extend(f"- Docker イメージ {ref}" for ref in plan["untouched_images"])
    lines += ["", "## 引き継ぐファイル", ""]
    lines.extend(f"- {item['root']}/{item['path']}" for item in plan["carry_over"])
    lines += ["", "## 実行する router 再起動", "", "    " + " ".join(plan["restart_command"]), "",
              "## 次の操作", "", "内容を持ち主が確認してから:", "",
              f"    python3 -I fresh_install.py execute --site <site.json> --confirm {plan['plan_id']}", ""]
    return "\n".join(lines)


def current_env(path: Path) -> dict[str, str]:
    return parse_env(path.read_text(encoding="utf-8", errors="replace")) if path.is_file() else {}
