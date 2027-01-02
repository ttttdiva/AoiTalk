"""Vendor 41's Decision client into another repository, or verify that copy.

    python scripts/sync_decision_client.py --target D:/Dev/48_EventMonitor --write
    python scripts/sync_decision_client.py --target D:/Dev/48_EventMonitor --check
    python scripts/sync_decision_client.py --build-dist <empty-dir>

The source of truth is ``src/decision_client`` in this repository. The copy lands in
``<target>/vendor/aoitalk_decision`` with ``VERSION`` and ``MANIFEST.sha256``; never edit it
by hand. ``--check`` writes nothing and exits 1 on any drift. ``--build-dist`` produces the
self-contained distribution (package + INSTALL.md + dist.json) used before a version is
published. Standard library only; it does not import the rest of 41.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "decision_client"
DEFAULT_DEST = Path("vendor") / "aoitalk_decision"
PACKAGE = "aoitalk_decision"


def _vendor():
    spec = importlib.util.spec_from_file_location("_decision_vendor", SOURCE / "vendor.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def build_dist(destination: Path) -> dict:
    vendor = _vendor()
    if destination.exists() and any(destination.iterdir()):
        raise SystemExit(f"distribution directory must be empty: {destination}")
    package = destination / PACKAGE
    vendor.update(SOURCE, package)
    version = vendor.version_of(package)
    manifest = (package / vendor.MANIFEST).read_bytes()
    info = {
        "package": PACKAGE,
        "version": version,
        "contract": 1,
        "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
        "files": len(vendor.read_manifest(package)),
        "python": ">=3.10",
        "dependencies": [],
    }
    (destination / "dist.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8", newline="\n")
    (destination / "INSTALL.md").write_text(
        f"""# aoitalk_decision {version}

Copy the `{PACKAGE}` directory to `<repo>/vendor/{PACKAGE}` (replace the whole directory), add
`vendor/` to `sys.path`, then:

    from {PACKAGE} import DecisionClient

Verify without 41: `python -m {PACKAGE}.vendor check --dir vendor/{PACKAGE}` (run from `vendor/`).
Update from a newer source: `python -m {PACKAGE}.vendor update --from <source> --dir vendor/{PACKAGE}`.
Do not edit the copied files. Python >= 3.10, standard library only.
""",
        encoding="utf-8",
        newline="\n",
    )
    return info


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", type=Path, help="repository root that vendors the client")
    parser.add_argument("--dest", type=Path, default=DEFAULT_DEST, help="vendor directory relative to --target")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="refresh the vendored copy")
    mode.add_argument("--check", action="store_true", help="verify the copy against this repository (no writes)")
    mode.add_argument("--build-dist", type=Path, metavar="DIR", help="write a self-contained distribution")
    args = parser.parse_args(argv)
    if args.build_dist is not None:
        print(json.dumps(build_dist(args.build_dist), indent=2))
        return 0
    if args.target is None:
        parser.error("--target is required with --write/--check")
    vendor = _vendor()
    destination = args.target / args.dest
    if args.write:
        for line in vendor.update(SOURCE, destination) or ["already up to date"]:
            print(line)
        print(f"{destination} -> {vendor.version_of(destination)}")
        return 0
    problems = vendor.check(destination) + vendor.compare(SOURCE, destination)
    for problem in dict.fromkeys(problems):
        print(problem, file=sys.stderr)
    print(("clean " if not problems else "DRIFT ") + f"{destination} (source {vendor.version_of(SOURCE)})")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
