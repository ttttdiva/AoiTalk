r"""Audit Vellium test mappings. This checks source identities, never test success.

python scripts/check_vellium_coverage.py --source D:\tool\vellium --inventory
Omit --inventory to list every unresolved in-scope case and exit nonzero.
"""

import argparse
import ast
import io
import json
import re
import subprocess
import tarfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = Path("engineering/vellium-test-coverage.json")
REVISION = "49be0c0b3bf6c82b7bd429059db486c9a884d233"
# Restricted to Vitest syntax in this immutable revision. Fail on unparsed declarations.
DECL = re.compile(r"^[ \t]*(it)(?=[.(])", re.MULTILINE)
TITLE = re.compile(
    r"""it(?:\.each\((?P<table>\[.*?\])(?: as const)?\)|\.skipIf\([^\n]+?\))?"""
    r"""\((?P<title>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')\s*,""",
    re.DOTALL,
)


def cases(content: str) -> list[str]:
    result = []
    for start in DECL.finditer(content):
        match = TITLE.match(content, start.start(1))
        if match is None:
            raise ValueError(f"unrecognized test at offset {start.start()}")
        title = ast.literal_eval(match["title"])
        table = match["table"]
        if table is None:
            result.append(title)
        elif table.startswith("[\n"):
            labels = re.findall(r'^\s*\["([^"]+)",', table, re.MULTILINE)
            if len(labels) != 3:
                raise ValueError(f"unexpected parameter table for {title}")
            result.extend(title % label for label in labels)
        else:
            result.extend(title % label for label in json.loads(table))
    if not result or len(result) != len(set(result)):
        raise ValueError("missing or ambiguous test names")
    return result


def originals(source: Path) -> dict[str, list[str]]:
    # Read committed blobs in memory. Ignore local edits and never execute the original suite.
    archive = subprocess.check_output(
        ["git", "-C", str(source), "archive", REVISION, "server"],
        cwd=ROOT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    files = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for item in tar:
            if item.isfile() and item.name.endswith(".test.ts"):
                stream = tar.extractfile(item)
                if stream is None:
                    raise ValueError(item.name)
                try:
                    files[item.name] = cases(
                        stream.read().decode("utf-8").replace("\r\n", "\n")
                    )
                except ValueError as exc:
                    raise ValueError(f"{item.name}: {exc}") from exc
    return files


def check_rust(reference: str, root: Path) -> None:
    relative, symbol = reference.split("::")
    path = (root / relative).resolve()
    if (
        not path.is_relative_to(root)
        or path.suffix != ".rs"
        or not symbol.isidentifier()
    ):
        raise ValueError(f"invalid Rust reference: {reference}")
    pattern = rf"(?m)^\s*#\[test\]\s+fn\s+{re.escape(symbol)}\s*\("
    if len(re.findall(pattern, path.read_text(encoding="utf-8"))) != 1:
        raise ValueError(f"missing or ambiguous #[test]: {reference}")


def check_host(reference: str, root: Path) -> None:
    relative, symbol = reference.split("::")
    path = (root / relative).resolve()
    if not path.is_relative_to(root / "tests") or path.suffix != ".py" or not symbol.startswith("test_"):
        raise ValueError(f"invalid host test: {reference}")
    module = ast.parse(path.read_text(encoding="utf-8"))
    cases = [node for node in module.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if sum(node.name == symbol for node in cases) != 1:
        raise ValueError(f"missing or ambiguous host test: {reference}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", type=Path, required=True, help="Vellium Git checkout"
    )
    parser.add_argument(
        "--inventory", action="store_true", help="validate mappings only"
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="AoiTalk checkout containing the Rust tests and coverage contract",
    )
    parser.add_argument(
        "--contract",
        type=Path,
        help="Audit this contract instead of the checkout's copy",
    )
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    manifest = args.contract or root / CONTRACT
    source = originals(args.source)
    contract = json.loads(manifest.read_text(encoding="utf-8"))
    files = contract["files"]
    if (
        contract["revision"] != REVISION
        or set(files) != set(source)
        or len(source) != 87
    ):
        raise ValueError(
            f"revision or source file mismatch: {set(files) ^ set(source)}"
        )
    scopes = Counter()
    counts = Counter()
    pending = []
    for path, names in source.items():
        entry = files[path]
        excluded = entry.get("excluded", [])
        targets = entry.get("targets", {})
        if len(excluded) != len(set(excluded)) or set(excluded).intersection(targets):
            raise ValueError(f"overlapping test scopes: {path}")
        if set(names) != set(excluded).union(targets):
            raise ValueError(f"source case mismatch: {path}")
        scope = (
            "mixed" if excluded and targets else "excluded" if excluded else "target"
        )
        if scope != entry["scope"] or (excluded and not entry.get("reason")):
            raise ValueError(f"inconsistent scope: {path}")
        scopes[scope] += 1
        counts["excluded"] += len(excluded)
        for name, port in targets.items():
            status = "unmapped"
            if port is not None:
                check_rust(port["rust"], root)
                if "extra_rust" in port:
                    check_rust(port["extra_rust"], root)
                for key in ("host", "extra_host"):
                    if key in port:
                        check_host(port[key], root)
                status = "partial" if port.get("remaining") else "mapped"
            counts[status] += 1
            if status != "mapped":
                pending.append(f"{status}: {path} :: {name}")
    print(
        f"files={len(source)} {dict(scopes)} cases={sum(counts.values())} {dict(counts)}"
    )
    if not args.inventory and pending:
        print("\n".join(pending))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
