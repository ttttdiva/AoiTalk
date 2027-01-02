#!/usr/bin/env python3
"""
Axum とドメイン宣言による OpenAPI スキーマを frontend/openapi.json へ出力するスクリプト。

サーバーを起動せずに ``WebChatServer`` を実体化し、
``app.openapi()`` から得たスキーマを決定論的（キー順ソート）に整形して書き出す。
これにより backend の型変更を frontend の型生成（openapi-typescript）へ伝搬でき、
出力の差分検知（drift 検知）にも利用できる。

使い方（リポジトリルートで実行）:

    venv\\Scripts\\python.exe scripts/generate_openapi.py

生成後の TS 型再生成:

    cd frontend && npm run typegen

共有の契約は、任意モジュール(会話の担当)が足す経路を含まない。その分は
contracts/openapi/characters.json に分けて書き出し、個人版の画面と端末アプリの検査だけが読む。
"""
from __future__ import annotations

import argparse
import json
import logging
import secrets
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# ── リポジトリルートを import パスへ追加 ──
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# 共有 OpenAPI の従来ファイル名を維持する。frontend/mobile の生成物はこのファイルから派生する。
CANONICAL_OUTPUT_PATH = REPO_ROOT / "contracts" / "openapi" / "fastapi.json"
# 既存 frontend パイプラインとの互換出力（内容は共有正本と同一）。
FRONTEND_OUTPUT_PATH = REPO_ROOT / "frontend" / "openapi.json"
# 個人版の機能が足す分(経路と、そこから参照する型)。配布版には含めない。
PERSONAL_OUTPUT_PATH = REPO_ROOT / "contracts" / "openapi" / "personal-features.json"
# 任意モジュールが足す経路と型だけの契約。配布版には含めない。
MODULE_OUTPUT_PATH = REPO_ROOT / "contracts" / "openapi" / "characters.json"


def verify_schema_operation_coverage(candidate: dict, baseline: dict) -> None:
    """Fail closed if a full generated schema omits a baseline HTTP operation.

    This compares schema objects only; it does not load configuration or I/O.
    It does not by itself prove request/response schemas are equivalent.
    """
    methods = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}

    def operations(schema: dict) -> set[tuple[str, str]]:
        paths = schema.get("paths")
        if not isinstance(paths, dict):
            raise ValueError("OpenAPI paths must be an object")
        result: set[tuple[str, str]] = set()
        for path, item in paths.items():
            if not isinstance(path, str) or not isinstance(item, dict):
                raise ValueError("OpenAPI path item must be an object")
            result.update((path, method) for method in methods if method in item)
        return result

    missing = sorted(operations(baseline) - operations(candidate))
    if missing:
        raise ValueError(f"Generated OpenAPI omits {len(missing)} baseline operations")

# 実体化を軽くするため、DB 接続やバックグラウンド処理を伴う副作用は
# ライフスパン（起動時）に閉じ込められている。ここでは app を構築するだけで
# lifespan は起動しないため、ルート登録だけが行われる。


def build_app():
    """Build the route registry without migration, credential loading or worker startup."""
    previous = logging.root.manager.disable
    previous_dotenv = os.environ.get("PYTHON_DOTENV_DISABLED")
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    logging.disable(logging.WARNING)
    try:
        from src.api.server import create_web_interface
        from src.config_defaults import load_default_config

        class ContractConfig:
            def __init__(self):
                self.root_dir = REPO_ROOT
                self.config = load_default_config()
                # The live app requires a signing key. No credentials from a
                # developer checkout are used when exporting a schema.
                self.config.setdefault("web_interface", {}).setdefault("auth", {})[
                    "secret"
                ] = secrets.token_urlsafe(48)

            def get(self, key, default=None):
                value = self.config
                for part in key.split("."):
                    if not isinstance(value, dict) or part not in value:
                        return default
                    value = value[part]
                return value

        config = ContractConfig()
        return create_web_interface(config, character_name="schema").get_app()
    finally:
        logging.disable(previous)
        if previous_dotenv is None:
            os.environ.pop("PYTHON_DOTENV_DISABLED", None)
        else:
            os.environ["PYTHON_DOTENV_DISABLED"] = previous_dotenv


def sort_keys(value):
    """dict のキーを再帰的にソートして決定論的な出力にする。

    list は順序が意味を持つ（paths の並び等ではなく配列値）ため順序を保持する。
    ただし要素内の dict は再帰的にソートする。
    """
    if isinstance(value, dict):
        return {key: sort_keys(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [sort_keys(item) for item in value]
    return value


def _write_schema(path: Path, schema: dict) -> None:
    """Write one deterministic JSON artifact."""

    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True)
    path.write_text(text + "\n", encoding="utf-8", newline="\n")


def module_contract(full: dict, shared: dict) -> dict:
    """共有の契約に無い操作と、その操作が参照する型だけを取り出す。"""
    paths = {}
    for path, item in full.get("paths", {}).items():
        common = shared.get("paths", {}).get(path, {})
        extra = {method: op for method, op in item.items() if method not in common}
        if extra:
            paths[path] = extra
    schemas = full.get("components", {}).get("schemas", {})
    needed: set[str] = set()
    pending: list = [paths]
    while pending:
        value = pending.pop()
        if isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, dict):
            ref = value.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
                name = ref.rsplit("/", 1)[1]
                if name not in needed:
                    needed.add(name)
                    pending.append(schemas[name])
            pending.extend(value.values())
    result = {key: value for key, value in full.items() if key not in ("paths", "components")}
    result["paths"] = paths
    result["components"] = {"schemas": {name: schemas[name] for name in needed}}
    return sort_keys(result)


def _personal_schema() -> dict:
    """個人版の機能を読み込んだ仕様書を、別 process で作る(登録口の除外を混ぜないため)。"""
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / "full.json"
        subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--include-personal", "--output", str(target)],
            cwd=REPO_ROOT, check=True, stdout=subprocess.DEVNULL,
        )
        return json.loads(target.read_text(encoding="utf-8"))


def write_module_contract(output: Path) -> int:
    """任意モジュールも登録した app を組み立て、共有の契約との差分を書き出す。"""
    from src import feature_modules, special_routes

    special_routes.exclude_from_shared_contract()
    # 個人版の機能(feature_modules)の経路は personal-features.json 側に書くので混ぜない。
    feature_modules.exclude_from_shared_contract()
    full = sort_keys(build_app().openapi())
    shared = json.loads(CANONICAL_OUTPUT_PATH.read_text(encoding="utf-8"))
    contract = module_contract(full, shared)
    if not contract["paths"]:
        print("任意モジュールの経路はありません。")
        return 0
    _write_schema(output, contract)
    print(f"Module OpenAPI schema written to {output} ({len(contract['paths'])} paths)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "AoiTalk OpenAPI を共有契約へ出力する（frontend/mobile の型生成は "
            "contracts/openapi/fastapi.json を入力にする）。"
        )
    )
    parser.add_argument(
        "--canonical-only",
        action="store_true",
        help="共有正本 contracts/openapi/fastapi.json のみ更新する",
    )
    parser.add_argument(
        "--frontend-only",
        action="store_true",
        help="互換 frontend/openapi.json のみ更新する",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="指定した単一出力先へ書き出す（--canonical-only/--frontend-only と併用不可）",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        help="既存のOpenAPI JSONと比較し、HTTP操作の欠落があれば出力前に中止する",
    )
    parser.add_argument(
        "--include-personal",
        action="store_true",
        help="個人版の機能も含めた仕様書を作る(--output と併用する)",
    )
    parser.add_argument(
        "--module-only",
        action="store_true",
        help="任意モジュール分の contracts/openapi/characters.json だけを、現在の共有正本との差分で更新する",
    )
    args = parser.parse_args(argv)
    if args.include_personal and args.output is None:
        parser.error("--include-personal は --output と同時に指定してください")
    if args.module_only:
        output = args.output or MODULE_OUTPUT_PATH
        return write_module_contract(output if output.is_absolute() else REPO_ROOT / output)
    if args.canonical_only and args.frontend_only:
        parser.error("--canonical-only と --frontend-only は同時指定できません")
    if args.output is not None and (args.canonical_only or args.frontend_only):
        parser.error("--output は --canonical-only/--frontend-only と同時指定できません")

    from src import feature_modules, persona_slot, special_routes

    # 個人版だけの特別経路・会話の担当・機能は、配布版と共有する契約に含めない。
    special_routes.exclude_from_shared_contract()
    persona_slot.exclude_from_shared_contract()
    if not args.include_personal:
        feature_modules.exclude_from_shared_contract()
    app = build_app()

    schema = app.openapi()
    schema = sort_keys(schema)

    if args.baseline is not None:
        baseline_path = args.baseline if args.baseline.is_absolute() else REPO_ROOT / args.baseline
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        verify_schema_operation_coverage(schema, baseline)

    path_count = len(schema.get("paths", {}))
    if args.output is not None:
        outputs = [args.output if args.output.is_absolute() else REPO_ROOT / args.output]
    elif args.canonical_only:
        outputs = [CANONICAL_OUTPUT_PATH]
    elif args.frontend_only:
        outputs = [FRONTEND_OUTPUT_PATH]
    else:
        # Default keeps the historical frontend command working while making
        # the canonical artifact available to both native clients.
        outputs = [CANONICAL_OUTPUT_PATH, FRONTEND_OUTPUT_PATH]
    for output in outputs:
        _write_schema(output, schema)
        print(f"OpenAPI schema written to {output} ({path_count} paths)")
    if args.output is None and not args.frontend_only:
        fragment = module_contract(_personal_schema(), schema)
        # 個人版の機能を持たない配布では何も書かない。
        if fragment["paths"]:
            _write_schema(PERSONAL_OUTPUT_PATH, fragment)
            print(f"OpenAPI schema written to {PERSONAL_OUTPUT_PATH} ({len(fragment['paths'])} paths)")
    if CANONICAL_OUTPUT_PATH in outputs:
        # 登録内容はプロセス内で切り替えられないため、別プロセスで組み立てる。
        subprocess.run([sys.executable, str(Path(__file__).resolve()), "--module-only"], check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
