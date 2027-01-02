#!/usr/bin/env python3
"""Validate the native Mobile Product Contract.

This local gate checks the Expo migration baseline and Kotlin/Compose bindings.
Static source checks do not replace device acceptance.


* API references are OpenAPI ``operationId`` values, never raw routes.
* critical capabilities cannot cross a Next.js BFF transport.
* Expo routes stay protected and every Android destination is dispatched.
* every route, entry point, capability and operation has Android evidence.
* tabs, entry points, capability routes, and implementation files are
  reachable and internally consistent.
* scope/permission metadata is explicit and cannot silently become public.

New Compose capabilities link every acceptance scenario to a Kotlin test.
No server is started and no network is used.  The command is deterministic and
can be run from a clean checkout with the committed OpenAPI artifact.
"""
from __future__ import annotations

import argparse
from functools import cache
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Iterable, Mapping

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONTRACT = REPO_ROOT / "contracts" / "product-contract.json"
DEFAULT_SCHEMA = REPO_ROOT / "contracts" / "product-contract.schema.json"
DEFAULT_OPENAPI = REPO_ROOT / "contracts" / "openapi" / "fastapi.json"

_HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
_ROUTE_KEYS = {"path", "route", "url", "endpoint", "href"}


class ContractValidationError(ValueError):
    """Raised by :func:`validate_or_raise` when the contract is invalid."""


def read_openapi(path: Path) -> dict[str, Any]:
    """共有の契約に、同じ場所へ分けて置いた任意モジュールの契約を重ねて返す。"""
    openapi = _read_json(path)
    for extra in sorted(path.parent.glob("*.json")):
        if path.name != DEFAULT_OPENAPI.name or extra.name == path.name:
            continue
        part = _read_json(extra)
        for route, item in part.get("paths", {}).items():
            openapi["paths"][route] = {**openapi["paths"].get(route, {}), **item}
        openapi["components"]["schemas"].update(part.get("components", {}).get("schemas", {}))
    return openapi


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ContractValidationError(f"JSON artifact not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ContractValidationError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ContractValidationError(f"JSON root must be an object: {path}")
    return value


def load_openapi(path: Path = DEFAULT_OPENAPI) -> dict[str, Any]:
    """共有契約に、同じフォルダの個人版の機能の契約を足して読む。

    Mobile は個人版の機能も呼ぶため、配布版と共有する契約だけでは照合できない。
    個人版の機能を持たない配布には personal-features.json が無い。
    """

    openapi = _read_json(path)
    personal = path.with_name("personal-features.json")
    if path.name == DEFAULT_OPENAPI.name and personal.is_file():
        fragment = _read_json(personal)
        paths = openapi.setdefault("paths", {})
        for route, item in fragment.get("paths", {}).items():
            paths[route] = {**paths.get(route, {}), **item}
        schemas = openapi.setdefault("components", {}).setdefault("schemas", {})
        schemas.update(fragment.get("components", {}).get("schemas", {}))
    return openapi


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _expect_object(value: Any, location: str, errors: list[str]) -> Mapping[str, Any] | None:
    if not isinstance(value, dict):
        errors.append(f"{location}: expected object, got {_type_name(value)}")
        return None
    return value


def _required(obj: Mapping[str, Any], names: Iterable[str], location: str, errors: list[str]) -> None:
    for name in names:
        if name not in obj:
            errors.append(f"{location}: missing required field {name!r}")


def _allowed(obj: Mapping[str, Any], names: Iterable[str], location: str, errors: list[str]) -> None:
    allowed = set(names)
    for name in sorted(set(obj) - allowed):
        errors.append(f"{location}: unknown field {name!r}")


def _string(value: Any, location: str, errors: list[str], *, non_empty: bool = True) -> bool:
    if not isinstance(value, str) or (non_empty and not value):
        errors.append(f"{location}: expected non-empty string")
        return False
    return True


def _unique_ids(items: list[Any], location: str, errors: list[str]) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for i, item in enumerate(items):
        obj = _expect_object(item, f"{location}[{i}]", errors)
        if obj is None:
            continue
        ident = obj.get("id")
        if not _string(ident, f"{location}[{i}].id", errors):
            continue
        if ident in index:
            errors.append(f"{location}: duplicate id {ident!r}")
        else:
            index[ident] = dict(obj)
    return index


def _shape_errors(contract: Mapping[str, Any]) -> list[str]:
    """Small dependency-free structural/schema check.

    The checked-in JSON Schema remains the normative structure for tooling that
    has ``jsonschema`` installed.  Keeping this equivalent minimum check here
    keeps the local gate usable without adding a runtime dependency to the app.
    """

    errors: list[str] = []
    _allowed(contract, ["$schema", "contract_version", "product", "navigation", "capabilities", "android"], "$", errors)
    _required(contract, ["contract_version", "product", "navigation", "capabilities", "android"], "$", errors)
    if contract.get("contract_version") != "mobile-product-contract/v2":
        errors.append("$.contract_version: must be mobile-product-contract/v2")

    product = _expect_object(contract.get("product"), "$.product", errors)
    if product is not None:
        _allowed(product, ["name", "client", "source_of_truth", "version"], "$.product", errors)
        _required(product, ["name", "client", "source_of_truth"], "$.product", errors)
        if product.get("name") != "AoiTalk":
            errors.append("$.product.name: must be AoiTalk")
        if product.get("client") != "mobile":
            errors.append("$.product.client: must be mobile")
        if product.get("source_of_truth") != "contracts/product-contract.json":
            errors.append("$.product.source_of_truth: must point to contracts/product-contract.json")

    navigation = _expect_object(contract.get("navigation"), "$.navigation", errors)
    route_index: dict[str, dict[str, Any]] = {}
    entry_index: dict[str, dict[str, Any]] = {}
    if navigation is not None:
        _allowed(navigation, ["tabs", "tab_routes", "routes", "entry_points"], "$.navigation", errors)
        _required(navigation, ["tabs", "tab_routes", "routes", "entry_points"], "$.navigation", errors)
        tabs = navigation.get("tabs")
        if not isinstance(tabs, list) or not tabs or not all(isinstance(x, str) and x for x in tabs):
            errors.append("$.navigation.tabs: expected a non-empty string array")
        elif len(set(tabs)) != len(tabs):
            errors.append("$.navigation.tabs: duplicate tab")
        tab_routes = navigation.get("tab_routes")
        if not isinstance(tab_routes, list) or not tab_routes or not all(isinstance(x, str) for x in tab_routes):
            errors.append("$.navigation.tab_routes: expected a non-empty string array")
            tab_routes = []
        routes = navigation.get("routes")
        if not isinstance(routes, list) or not routes:
            errors.append("$.navigation.routes: expected a non-empty array")
            routes = []
        route_index = _unique_ids(routes, "$.navigation.routes", errors)
        entries = navigation.get("entry_points")
        if not isinstance(entries, list) or not entries:
            errors.append("$.navigation.entry_points: expected a non-empty array")
            entries = []
        entry_index = _unique_ids(entries, "$.navigation.entry_points", errors)

        expected_tab_routes = [f"tabs.{tab}" for tab in tabs] if isinstance(tabs, list) else []
        if tab_routes != expected_tab_routes:
            errors.append(
                "$.navigation.tab_routes: must exactly match tabs as tabs.<name> "
                f"(expected {expected_tab_routes!r})"
            )

        for rid, route in route_index.items():
            location = f"$.navigation.routes[{rid!r}]"
            _allowed(route, ["id", "path", "kind", "auth_required", "tab", "entry_points", "notes"], location, errors)
            _required(route, ["path", "kind", "auth_required", "tab", "entry_points"], location, errors)
            _string(route.get("path"), f"{location}.path", errors)
            if not isinstance(route.get("auth_required"), bool):
                errors.append(f"{location}.auth_required: expected boolean")
            elif not route["auth_required"] and rid not in {"root", "auth.login", "native-intent", "tabs.settings.server_power"}:
                errors.append(f"{location}: authenticated route cannot become public")
            if not isinstance(route.get("tab"), bool):
                errors.append(f"{location}.tab: expected boolean")
            route_entries = route.get("entry_points")
            if not isinstance(route_entries, list) or not route_entries:
                errors.append(f"{location}.entry_points: route must have at least one entry point")
            else:
                for eid in route_entries:
                    if eid not in entry_index:
                        errors.append(f"{location}.entry_points: unknown entry point {eid!r}")
            if bool(route.get("tab")) != (rid in tab_routes):
                errors.append(f"{location}.tab: unexpected bottom-tab membership for {rid!r}")

        for eid, entry in entry_index.items():
            location = f"$.navigation.entry_points[{eid!r}]"
            _allowed(entry, ["id", "kind", "target", "from", "notes"], location, errors)
            _required(entry, ["kind", "target"], location, errors)
            if "from" in entry and entry.get("from") not in entry_index and entry.get("from") not in route_index:
                errors.append(f"{location}: unknown source {entry.get('from')!r}")
            if entry.get("target") not in route_index:
                errors.append(f"{location}.target: unknown route {entry.get('target')!r}")

        for rid in tab_routes:
            route = route_index.get(rid)
            if route is None:
                errors.append(f"$.navigation.tab_routes: unknown route {rid!r}")
            elif route.get("kind") != "tab":
                errors.append(f"$.navigation.tab_routes: route {rid!r} must have kind=tab")

    capabilities = contract.get("capabilities")
    if not isinstance(capabilities, list) or not capabilities:
        errors.append("$.capabilities: expected a non-empty array")
    else:
        seen: set[str] = set()
        for i, item in enumerate(capabilities):
            location = f"$.capabilities[{i}]"
            cap = _expect_object(item, location, errors)
            if cap is None:
                continue
            _required(
                cap,
                [
                    "id", "domain", "criticality", "transport", "operations", "mobile", "roles",
                    "permissions", "scope", "offline", "persistence", "mutation", "acceptance",
                ],
                location,
                errors,
            )
            cid = cap.get("id")
            if not _string(cid, f"{location}.id", errors):
                continue
            if cid in seen:
                errors.append(f"$.capabilities: duplicate id {cid!r}")
            seen.add(cid)
            _allowed(
                cap,
                [
                    "id", "domain", "criticality", "transport", "operations", "mobile", "roles",
                    "permissions", "scope", "offline", "persistence", "mutation", "acceptance", "notes",
                ],
                location,
                errors,
            )
            if cap.get("criticality") not in {"p0", "p1", "p2"}:
                errors.append(f"{location}.criticality: invalid value")
            if cap.get("transport") not in {"axum", "sync", "local", "external", "next_bff"}:
                errors.append(f"{location}.transport: invalid value")
            if not isinstance(cap.get("operations"), list):
                errors.append(f"{location}.operations: expected array")
            mobile = _expect_object(cap.get("mobile"), f"{location}.mobile", errors)
            if mobile is not None:
                for key in ("routes", "entry_points"):
                    values = mobile.get(key)
                    if not isinstance(values, list) or not values or not all(isinstance(v, str) and v for v in values):
                        errors.append(f"{location}.mobile.{key}: expected non-empty string array")
                _allowed(mobile, ["routes", "entry_points", "implementation"], f"{location}.mobile", errors)
                _required(mobile, ["routes", "entry_points", "implementation"], f"{location}.mobile", errors)
            scope = _expect_object(cap.get("scope"), f"{location}.scope", errors)
            if scope is not None:
                _required(scope, ["kind", "visibility"], f"{location}.scope", errors)
                if cid != "auth.login" and ("public" in (scope.get("kind"), scope.get("visibility"))
                        or (isinstance(cap.get("roles"), list) and "anonymous" in cap["roles"])
                        or (isinstance(cap.get("permissions"), list) and "public" in cap["permissions"])):
                    errors.append(f"{location}: private capability cannot become public")
            offline = _expect_object(cap.get("offline"), f"{location}.offline", errors)
            if offline is not None:
                _required(offline, ["read", "mutation", "reconnect"], f"{location}.offline", errors)
                if cap.get("mutation") in {"local_first", "outbox_replay"} and (
                    offline.get("mutation") != "queue" or offline.get("reconnect") not in {"resume", "replay_outbox"}
                    or (cap.get("persistence") not in {"sqlite_and_outbox", "outbox"}
                        and not (cid == "operations.aoidots_resident" and cap.get("persistence") == "async_storage_cache"))
                ):
                    errors.append(f"{location}: local edits require durable scoped replay")
                if cap.get("mutation") == "direct_online" and offline.get("mutation") == "queue":
                    errors.append(f"{location}: online operation cannot be queued for replay")
            for key in ("roles", "permissions"):
                values = cap.get(key)
                if isinstance(values, list) and (not all(isinstance(v, str) and v for v in values)
                                                or len(set(values)) != len(values)):
                    errors.append(f"{location}.{key}: expected unique role or permission names")
            for key in ("roles", "permissions", "acceptance"):
                if not isinstance(cap.get(key), list) or not cap.get(key):
                    errors.append(f"{location}.{key}: expected non-empty array")
    return errors


def _operation_index(openapi: Mapping[str, Any], errors: list[str]) -> dict[str, tuple[str, str]]:
    paths = openapi.get("paths")
    if not isinstance(paths, dict):
        errors.append("OpenAPI.paths: expected object")
        return {}
    operation_index: dict[str, tuple[str, str]] = {}
    for path, path_item in sorted(paths.items()):
        if not isinstance(path_item, dict):
            continue
        for method, operation in sorted(path_item.items()):
            method_upper = method.upper()
            if method_upper not in _HTTP_METHODS or not isinstance(operation, dict):
                continue
            operation_id = operation.get("operationId")
            if not isinstance(operation_id, str) or not operation_id:
                errors.append(f"OpenAPI {method_upper} {path}: missing operationId")
                continue
            if operation_id in operation_index:
                old_method, old_path = operation_index[operation_id]
                errors.append(
                    f"OpenAPI operationId {operation_id!r} is duplicated at "
                    f"{old_method} {old_path} and {method_upper} {path}"
                )
            else:
                operation_index[operation_id] = (method_upper, path)
    return operation_index


def _iter_route_values(value: Any, location: str = "$") -> Iterable[tuple[str, str]]:
    if isinstance(value, dict):
        for key, child in value.items():
            if key in _ROUTE_KEYS and isinstance(child, str):
                yield location + "." + key, child
            yield from _iter_route_values(child, f"{location}.{key}")
    elif isinstance(value, list):
        for i, child in enumerate(value):
            yield from _iter_route_values(child, f"{location}[{i}]")


def _physical_mobile_routes(repo_root: Path) -> set[str] | None:
    app_root = repo_root / "mobile" / "src" / "app"
    if not app_root.is_dir():
        return None
    result: set[str] = set()
    for source in app_root.rglob("*"):
        if not source.is_file() or source.suffix not in {".ts", ".tsx"}:
            continue
        rel_parts = source.relative_to(app_root).parts
        if "__tests__" in rel_parts or source.stem == "_layout":
            continue
        # +native-intent is declared as a deep-link system entry in the
        # Product Contract. Other Expo Router special files are not screens.
        # Keep unknown '+' files visible so a typo cannot disappear silently.
        if (
            (len(rel_parts) == 1 and source.stem == "+html")
            or source.stem == "+not-found"
            or source.stem.endswith("+api")
            or source.stem.endswith("+middleware")
        ):
            continue
        result.add(source.relative_to(app_root).with_suffix("").as_posix())
    return result


_KOTLIN_ROOT = Path("apps/mobile/app/src/main/java/com/aoitalk/mobile")
_TEST_ROOT = Path("apps/mobile/app/src/test/java/com/aoitalk/mobile")
_ANDROID_PREFIX = _KOTLIN_ROOT.as_posix() + "/"
_TEST_METHOD = re.compile(
    r"(?m)^[ \t]*@(?:org\.junit\.)?Test(?:\([^\n]*\))?\s+(?:public\s+)?fun\s+([a-zA-Z_]\w*)\s*\("
)
_SITE = re.compile(r"(?:[a-zA-Z_]\w*/)*[a-zA-Z_]\w*\.kt#[a-zA-Z_]\w*", re.ASCII)
_SOURCE_TOKEN = re.compile(
    r'""".*?"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|(?P<comment>//[^\n]*|/\*.*?\*/)', re.S
)
_DECLARATION = re.compile(
    r"^(?P<indent>[ \t]*)(?:(?:internal|public|private|protected|override|suspend|inline|data|open|abstract|sealed)\s+)*"
    r"(?:fun\s+(?:<[^>\n]+>\s+)?(?:[A-Za-z0-9_<>]+\.)?|class\s+|object\s+|const\s+val\s+)(?P<name>[A-Za-z_]\w*)\b", re.M
)


def _kotlin_code(text: str) -> str:
    """Ignore comments while preserving URL and template literals verbatim."""
    return _SOURCE_TOKEN.sub(
        lambda m: "\n" * m.group().count("\n") if m.lastgroup == "comment" else m.group(), text
    )


def _kotlin_body(text: str, name: str) -> str:
    """Select the declared owner, including nested local functions, never sibling declarations."""
    code = _SOURCE_TOKEN.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), text)
    declarations = list(_DECLARATION.finditer(code))
    for index, declaration in enumerate(declarations):
        if declaration["name"] != name:
            continue
        indent = len(declaration["indent"])
        end = next((other.start() for other in declarations[index + 1:] if len(other["indent"]) <= indent), len(text))
        return text[declaration.start():end]
    return ""


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _android_shell(shell: str, navigation: Mapping[str, Any], android: dict, errors: list[str]) -> None:
    """Navigation 3 top-level keys can own several logical detail screens."""
    def keys(name: str) -> list[str]:
        match = re.search(rf"\bval\s+{name}\s*=\s*linkedMapOf\((.*?)\)", shell, re.S)
        return re.findall(r'"([\w-]+)"\s+to\b', match[1]) if match else []

    tabs = keys("primaryTabs")
    if tabs != navigation.get("tabs") or tabs != ["today", "chat", "tasks", "docs", "filer", "apps"]:
        errors.append(f"android bottom-tab order or membership changed: {tabs}")
    drawer = keys("entries")
    routes = android["routes"]
    for entry in navigation.get("entry_points", []):
        if not isinstance(entry, dict) or entry.get("kind") not in {"sidebar", "tab"}:
            continue
        target = routes.get(entry.get("target"))
        if not isinstance(target, dict):
            continue
        destinations = tabs if entry["kind"] == "tab" else drawer
        if target.get("destination") not in destinations:
            errors.append(f"android entry {entry.get('id')!r} missing from {entry['kind']}")

    dispatch = re.search(r"when\s*\(\s*key\.substringBefore\('/'\)\s*\)\s*\{(.*?)\n\s*}\s*\n\s*}", shell, re.S)
    branches: dict[str, str] = {}
    if dispatch:
        rows = list(re.finditer(r'(?m)^\s*((?:"[\w-]+"\s*,\s*)*"[\w-]+")\s*->', dispatch[1]))
        for index, row in enumerate(rows):
            end = rows[index + 1].start() if index + 1 < len(rows) else len(dispatch[1])
            for key in re.findall(r'"([\w-]+)"', row[1]):
                if key in branches:
                    errors.append(f"android duplicate destination {key!r}")
                branches[key] = dispatch[1][row.end():end]
    actual = set(branches)
    expected = set(android["destinations"])
    for key in sorted(actual - expected):
        errors.append(f"android orphan destination {key!r}")
    used = {route.get("destination") for route in routes.values() if isinstance(route, dict)
            and isinstance(route.get("destination"), str)}
    for key in sorted(expected - used):
        errors.append(f"android destination {key!r} has no product route")
    for key, site in android["destinations"].items():
        name = str(site).partition("#")[2]
        if key not in branches or not re.search(rf"\b{re.escape(name)}\s*\(", branches[key]):
            errors.append(f"android destination {key!r} is not dispatched to {name!r}")


def _android_manifest(root: Path, errors: list[str]) -> None:
    manifest = root / "apps/mobile/app/src/release/AndroidManifest.xml"
    try:
        tree = ET.parse(manifest)
    except (ET.ParseError, OSError):
        errors.append("android release intent manifest is missing or invalid")
        return
    ns = "{http://schemas.android.com/apk/res/android}"
    intents = [intent for activity in tree.findall("application/activity")
               if activity.get(ns + "name") == ".MainActivity" for intent in activity.findall("intent-filter")
               if any(action.get(ns + "name") == "android.intent.action.VIEW" for action in intent.findall("action"))
               and any(category.get(ns + "name") == "android.intent.category.BROWSABLE"
                       for category in intent.findall("category"))]
    # Android dispatches both exact paths and the registered Expo prefix.
    # The application validates the exact callback path and state separately.
    def endpoint(item):
        paths = [item.get(ns + name) for name in ("path", "pathPrefix", "pathPattern", "pathAdvancedPattern")
                 if item.get(ns + name) is not None]
        if len(paths) > 1 or item.get(ns + "pathPattern") or item.get(ns + "pathAdvancedPattern"):
            errors.append("android Gateway callback has ambiguous paths")
        return item.get(ns + "scheme"), item.get(ns + "host"), (paths[0] if paths else None)

    endpoints = {endpoint(item) for intent in intents for item in intent.findall("data")}
    verified = {endpoint(item) for intent in intents if intent.get(ns + "autoVerify") == "true"
                for item in intent.findall("data")}
    if ("https", "az-vnetspace.com", "/.gateway/mobile/callback/aoitalk") not in verified:
        errors.append("android authenticated Gateway callback missing")
    if ("aoitalk", None, None) not in endpoints:
        errors.append("android aoitalk scheme missing")
    try:
        release = _read_json(root / "apps/mobile/release.json")
        baseline = _read_json(root / "mobile/app.json")
        if release["applicationId"] != baseline["expo"]["android"]["package"]:
            errors.append("android applicationId differs from the installed Expo package")
        signer = release["certificateSha256"]
        if not isinstance(signer, str) or not re.fullmatch(r"[0-9a-f]{64}", signer):
            errors.append("android release signing certificate is invalid")
    except (KeyError, TypeError, ContractValidationError):
        errors.append("android release identity is missing")


def _android_features(root: Path, errors: list[str]) -> None:
    """Check the declarations that gate device behavior outside Compose."""
    manifest = root / "apps/mobile/app/src/main/AndroidManifest.xml"
    try:
        tree = ET.parse(manifest)
    except (ET.ParseError, OSError):
        errors.append("android main manifest is missing or invalid")
        return
    ns = "{http://schemas.android.com/apk/res/android}"
    permissions = {node.get(ns + "name") for node in tree.findall("uses-permission")}
    for suffix in ("INTERNET", "POST_NOTIFICATIONS", "RECEIVE_BOOT_COMPLETED", "RECORD_AUDIO", "REQUEST_INSTALL_PACKAGES"):
        if f"android.permission.{suffix}" not in permissions:
            errors.append(f"android main manifest: missing permission {suffix}")
    application = tree.find("application")
    if application is None or application.get(ns + "allowBackup") != "false":
        errors.append("android main manifest: backup policy missing")
    receivers = [node for node in tree.findall("application/receiver")
                 if node.get(ns + "name") == ".notifications.TaskReminderReceiver"]
    if len(receivers) != 1 or receivers[0].get(ns + "exported") != "false":
        errors.append("android reminder receiver must be private")
    else:
        actions = {node.get(ns + "name") for node in receivers[0].findall("intent-filter/action")}
        for name in ("BOOT_COMPLETED", "MY_PACKAGE_REPLACED", "TIME_SET", "TIMEZONE_CHANGED"):
            if "android.intent.action." + name not in actions:
                errors.append(f"android reminder receiver: missing {name}")
    providers = [node for node in tree.findall("application/provider")
                 if node.get(ns + "authorities") == "${applicationId}.updates"]
    if (len(providers) != 1 or providers[0].get(ns + "name") != "androidx.core.content.FileProvider"
            or providers[0].get(ns + "exported") != "false"
            or providers[0].get(ns + "grantUriPermissions") != "true"):
        errors.append("android update provider must be private and scoped to the application")


def _android_errors(contract: Mapping[str, Any], operations: dict[str, tuple[str, str]],
                    root: Path | None) -> list[str]:
    """Validate the independent Android binding for every public identity in the baseline."""
    errors: list[str] = []
    android = _expect_object(contract.get("android"), "$.android", errors)
    if android is None:
        return errors
    sections = ("destinations", "routes", "entry_points", "capabilities", "operations")
    _allowed(android, sections, "$.android", errors)
    if any(not isinstance(android.get(section), dict) or not android[section] for section in sections):
        return ["$.android: destinations, routes, entry_points, capabilities and operations are required"]
    navigation = contract.get("navigation")
    if not isinstance(navigation, dict):
        return errors
    caps = contract.get("capabilities")
    if not isinstance(caps, list):
        return errors
    indexes = {
        "routes": navigation.get("routes"), "entry_points": navigation.get("entry_points"),
        "capabilities": caps,
        "operations": [op for cap in caps if isinstance(cap, dict) and isinstance(cap.get("operations"), list)
                       for op in cap["operations"]],
    }
    for section, rows in indexes.items():
        field = "operation_id" if section == "operations" else "id"
        declared = {item[field] for item in (rows or []) if isinstance(item, dict) and isinstance(item.get(field), str)}
        bound = set(android[section])
        for ident in sorted(declared - bound):
            errors.append(f"android.{section}: no binding for {ident!r}")
        for ident in sorted(bound - declared):
            errors.append(f"android.{section}: orphan binding {ident!r}")

    kotlin: dict[str, str] = {}
    invoked: set[str] = set()
    if root is not None:
        package = root / _KOTLIN_ROOT
        if not package.is_dir() or not package.resolve().is_relative_to(root.resolve()):
            errors.append(f"android source root not found or not owned: {_KOTLIN_ROOT}")
        else:
            for source in package.rglob("*.kt"):
                if not source.resolve().is_relative_to(package.resolve()):
                    errors.append(f"android source outside package: {source.name}")
                    continue
                kotlin[source.relative_to(package).as_posix()] = _kotlin_code(source.read_text(encoding="utf-8"))
        _android_manifest(root, errors)
        _android_features(root, errors)
        _android_shell(kotlin.get("AppShell.kt", ""), navigation, dict(android), errors)
        # Unreferenced functions and comments must not keep a removed detail screen green.
        executable = "\n".join(_DECLARATION.sub("", _SOURCE_TOKEN.sub(
            lambda m: re.sub(r"[^\n]", " ", m.group()), text
        )) for text in kotlin.values())
        invoked = set(re.findall(r"\b([a-zA-Z_]\w*)\s*\(", executable))
        invoked.update(re.findall(r"::\s*([a-zA-Z_]\w*)", executable))

    @cache
    def body(site: str) -> str:
        filename, _, symbol = site.partition("#")
        return _compact(_kotlin_body(kotlin.get(filename, ""), symbol))

    def inspect(section: str, name: str, anchor: Any) -> None:
        where = f"android.{section}.{name}"
        if not isinstance(anchor, dict):
            errors.append(f"{where}: invalid Kotlin binding")
            return
        keys = ["site", "requires"]
        api = ""
        if section == "routes":
            keys.append("destination")
            destination = anchor.get("destination")
            allowed = {"activity"} if name in {"root", "auth.login", "native-intent"} else set(android["destinations"])
            if not isinstance(destination, str) or destination not in allowed:
                errors.append(f"{where}: unknown Android destination {destination!r}")
        if section == "operations":
            keys += ["via", "reason"]
            via = anchor.get("via", name)
            if "via" in anchor or "reason" in anchor:
                if not isinstance(via, str) or via == name or not str(anchor.get("reason") or "").strip():
                    errors.append(f"{where}: replacement operation needs a reason and a distinct ID")
                    return
            if via not in operations:
                errors.append(f"{where}: operationId {via!r} is absent from OpenAPI")
            else:
                verb, route = operations[via]
                api = route.partition("{")[0]
                if (operations.get(name, ("", ""))[0] == "GET") != (verb == "GET"):
                    errors.append(f"{where}: replacement changes read/write boundary")
        _allowed(anchor, keys, where, errors)
        site = anchor.get("site")
        if not isinstance(site, str) or not _SITE.fullmatch(site):
            errors.append(f"{where}: invalid Kotlin site {site!r}")
            return
        markers = anchor.get("requires", [])
        if (not isinstance(markers, list) or not all(isinstance(v, str) and v.strip() for v in markers)
                or len(set(markers)) != len(markers)
                or (not markers and section in {"operations", "entry_points"})):
            errors.append(f"{where}: missing or invalid implementation evidence")
            return
        if section != "operations" and any("{api}" in marker for marker in markers):
            errors.append(f"{where}: API marker needs an operationId")
            return
        if root is None:
            return
        code = body(site)
        if not code:
            errors.append(f"{where}: missing Kotlin declaration {site}")
            return
        symbol = site.partition("#")[2]
        if section == "routes" and name != "root" and symbol not in invoked:
            errors.append(f"{where}: unreachable Kotlin screen {site}")
        if section == "routes" and anchor.get("destination") == "device":
            key = name.rsplit(".", 1)[-1]
            menu = kotlin.get("settings/NativeSettings.kt", "")
            ui = body("settings/NativeSettings.kt#NativeSettings")
            package = ".".join(site.split("/")[:-1])
            qualified = f"com.aoitalk.mobile.{package}.{symbol}"
            if (not any(f'"{key}"->{target}(' in ui for target in (symbol, qualified))
                    or not re.search(rf'"{re.escape(key)}"\s+to\b', menu)):
                errors.append(f"{where}: missing settings entry for {key!r}")
        for marker in markers:
            if _compact(marker.replace("{api}", api)) not in code:
                errors.append(f"{where}: {site} does not contain {marker!r}")

    for key, site in android["destinations"].items():
        inspect("destinations", key, {"site": site})
    for section in ("routes", "entry_points", "operations"):
        for key, binding in android[section].items():
            inspect(section, key, binding)
    for key, bindings in android["capabilities"].items():
        if not isinstance(bindings, list) or not bindings:
            errors.append(f"android.capabilities.{key}: implementation required")
            continue
        for binding in bindings:
            inspect("capabilities", key, binding)

    @cache
    def unit_cases(filename: str) -> set[str]:
        if root is None:
            return set()
        package = root / _TEST_ROOT
        source = package / filename
        if (not package.resolve().is_relative_to(root.resolve()) or
                not source.resolve().is_relative_to(package.resolve()) or not source.is_file()):
            return set()
        # Quoted examples and comments are not executable JUnit tests.
        code = _SOURCE_TOKEN.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), source.read_text(encoding="utf-8"))
        return set(_TEST_METHOD.findall(code))

    for cap in caps:
        if not isinstance(cap, dict) or not isinstance(cap.get("mobile"), dict):
            continue
        key = cap.get("id")
        source = cap["mobile"].get("implementation")
        compose = isinstance(source, str) and source.startswith(_ANDROID_PREFIX)
        if compose and isinstance(key, str):
            sites = android["capabilities"].get(key)
            if not isinstance(sites, list) or not any(
                isinstance(item, dict) and isinstance(item.get("site"), str)
                and item["site"].partition("#")[0] == source[len(_ANDROID_PREFIX):]
                and item.get("requires")
                for item in sites
            ):
                errors.append(f"android.capabilities.{key}: missing Compose implementation binding")
        cases = cap.get("acceptance")
        if not isinstance(cases, list):
            continue
        for case in cases:
            if not isinstance(case, dict) or (not compose and "android_test" not in case):
                continue
            target = case.get("android_test")
            where = f"android.acceptance.{key}.{case.get('id')}"
            if not isinstance(target, str) or not _SITE.fullmatch(target):
                errors.append(f"{where}: invalid or missing Android test")
                continue
            filename, _, method = target.partition("#")
            if root is not None and method not in unit_cases(filename):
                errors.append(f"{where}: missing JUnit test {target}")
    return errors


def validate_contract(
    contract: Mapping[str, Any],
    openapi: Mapping[str, Any],
    *,
    repo_root: Path | None = REPO_ROOT,
    check_routes: bool = True,
) -> list[str]:
    """Return deterministic validation errors (empty means PASS).

    ``repo_root=None`` disables filesystem checks, which is useful for focused
    unit tests.  OpenAPI and contract checks always run.
    """

    errors = _shape_errors(contract)
    navigation = contract.get("navigation") if isinstance(contract.get("navigation"), dict) else {}
    route_index = {
        item.get("id"): item
        for item in navigation.get("routes", [])
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    entry_index = {
        item.get("id"): item
        for item in navigation.get("entry_points", [])
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    operation_index = _operation_index(openapi, errors)
    errors.extend(_android_errors(contract, operation_index, repo_root if check_routes else None))

    if check_routes and repo_root is not None and route_index:
        physical_routes = _physical_mobile_routes(repo_root)
        if physical_routes is None:
            errors.append("Expo migration baseline mobile/src/app is missing")
        else:
            declared_paths = {
                route.get("path")
                for route in route_index.values()
                if isinstance(route.get("path"), str)
            }
            for path in sorted(physical_routes - declared_paths):
                errors.append(f"navigation orphan route: {path}")
            # Native-only routes have no Expo file. Their exact Kotlin site is checked above.
            android = contract.get("android")
            bindings = android.get("routes") if isinstance(android, dict) else None
            for rid, route in route_index.items():
                path = route.get("path")
                if not isinstance(path, str) or path in physical_routes:
                    continue
                binding = bindings.get(rid) if isinstance(bindings, dict) else None
                site = binding.get("site") if isinstance(binding, dict) else None
                if not path.endswith(".kt") or not isinstance(site, str) or site.partition("#")[0] != path:
                    errors.append(f"navigation route has no screen file: {path}")

    capabilities = contract.get("capabilities")
    if not isinstance(capabilities, list):
        capabilities = []
    for i, raw_capability in enumerate(capabilities):
        if not isinstance(raw_capability, dict):
            continue
        cid = raw_capability.get("id", f"#{i}")
        location = f"capability {cid!r}"
        cap_transport = raw_capability.get("transport")
        criticality = raw_capability.get("criticality")
        operations = raw_capability.get("operations")
        if not isinstance(operations, list):
            operations = []
        if criticality == "p0" and cap_transport == "next_bff":
            errors.append(f"{location}: critical transport cannot be next_bff")
        if criticality == "p0" and not operations and cap_transport != "local":
            errors.append(f"{location}: p0 capability must declare at least one API operation")
        declared_transports: set[str] = set()
        for op_index, raw_operation in enumerate(operations):
            if not isinstance(raw_operation, dict):
                errors.append(f"{location}.operations[{op_index}]: expected object")
                continue
            op_location = f"{location}.operations[{op_index}]"
            _allowed(raw_operation, ["operation_id", "transport", "method", "role"], op_location, errors)
            for route_location, route_value in _iter_route_values(raw_operation, op_location):
                errors.append(f"{route_location}: raw route is forbidden; reference operationId instead ({route_value!r})")
            operation_id = raw_operation.get("operation_id")
            transport = raw_operation.get("transport")
            if not isinstance(transport, str) or not isinstance(operation_id, str) or not operation_id:
                errors.append(f"{op_location}: operation_id and transport are required")
                continue
            declared_transports.add(transport)
            if raw_operation.get("method") not in _HTTP_METHODS and transport in {"axum", "sync"}:
                errors.append(f"{op_location}: explicit HTTP method required")
            if transport == "next_bff" and criticality == "p0":
                errors.append(f"{location}: critical operation {operation_id!r} uses next_bff")
            if transport in {"axum", "sync"}:
                if operation_id not in operation_index:
                    errors.append(f"{location}: operationId {operation_id!r} is absent from OpenAPI")
                expected_method = raw_operation.get("method")
                if expected_method in _HTTP_METHODS and operation_id in operation_index:
                    actual_method, _ = operation_index[operation_id]
                    if actual_method != expected_method:
                        errors.append(
                            f"{location}: operationId {operation_id!r} method mismatch "
                            f"(contract={expected_method}, openapi={actual_method})"
                        )
                if transport == "sync" and operation_id in operation_index:
                    _, path = operation_index[operation_id]
                    if not path.startswith("/api/sync/"):
                        errors.append(f"{location}: sync operation {operation_id!r} is not under /api/sync/")
            elif transport == "local" and operation_id:
                errors.append(f"{location}: local operation must not carry operationId")
            elif transport not in {"local", "external", "next_bff", "axum", "sync"}:
                errors.append(f"{location}: unknown transport {transport!r}")
        if operations and cap_transport not in declared_transports:
            errors.append(
                f"{location}: capability transport {cap_transport!r} does not match operation transports "
                f"{sorted(declared_transports)!r}"
            )
        if len(declared_transports) > 1 and cap_transport not in declared_transports:
            errors.append(f"{location}: mixed transports require capability transport to be one of them")

        mobile = raw_capability.get("mobile")
        if isinstance(mobile, dict):
            routes = mobile.get("routes")
            entries = mobile.get("entry_points")
            implementation = mobile.get("implementation")
            if isinstance(routes, list):
                for rid in routes:
                    if rid not in route_index:
                        errors.append(f"{location}: unknown mobile route {rid!r}")
            if isinstance(entries, list):
                for eid in entries:
                    if eid not in entry_index:
                        errors.append(f"{location}: unknown mobile entry point {eid!r}")
                if not entries:
                    errors.append(f"{location}: capability must have at least one entry point")
            if isinstance(routes, list) and isinstance(entries, list) and route_index and entry_index:
                reachable = False
                for rid in routes:
                    route = route_index.get(rid)
                    if not route:
                        continue
                    route_entries = set(route.get("entry_points") or [])
                    if route_entries.intersection(entries):
                        reachable = True
                        break
                    for eid in entries:
                        entry = entry_index.get(eid)
                        if entry and entry.get("target") == rid:
                            reachable = True
                            break
                if not reachable:
                    errors.append(f"{location}: no declared entry point reaches a capability route")
            if not isinstance(implementation, str) or not implementation:
                errors.append(f"{location}: missing Mobile implementation")
            else:
                compose = implementation.startswith(_ANDROID_PREFIX)
                base = _KOTLIN_ROOT if compose else Path("mobile/src")
                relative = Path(implementation)
                if (not relative.is_relative_to(base) or ".." in relative.parts
                        or relative.as_posix() != implementation
                        or (compose and relative.suffix != ".kt")):
                    errors.append(f"{location}: invalid Mobile implementation: {implementation}")
                elif repo_root is not None:
                    path = repo_root / relative
                    if (not path.resolve().is_relative_to((repo_root / base).resolve())
                            or not path.resolve().is_relative_to(repo_root.resolve()) or not path.is_file()):
                        errors.append(f"{location}: implementation file does not exist: {implementation}")

        scope = raw_capability.get("scope")
        if isinstance(scope, dict):
            _allowed(
                scope,
                ["kind", "visibility", "project_parameter", "space_parameter", "notes"],
                f"{location}.scope",
                errors,
            )
            scope_kind = scope.get("kind")
            visibility = scope.get("visibility")
            if scope_kind not in {"public", "auth_user"} and visibility == "public":
                errors.append(f"{location}: scoped capability cannot declare public visibility")
            if scope_kind in {"project", "space", "space_project", "conversation", "task"} and visibility == "auth_user":
                errors.append(f"{location}: resource capability must declare ACL visibility, not auth_user")

        offline = raw_capability.get("offline")
        if isinstance(offline, dict):
            _allowed(offline, ["read", "mutation", "reconnect"], f"{location}.offline", errors)

        acceptance = raw_capability.get("acceptance")
        if isinstance(acceptance, list):
            _unique_ids(acceptance, f"{location}.acceptance", errors)
            for acceptance_index, scenario in enumerate(acceptance):
                if isinstance(scenario, dict):
                    for key in ("given", "when", "then"):
                        _string(scenario.get(key), f"{location}.acceptance[{acceptance_index}].{key}", errors)
                    _allowed(
                        scenario,
                        ["id", "given", "when", "then", "android_test"],
                        f"{location}.acceptance[{acceptance_index}]",
                        errors,
                    )

        if criticality == "p0" and raw_capability.get("transport") == "next_bff":
            errors.append(f"{location}: p0 transport next_bff is forbidden")

        # API references may only contain operationId/transport metadata.  A
        # route-like key anywhere in a capability (outside the explicit
        # mobile.routes registry) is a contract authoring error.
        for route_location, route_value in _iter_route_values(raw_capability, location):
            if ".mobile.routes" not in route_location:
                errors.append(
                    f"{route_location}: raw route is forbidden; reference operationId instead ({route_value!r})"
                )

    return sorted(set(errors))


def validate_or_raise(contract: Mapping[str, Any], openapi: Mapping[str, Any], **kwargs: Any) -> None:
    errors = validate_contract(contract, openapi, **kwargs)
    if errors:
        raise ContractValidationError("Mobile Product Contract validation failed:\n- " + "\n- ".join(errors))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate AoiTalk Mobile Product Contract")
    parser.add_argument("--contract", type=Path, default=DEFAULT_CONTRACT)
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    parser.add_argument("--openapi", type=Path, default=DEFAULT_OPENAPI)
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--skip-route-files", action="store_true", help="skip Android and Expo physical source checks (structure only)")
    args = parser.parse_args(argv)

    try:
        contract = _read_json(args.contract)
        # Read the schema even though the dependency-free structural check is
        # authoritative here; a malformed schema must fail the gate as well.
        _read_json(args.schema)
        openapi = read_openapi(args.openapi)
        errors = validate_contract(
            contract,
            openapi,
            repo_root=args.repo_root,
            check_routes=not args.skip_route_files,
        )
    except ContractValidationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if errors:
        print("Mobile Product Contract: FAIL", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print(
        ("Mobile Product Contract: STRUCTURE ONLY " if args.skip_route_files else "Mobile Product Contract: STATIC PASS ") +
        f"({len(contract.get('capabilities', []))} capabilities, "
        f"{len(contract.get('navigation', {}).get('routes', []))} routes, "
        f"{len(contract['android']['operations'])} operations, "
        f"{sum(len(cap['acceptance']) for cap in contract['capabilities'])} scenarios)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
