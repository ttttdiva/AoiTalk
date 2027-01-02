"""対象サーバーの読み取り調査(Docker・既存の配置・モデル・router)。何も変更しない。"""

from __future__ import annotations

import json
import os
import platform
import re
import urllib.error
import urllib.request
from pathlib import Path

from fi_common import (
    COMPOSE_PROJECT, CONFIG_ROOT, DATA_ROOT, ENV_PREFIX, INSTALL_ROOT, SECRET_KEY_RE, Context,
    SetupError, parse_env, sha256_file, tree_size,
)

ROUTE_METHODS = ("get", "post", "put", "patch", "delete")


def docker(context: Context, *args, check=True, timeout=600, step="docker"):
    return context.runner.run(["docker", *args], check=check, timeout=timeout, step=step)


def docker_lines(context: Context, *args) -> list[str]:
    return [line for line in docker(context, *args).stdout.splitlines() if line.strip()]


def containers(context: Context) -> list[dict]:
    ids = docker_lines(context, "ps", "-aq", "--filter", f"label=com.docker.compose.project={COMPOSE_PROJECT}")
    if not ids:
        return []
    rows = json.loads(docker(context, "inspect", *ids).stdout)
    found = []
    for row in rows:
        config = row.get("Config") or {}
        labels = config.get("Labels") or {}
        found.append({
            "id": row.get("Id", ""),
            "name": str(row.get("Name", "")).lstrip("/"),
            "service": labels.get("com.docker.compose.service", ""),
            "image": config.get("Image", ""),
            "image_id": row.get("Image", ""),
            "running": bool((row.get("State") or {}).get("Running")),
            "compose_files": labels.get("com.docker.compose.project.config_files", ""),
            "compose_workdir": labels.get("com.docker.compose.project.working_dir", ""),
            "compose_env_file": labels.get("com.docker.compose.project.environment_file", ""),
            "oneoff": str(labels.get("com.docker.compose.oneoff", "False")).lower() == "true",
        })
    return sorted(found, key=lambda item: (item["service"], item["name"]))


def project_objects(context: Context, kind: str) -> list[str]:
    return sorted(docker_lines(
        context, kind, "ls", "-q", "--filter", f"label=com.docker.compose.project={COMPOSE_PROJECT}"))


def images(context: Context) -> list[str]:
    return sorted(set(docker_lines(context, "images", "--format", "{{.Repository}}:{{.Tag}}")))


def env_report(path: Path) -> dict[str, str]:
    """秘密らしいキーは値を落とす。"""
    if not path.is_file():
        return {}
    values = parse_env(path.read_text(encoding="utf-8", errors="replace"))
    return {
        key: ("***" if SECRET_KEY_RE.search(key) and value else value)
        for key, value in sorted(values.items())
    }


def current_release(context: Context) -> dict:
    layout = context.layout
    link = layout.real(f"{INSTALL_ROOT}/current")
    if not link.exists():
        return {}
    resolved = link.resolve()
    manifest_path = resolved / "bundle-manifest.json"
    commit = ""
    offline = None
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            commit = str(manifest.get("source_commit", ""))
            offline = bool((manifest.get("offline_build") or {}).get("enabled"))
        except ValueError:
            commit = "unreadable"
    return {"release": resolved.name, "commit": commit, "offline_build": offline, "path": str(resolved)}


def openapi_routes(document: Path) -> list[str]:
    """「METHOD /path」の一覧。"""
    paths = json.loads(document.read_text(encoding="utf-8-sig")).get("paths", {})
    return sorted(
        f"{method.upper()} {route}"
        for route, operations in paths.items()
        for method in operations
        if method in ROUTE_METHODS
    )


def public_files(folder: Path) -> list[str]:
    if not folder.is_dir():
        return []
    return sorted(
        "/" + path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()
    )


def release_surface(source: Path) -> dict:
    """source ツリーの公開面(API と静的ファイル)。旧URLの確認に使う。"""
    surface = {"routes": [], "public": []}
    document = source / "contracts/openapi/fastapi.json"
    if document.is_file():
        try:
            surface["routes"] = openapi_routes(document)
        except ValueError:
            surface["routes_error"] = "contracts/openapi/fastapi.json を読めません"
    surface["public"] = public_files(source / "apps/web/public") or public_files(source / "frontend/public")
    return surface


class HashCache:
    """大きいモデルを毎回読み直さないための控え(サイズと更新時刻が同じなら再利用)。"""

    def __init__(self, context: Context):
        self.context = context
        self.values = context.load("hash-cache.json") if context.exists("hash-cache.json") else {}

    def sha256(self, path: Path) -> str:
        info = path.stat()
        key = str(path)
        stamp = [info.st_size, info.st_mtime_ns]
        cached = self.values.get(key)
        if cached and cached[:2] == stamp:
            return cached[2]
        digest = sha256_file(path)
        self.values[key] = stamp + [digest]
        self.context.save("hash-cache.json", self.values)
        return digest


def model_files(context: Context, models_dir: str) -> list[dict]:
    """router のモデル置き場の全ファイル。リンクは扱えないので別に返す。"""
    root = context.layout.real(models_dir)
    if not root.is_dir():
        return []
    found = []
    for folder, directories, files in os.walk(root):
        for name in sorted(directories + files):
            path = Path(folder) / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                found.append({"path": relative, "size": 0, "link": True})
            elif name in files:
                found.append({"path": relative, "size": path.stat().st_size, "link": False})
        directories[:] = [name for name in sorted(directories) if not (Path(folder) / name).is_symlink()]
    return sorted(found, key=lambda item: item["path"])


def router_request(url: str, *, api_key: str = "", payload: dict | None = None, timeout: int = 30) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="GET" if data is None else "POST")
    request.add_header("Content-Type", "application/json")
    if api_key:
        request.add_header("Authorization", "Bearer " + api_key)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def router_key(context: Context, router: dict) -> str:
    path = router.get("api_key_file")
    if not path:
        return ""
    file = context.layout.real(path)
    if not file.is_file():
        raise SetupError(f"router の API キーファイルがありません: {path}", step="router")
    return file.read_text(encoding="utf-8").strip()


def router_models(context: Context, router: dict, fetch=router_request) -> list[str]:
    body = fetch(router["url"].rstrip("/") + "/v1/models", api_key=router_key(context, router))
    return sorted(str(row.get("id", "")) for row in body.get("data", []))


def docker_versions(context: Context) -> dict:
    values = {}
    for key, args in (
        ("engine", ("version", "--format", "{{.Server.Version}}")),
        ("compose", ("compose", "version", "--short")),
        ("architecture", ("info", "--format", "{{.Architecture}}")),
    ):
        result = docker(context, *args, check=False)
        values[key] = result.stdout.strip() if result.code == 0 else ""
    return values


def os_release() -> str:
    path = Path("/etc/os-release")
    if not path.is_file():
        return platform.platform()
    match = re.search(r'^PRETTY_NAME="?([^"\n]*)', path.read_text(encoding="utf-8", errors="replace"), re.M)
    return match.group(1) if match else platform.platform()


def mounted(path: Path) -> bool:
    return path.exists() and os.path.ismount(path)


def root_report(context: Context, root: str) -> dict:
    path = context.layout.real(root)
    report = {"path": root, "exists": path.exists(), "link": path.is_symlink(), "mount": mounted(path)}
    report["entries"] = sorted(item.name for item in path.iterdir()) if path.is_dir() else []
    report["bytes"] = tree_size(path)
    return report


def inspect_host(context: Context, site: dict, fetch=router_request) -> dict:
    """現状確認。変更はしない。"""
    layout = context.layout
    router = site["router"]
    release = current_release(context)
    report: dict = {
        "os": os_release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "docker": docker_versions(context),
        "roots": {name: root_report(context, path) for name, path in
                  (("install", INSTALL_ROOT), ("config", CONFIG_ROOT), ("data", DATA_ROOT))},
        "release": release,
        "containers": containers(context),
        "volumes": project_objects(context, "volume"),
        "networks": project_objects(context, "network"),
        "images": images(context),
        "environment": env_report(layout.real(f"{CONFIG_ROOT}/.env")),
        "model_files": model_files(context, router["models_dir"]),
        "models_dir_exists": layout.real(router["models_dir"]).is_dir(),
        "extra_paths": [
            {"path": path, "exists": layout.real(path).exists(), "bytes": tree_size(layout.real(path))}
            for path in site["remove"]["extra_paths"]
        ],
        "surface": {"routes": [], "public": []},
    }
    if release:
        report["surface"] = release_surface(Path(release["path"]) / "source")
    try:
        report["router"] = {"reachable": True, "models": router_models(context, router, fetch)}
    except (OSError, ValueError, urllib.error.URLError, SetupError) as error:
        report["router"] = {"reachable": False, "models": [], "error": str(error)[:200]}
    report["env_prefix"] = ENV_PREFIX
    return report
