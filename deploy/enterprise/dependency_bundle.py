#!/usr/bin/env python3
"""Package and reuse the Enterprise dependency ZIP, separate from the source ZIP.

The dependency ZIP is named after its dependency_key (dependency_set) and has a
receipt next to it. A release that only changes source finds that ZIP, verifies
every byte again and binds it; a changed lockfile, Dockerfile, pin or backend
selection needs a new one; a modified ZIP is refused, never silently replaced.

resolve  reuse a ZIP, or package freshly produced inputs (exit 3: produce first)
check    confirm that a final handoff and its dependency ZIP belong together
prove    re-run the no-network build of this source on an existing ZIP
"""
from __future__ import annotations

import sys
sys.dont_write_bytecode = True  # Never mutate the checksum-bound source/release.

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import zipfile

from dependency_set import DependencySetError, dependency_key, differences, normalize_backends
from enterprise_release_common import (
    ContractError, atomic_json, hash_file, no_links, read_json, tree_digest, write_zip,
)
from produce_offline_inputs import (
    DOCUMENT, DOCUMENT_VERSION, inspect_source, offline_contract, prove_with_source,
    source_identity, verify_proof,
)

RECEIPT_FORMAT = "enterprise-dependency-receipt"
RECEIPT_VERSION = 1
REBUILD_EXIT = 3


def _prefix(manifest: dict) -> str:
    descriptor = manifest.get("offline_producer") or {}
    prefix = str(descriptor.get("archive_prefix", ""))
    if descriptor.get("version") != 1 or not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", prefix):
        raise ContractError("handoff lacks the official producer contract")
    return prefix


def archive_name(prefix: str, key: str) -> str:
    return f"{prefix}_Enterprise_Dependencies_{key[:16]}.zip"


def receipt_path(archive: Path) -> Path:
    return archive.with_name(archive.stem + ".receipt.json")


def read_receipt(archive: Path) -> dict:
    path = receipt_path(archive)
    if not path.is_file():
        raise ContractError(f"dependency ZIP has no receipt: {path.name}")
    receipt = read_json(path)
    if (receipt.get("format") != RECEIPT_FORMAT or receipt.get("version") != RECEIPT_VERSION
            or receipt.get("companion_archive") != archive.name):
        raise ContractError("dependency ZIP receipt is unsupported or belongs to another file")
    return receipt


def target(handoff: Path, backends=None) -> dict:
    """What this handoff needs from a dependency ZIP."""
    manifest, source = inspect_source(handoff)
    try:
        backends = normalize_backends(backends)
    except DependencySetError as exc:
        raise ContractError(str(exc)) from None
    identity = source_identity(source, manifest, backends)
    return {"manifest": manifest, "source": source, "backends": backends, "identity": identity,
            "key": dependency_key(identity), "prefix": _prefix(manifest)}


def _publish_file(source: Path, destination: Path) -> None:
    if destination.exists():
        raise ContractError(f"refusing to replace an existing file: {destination.name}")
    os.rename(source, destination)


def pack(inputs: Path, output: Path, prefix: str) -> Path:
    """Write the ZIP and its receipt for a verified dependency input root."""
    document = read_json(inputs / DOCUMENT)
    key = str(document.get("dependency_key", ""))
    if document.get("version") != DOCUMENT_VERSION or not re.fullmatch(r"[0-9a-f]{64}", key):
        raise ContractError("dependency input root has no dependency_key")
    output.mkdir(parents=True, exist_ok=True)
    archive = output / archive_name(prefix, key)
    if archive.exists():
        raise ContractError(f"a dependency ZIP already exists for this dependency set: {archive.name}")
    partial = output / f".{archive.name}.{secrets.token_hex(8)}.partial"
    try:
        write_zip(inputs, partial)
        receipt = {
            "format": RECEIPT_FORMAT, "version": RECEIPT_VERSION, "dependency_key": key,
            "dependency_inputs": document["dependency_inputs"], "companion_archive": archive.name,
            "companion_sha256": hash_file(partial), "manifest_sha256": hash_file(inputs / DOCUMENT),
            "produced_from": document["produced_from"],
        }
        _publish_file(partial, archive)
        try:
            atomic_json(receipt_path(archive), receipt)
        except BaseException:
            archive.unlink()  # Ours: published a moment ago and unusable without a receipt.
            raise
    finally:
        partial.unlink(missing_ok=True)
    return archive


def check_reusable(archive: Path, need: dict, work_parent: Path, *, verifier=None, hydrator=None) -> dict:
    """Verify every byte of a ZIP against this handoff and return its offline_build."""
    if verifier is None or hydrator is None:
        from offline_inputs import hydrate_archive, verify_companion
        verifier = verifier or verify_companion
        hydrator = hydrator or hydrate_archive
    archive = no_links(archive)
    if not archive.is_file():
        raise ContractError(f"dependency ZIP is missing: {archive.name}")
    receipt = read_receipt(archive)
    if receipt.get("dependency_key") != need["key"]:
        reasons = differences(receipt.get("dependency_inputs"), need["identity"]) or ["dependency_key differs"]
        raise ContractError("dependency ZIP was built for different dependencies: " + "; ".join(reasons))
    digest = hash_file(archive)
    if digest != receipt.get("companion_sha256"):
        raise ContractError("dependency ZIP was modified: SHA256 does not match its receipt")
    manifest, source = need["manifest"], need["source"]
    work_parent.mkdir(parents=True, exist_ok=True)
    # Beside the output: the hydrated tree is far too large for an OS temp directory.
    with tempfile.TemporaryDirectory(prefix=".enterprise-dependency-check-", dir=work_parent) as raw:
        work = Path(raw)
        root = work / "inputs"
        hydrator(archive, root)
        if hash_file(root / DOCUMENT) != receipt.get("manifest_sha256"):
            raise ContractError("dependency ZIP manifest does not match its receipt")
        verify_proof(root, manifest, source)
        document = read_json(root / DOCUMENT)
        contract = offline_contract(
            manifest.get("offline_build"), source, root, document, mode="external-directory",
            source_commit=manifest["source_commit"], companion_archive=archive.name, companion_sha256=digest,
        )
        shutil.copytree(source, work / "source")
        atomic_json(work / "bundle-manifest.json", dict(manifest, offline_build=contract))
        verifier(root, work / "bundle-manifest.json", archive=archive)
    return contract


def _result(decision: str, need: dict, archive: Path, contract: dict, reasons: list[str]) -> dict:
    proven = read_receipt(archive)["produced_from"]["source_commit"]
    return {
        "decision": decision, "reasons": reasons, "dependency_key": need["key"],
        "backends": need["backends"], "companion": archive.name, "companion_path": str(archive),
        "receipt_path": str(receipt_path(archive)), "offline_build": contract,
        "proven_source_commit": proven,
        "proven_for_this_source": proven == need["manifest"]["source_commit"],
    }


def _rebuild_reasons(output: Path, need: dict) -> list[str]:
    """Explain the decision against the newest ZIP previously built here."""
    receipts = []
    if output.is_dir():
        receipts = sorted(output.glob(f"{need['prefix']}_Enterprise_Dependencies_*.receipt.json"),
                          key=lambda path: (path.stat().st_mtime_ns, path.name))
    if not receipts:
        return ["no dependency ZIP has been built in this output directory"]
    previous = read_json(receipts[-1]).get("dependency_inputs")
    return differences(previous, need["identity"]) or ["the recorded dependency ZIP is missing"]


def resolve(handoff: Path, output: Path, *, dependency_zip: Path | None = None, inputs: Path | None = None,
            backends=None, verifier=None, hydrator=None) -> dict:
    """Reuse the matching dependency ZIP, package new inputs, or ask for them."""
    need = target(handoff, backends)
    output = no_links(output)
    checks = {"verifier": verifier, "hydrator": hydrator}
    if dependency_zip is not None:
        # An explicitly named ZIP is either usable or refused; never replaced.
        archive = no_links(dependency_zip)
        return _result("reused", need, archive, check_reusable(archive, need, output, **checks), [])
    archive = output / archive_name(need["prefix"], need["key"])
    if archive.exists():
        return _result("reused", need, archive, check_reusable(archive, need, output, **checks), [])
    reasons = _rebuild_reasons(output, need)
    if inputs is None:
        return {"decision": "rebuild-required", "reasons": reasons,
                "dependency_key": need["key"], "backends": need["backends"]}
    inputs = no_links(inputs)
    verify_proof(inputs, need["manifest"], need["source"])
    archive = pack(inputs, output, need["prefix"])
    try:
        contract = check_reusable(archive, need, output, **checks)
    except BaseException:
        # A ZIP that fails its own verification must not be found by the next run.
        archive.unlink()
        receipt_path(archive).unlink(missing_ok=True)
        raise
    return _result("packed", need, archive, contract, reasons)


def check(handoff: Path, archive: Path) -> dict:
    """Cheap final consistency check of a published handoff and dependency ZIP."""
    offline = read_json(handoff).get("offline_build") or {}
    if offline.get("enabled") is not True or offline.get("version") != DOCUMENT_VERSION:
        raise ContractError("handoff does not select a dependency ZIP")
    need = target(handoff, offline.get("backends"))
    if offline.get("dependency_key") != need["key"] or offline.get("backends") != need["backends"]:
        raise ContractError("handoff dependency_key does not match its own source and pins")
    if offline.get("source_commit") != need["manifest"]["source_commit"]:
        raise ContractError("handoff dependency contract names another source commit")
    if offline.get("source_tree_sha256") != tree_digest(need["source"]):
        raise ContractError("handoff source tree changed after the dependency contract was written")
    archive = no_links(archive)
    if not archive.is_file() or archive.name != offline.get("companion_archive"):
        raise ContractError("dependency ZIP name does not match the handoff")
    if hash_file(archive) != offline.get("companion_sha256"):
        raise ContractError("dependency ZIP SHA256 does not match the handoff")
    return {"status": "ok", "dependency_key": need["key"], "companion": archive.name}


def prove(handoff: Path, archive: Path, work_parent: Path, *, docker=None, hydrator=None) -> dict:
    """Build this source with --network=none from the ZIP's inputs (needs Docker)."""
    if hydrator is None:
        from offline_inputs import hydrate_archive as hydrator
    need = target(handoff, read_receipt(archive)["dependency_inputs"].get("backends"))
    check_reusable(archive, need, work_parent, hydrator=hydrator)
    with tempfile.TemporaryDirectory(prefix=".enterprise-dependency-prove-", dir=work_parent) as raw:
        root = Path(raw) / "inputs"
        hydrator(no_links(archive), root)
        prove_with_source(root, handoff, docker=docker)
    return {"status": "proven", "dependency_key": need["key"],
            "source_commit": need["manifest"]["source_commit"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    resolver = sub.add_parser("resolve")
    resolver.add_argument("--handoff", required=True, type=Path, help="bundle-manifest.json beside source/")
    resolver.add_argument("--output", required=True, type=Path, help="directory that keeps dependency ZIPs")
    resolver.add_argument("--dependency-zip", type=Path)
    resolver.add_argument("--inputs", type=Path, help="freshly produced input root to package")
    resolver.add_argument("--backend", action="append", dest="backends")
    for name in ("check", "prove"):
        command = sub.add_parser(name)
        command.add_argument("--handoff", required=True, type=Path)
        command.add_argument("--dependency-zip", required=True, type=Path)
        if name == "prove":
            command.add_argument("--work", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "resolve":
            result = resolve(args.handoff, args.output, dependency_zip=args.dependency_zip,
                             inputs=args.inputs, backends=args.backends)
        elif args.command == "check":
            result = check(args.handoff, args.dependency_zip)
        else:
            result = prove(args.handoff, args.dependency_zip, args.work)
    except ValueError as exc:  # ContractError and OfflineInputError carry safe, authored messages.
        parser.exit(1, f"Enterprise dependency ZIP rejected: {exc}\n")
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Enterprise dependency ZIP failed: {type(exc).__name__}\n")
    print(json.dumps(result, sort_keys=True))
    return REBUILD_EXIT if result.get("decision") == "rebuild-required" else 0


if __name__ == "__main__":
    raise SystemExit(main())
