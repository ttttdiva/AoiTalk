"""Check ownership and cutover dependencies without importing the live application.

--list [area] prints the complete source inventory (including named operations).
--candidate prints a proposed lock to stdout. Review both the changed declarations
and boundary decisions before replacing the checked-in lock. A match proves only
static contract coverage, not equivalent permissions, behavior or runtime readiness.
"""

from __future__ import annotations

import argparse
import ast
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts.validate_mobile_product_contract import load_openapi  # noqa: E402

CONTRACT = ROOT / "contracts/migration"
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD", "TRACE"}
DECISIONS = {"維持", "再設計", "統合", "廃止", "データのみ移行", "要判断"}


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def digest(value: object) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def route_key(method: str, path: str) -> str:
    """Ignore parameter names, retaining the different catch-all cardinalities."""
    path = re.sub(r"\[\[\.\.\.[^]]+]]", "{**}", path)
    path = re.sub(r"\[\.\.\.[^]]+]|{[^}]+:path}", "{*}", path)
    path = re.sub(r"\[[^]]+]|{(?!\*)[^}]+}", "{}", path)
    return f"{method.upper()} {path}"


def one(matches: list[str], name: str) -> str:
    if len(matches) != 1:
        raise ValueError(f"所有者が一意に決まりません {name} {matches}")
    return matches[0]


def owner(areas: dict, path: str) -> str:
    matches = []
    for area, spec in areas.items():
        for root in spec["roots"]:
            prefix = root if root.startswith("/") else "/api/" + root
            if path == prefix or path.startswith(prefix + "/"):
                matches.append(area)
    return one(matches, path)


def next_handlers(source: str) -> tuple[set[str], bool]:
    """Inventory *exports*, including explicit 405 handlers and named re-exports."""
    text = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    text = re.sub(r"^\s*//.*$", "", text, flags=re.M)
    names = re.findall(r"^\s*export\s+(?:async\s+)?(?:function|const|let|var)\s+(\w+)", text, re.M)
    for block in re.findall(r"^\s*export\s*\{([^}]*)}", text, re.M):
        for binding in block.split(","):
            if binding.strip():
                names.append(binding.split()[-1])
    methods = set(names) & METHODS
    if not methods or re.search(r"^\s*export\s*\*", text, re.M):
        raise ValueError("Next のHTTP exportを確認してください")
    # Attribute this to the declaring route file, never to a per-handler write.
    db = re.search(r"""(?:\bfrom\s*|\bimport\s*\(\s*)['"]@/db(?:/|['"])""", text)
    return methods, bool(db)


def constants(tree: ast.Module) -> dict[str, str]:
    return {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
    }


def literal(node: ast.expr, names: dict[str, str]) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name) and node.id in names:
        return names[node.id]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return literal(node.left, names) + literal(node.right, names)
    raise ValueError(f"動的パスを確認してください {ast.unparse(node)}")


def unpublished(root: Path):
    """Read the actual endpoint decorators. A hidden Query is not a hidden route."""
    stop_path = constants(ast.parse((root / "src/power_control/controller.py").read_bytes()))
    for path in (root / "src").rglob("*.py"):
        if "vendor" in path.relative_to(root).parts:
            continue
        raw = path.read_bytes()
        if (
            b"include_in_schema" not in raw
            and b".websocket" not in raw
            and b".add_api_websocket_route" not in raw
        ):
            continue
        tree = ast.parse(raw, filename=str(path))
        names = {"LOCAL_STOP_PATH": stop_path["LOCAL_STOP_PATH"], **constants(tree)}
        prefixes = [
            literal(kw.value, names)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Operations"
            for kw in node.keywords
            if kw.arg == "prefix"
        ]
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "add_api_websocket_route" and ast.unparse(node.func.value) != "self":
                    # Retain the public-prefix alias separately from the base route.
                    assignments = {
                        ast.unparse(target): binding.value
                        for binding in ast.walk(tree)
                        if isinstance(binding, ast.Assign)
                        for target in binding.targets
                    }
                    alias = assignments[ast.unparse(node.args[0])]
                    if not isinstance(alias, ast.Call) or ast.unparse(alias.func) != "with_public_base_path":
                        raise ValueError(f"WebSocket alias を確認してください {path}")
                    yield "WS+prefix", literal(alias.args[0], names)
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
                    continue
                method = dec.func.attr.upper()
                hidden = any(
                    kw.arg == "include_in_schema"
                    and isinstance(kw.value, ast.Constant)
                    and kw.value.value is False
                    for kw in dec.keywords
                )
                if method != "WEBSOCKET" and not hidden:
                    continue
                if method not in METHODS | {"WEBSOCKET"}:
                    raise ValueError(f"非掲載ルートのメソッドを確認してください {path}")
                prefix = one(prefixes, str(path)) if ast.unparse(dec.func.value) == "router" else ""
                yield method, prefix + literal(dec.args[0], names)


def plugin_tools(root: Path):
    """Only TOOLS lists actually enumerated by the server are registrations."""
    folder = root / "plugins/AoiTalk_Plugin/aoitalk_plugin"
    tree = ast.parse((folder / "aoitalk_plugin_server.py").read_bytes())
    for loop in ast.walk(tree):
        if (
            not isinstance(loop, ast.For)
            or not isinstance(loop.iter, ast.Attribute)
            or loop.iter.attr != "TOOLS"
        ):
            continue
        module = ast.unparse(loop.iter.value)
        source = ast.parse((folder / f"{module}.py").read_bytes())
        functions = {
            node.name: node
            for node in source.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for node in source.body:
            if isinstance(node, ast.Assign) and any(ast.unparse(t) == "TOOLS" for t in node.targets):
                for ref in node.value.elts:
                    name = ast.unparse(ref)
                    if name not in functions:
                        module = one(
                            [
                                node.module
                                for node in source.body
                                if isinstance(node, ast.ImportFrom)
                                and node.level == 1
                                and any(alias.name == name for alias in node.names)
                            ],
                            name,
                        )
                        imported = ast.parse((folder / f"{module}.py").read_bytes())
                        functions.update(
                            {
                                f.name: f
                                for f in imported.body
                                if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.name == name
                            }
                        )
                    yield name, ast.unparse(functions[name].args)


class Inventory:
    def __init__(self, manifest: dict):
        self.areas = manifest["areas"]
        self.rows = defaultdict(lambda: defaultdict(dict))
        self.endpoints = {}
        self.operations = {}
        self.mobile_ids = set()
        for entry in [*self.areas.values(), *manifest["internal"]]:
            if entry["decision"] not in DECISIONS or not entry["reason"].strip():
                raise ValueError(f"採否と根拠を確認してください {entry}")
        for area, spec in self.areas.items():
            if not spec["owner"].strip() or not spec["roots"]:
                raise ValueError(f"担当領域がありません {area}")

    def add(self, area: str, surface: str, key: str, detail: str = ""):
        rows = self.rows[area][surface]
        if key in rows:
            raise ValueError(f"登録重複 {surface} {key}")
        rows[key] = detail

    def http(self, surface: str, method: str, path: str, detail: str):
        area = owner(self.areas, path)
        key = route_key(method, path)
        table = self.endpoints.setdefault(key, {})
        if surface in table or ({surface, *table} >= {"internal", "openapi"}):
            raise ValueError(f"同一の処理系に重複ルート {key}")
        table[surface] = detail
        self.add(area, surface, f"{method} {path}", detail)

    def openapi(self, schema: dict):
        for path, methods in schema["paths"].items():
            for method, op in methods.items():
                if method.upper() not in METHODS:
                    continue
                oid = op["operationId"]
                if not oid or oid in self.operations:
                    raise ValueError(f"operationId の欠落または重複 {oid}")
                self.operations[oid] = method.upper()
                signature = {
                    k: op[k] for k in ("parameters", "requestBody", "responses", "security") if k in op
                }
                self.http("openapi", method.upper(), path, f"{oid} {digest(signature)}")

    def mobile(self, product: dict):
        route_ids = {route["id"] for route in product["navigation"]["routes"]}
        for cap in product["capabilities"]:
            missing = set(cap["mobile"]["routes"]) - route_ids
            if missing:
                raise ValueError(f"Mobile の画面がありません {cap['id']} {sorted(missing)}")
            area = one([k for k, v in self.areas.items() if cap["domain"] in v.get("mobile", [])], cap["id"])
            for operation in cap["operations"]:
                oid = operation["operation_id"]
                if self.operations.get(oid) != operation["method"]:
                    raise ValueError(f"Mobile の参照先不一致 {cap['id']} {oid}")
                self.mobile_ids.add(oid)
            self.add(area, "mobile", cap["id"], digest(cap))
        self.add("clients", "mobile", "navigation", digest(product["navigation"]))

    def web_pages(self, app: Path):
        for file in app.rglob("page.*"):
            if file.suffix not in {".js", ".ts", ".tsx", ".jsx"} or file.stem != "page":
                continue
            page = file.parent.relative_to(app).as_posix()
            area = one([k for k, v in self.areas.items() if page in v.get("pages", [])], page)
            self.add(area, "page", page)

    def dependencies(self):
        for area, spec in self.areas.items():
            for route in spec.get("depends_on", []):
                if not any(route in self.rows[area].get(s, {}) for s in ("openapi", "internal")):
                    raise ValueError(f"依存する操作がありません {area} {route}")

    def shared(self):
        return {key: ops["next"] for key, ops in self.endpoints.items() if "next" in ops and len(ops) > 1}

    def lock(self, components: dict):
        return {
            "components": digest(components),
            "areas": {
                area: {surface: digest(rows) for surface, rows in data.items()}
                for area, data in self.rows.items()
            },
            "shared": self.shared(),
        }


def collect(root: Path) -> tuple[Inventory, dict]:
    manifest = read(root / "contracts/migration/boundaries.json")
    inv = Inventory(manifest)
    for area, spec in inv.areas.items():
        for route in spec.get("depends_on", []):
            inv.add(area, "depends_on", route)
        if kind := spec.get("workspace"):
            one([a for a, row in inv.areas.items() if row.get("workspace") == kind], kind)
            if not any(route.startswith("GET ") for route in spec.get("depends_on", [])):
                raise ValueError(f"投影の取得元がありません {kind}")
            inv.add(area, "workspace", manifest["workspace_read"].replace("{kind}", kind))
    inv.add("memory", "workspace", manifest["workspace_correction"])
    for spec in manifest["internal"]:
        if spec["area"] not in inv.areas or not (root / spec["entry"]).is_file():
            raise ValueError(f"内部機能の移行元を確認してください {spec}")
    api = load_openapi(root / "contracts/openapi/fastapi.json")
    inv.openapi(api)
    for method, route in unpublished(root):
        inv.http(
            "websocket" if method.startswith("WS") or method == "WEBSOCKET" else "internal", method, route, ""
        )
    base = root / "frontend/src/app/api"
    inv.web_pages(base.parent)
    for file in base.rglob("route.*"):
        if file.suffix not in {".js", ".ts", ".tsx", ".jsx"} or file.stem != "route":
            continue
        try:
            methods, has_db = next_handlers(file.read_text(encoding="utf-8"))
        except ValueError as error:
            raise ValueError(f"{file.relative_to(root)} {error}") from error
        for method in methods:
            inv.http(
                "next",
                method,
                "/api/" + file.parent.relative_to(base).as_posix(),
                "db-import" if has_db else "export",
            )
    inv.mobile(read(root / "contracts/product-contract.json"))
    fixture = read(root / "plugins/AoiTalk_Plugin/tests/fixtures/aoitalk_41_management_contract.v3.json")
    inv.add(
        "tools",
        "fixture",
        "management-v3",
        digest({key: fixture[key] for key in ("openapi_paths", "openapi_schemas", "request_contracts")}),
    )
    for path, methods in fixture["openapi_paths"].items():
        for method, expected in methods.items():
            if api["paths"].get(path, {}).get(method) != expected:
                raise ValueError(f"MCP 契約の操作が不一致 {method} {path}")
    for name, expected in fixture["openapi_schemas"].items():
        if api["components"]["schemas"].get(name) != expected:
            raise ValueError(f"MCP 契約のスキーマが不一致 {name}")
    for name, args in plugin_tools(root):
        area = one(
            [k for k, v in inv.areas.items() for prefix in v.get("tools", []) if name.startswith(prefix)],
            name,
        )
        inv.add(area, "mcp", name, args)
    inv.dependencies()
    return inv, inv.lock(api["components"])


def changes(expected: dict, actual: dict) -> list[str]:
    errors = []
    if expected["components"] != actual["components"]:
        errors.append("OpenAPI components")
    for area in sorted(expected["areas"].keys() | actual["areas"].keys()):
        before = expected["areas"].get(area, {})
        after = actual["areas"].get(area, {})
        for surface in sorted(before.keys() | after.keys()):
            if before.get(surface) != after.get(surface):
                errors.append(f"{area} {surface}")
    for route in sorted(expected["shared"].keys() | actual["shared"].keys()):
        if expected["shared"].get(route) != actual["shared"].get(route):
            errors.append(f"重複候補 {route}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--candidate", action="store_true", help="比較用lock候補を標準出力へ表示")
    mode.add_argument("--list", nargs="?", const="*", help="領域別の全操作と参照先を表示")
    options = parser.parse_args()
    try:
        inventory, candidate = collect(ROOT)
        if options.candidate:
            print(json.dumps(candidate, ensure_ascii=False, sort_keys=True, indent=2))
        elif options.list:
            if options.list != "*" and options.list not in inventory.areas:
                raise ValueError(f"未知の領域 {options.list}")
            for area in sorted(inventory.areas):
                if options.list in {area, "*"}:
                    spec = inventory.areas[area]
                    print(area, spec["owner"], spec["decision"], spec["reason"])
                    for surface, rows in sorted(inventory.rows[area].items()):
                        for key, detail in sorted(rows.items()):
                            print(surface, key, detail)
        else:
            errors = changes(read(CONTRACT / "inventory.json"), candidate)
            if errors:
                raise ValueError(
                    f"移行元の契約に差分があります。--list で照合してください。{', '.join(errors)}"
                )
            counts = defaultdict(int)
            for data in inventory.rows.values():
                for surface, rows in data.items():
                    counts[surface] += len(rows)
            common = inventory.shared()
            db = sum(value == "db-import" for value in common.values())
            public = sum("openapi" in inventory.endpoints[key] for key in common)
            print(
                f"移行元の静的契約 {len(inventory.areas)}領域、OpenAPI {counts['openapi']}操作、"
                f"非掲載HTTP {counts['internal']}操作、WS {counts['websocket']}経路（別名含む）、"
                f"Web {counts['page']}画面・Next {counts['next']}公開メソッド、"
                f"重複候補 {len(common)}件（OpenAPI {public}件、@/db を参照するファイルの操作 {db}件）、"
                f"Mobile {len(inventory.mobile_ids)}参照先、MCP {counts['mcp']}ツール"
            )
    except (ValueError, OSError, KeyError, SyntaxError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
