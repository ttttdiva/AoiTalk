#!/usr/bin/env python3
"""Bind an authenticated source handoff to its dependency ZIP.

This connected-PC interface needs no private repository checkout and no custom
OfflineInputRoot. The original ZIP is never modified. A dependency ZIP from an
earlier release is reused (--dependency-zip) while the dependency definitions
are unchanged; otherwise the inputs are collected and packaged here. The
ordinary release builder calls dependency_bundle in its own staging tree.
"""
from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import zipfile

from enterprise_release_common import (
    BLOCK, ContractError, atomic_json, hash_file, no_links, preflight_publication, publish_directory,
    relative_path, verify_checksums, write_checksums, write_zip,
)
import dependency_bundle
from produce_offline_inputs import collect, inspect_source, verify_completed_inputs
import release_guide


MAX_SOURCE_BYTES = 8 * 1024**3
MAX_SOURCE_ENTRIES = 20_000


def authenticated_copy(source: Path, destination: Path, expected: str) -> None:
    if not re.fullmatch(r'[0-9a-f]{64}', expected):
        raise ContractError('trusted source handoff SHA256 is required')
    no_links(source)
    if not source.is_file() or source.stat().st_size > MAX_SOURCE_BYTES:
        raise ContractError('source handoff ZIP is not a regular file')
    digest = hashlib.sha256()
    with source.open('rb') as incoming, destination.open('xb') as output:
        for block in iter(lambda: incoming.read(BLOCK), b''):
            digest.update(block)
            output.write(block)
        output.flush()
        os.fsync(output.fileno())
    os.chmod(destination, 0o600)
    if digest.hexdigest() != expected:
        raise ContractError('source handoff SHA256 does not match the trusted delivery')


def extract_source(archive: Path, destination: Path) -> None:
    no_links(destination)
    if destination.exists():
        raise ContractError('handoff extraction destination must be new')
    with zipfile.ZipFile(archive) as bundle:
        entries = bundle.infolist()
        if not entries or len(entries) > MAX_SOURCE_ENTRIES:
            raise ContractError('handoff ZIP entry count is invalid')
        seen, files, total = set(), set(), 0
        for entry in entries:
            name = relative_path(entry.filename[:-1] if entry.is_dir() else entry.filename)
            key = name.casefold()
            mode = stat.S_IFMT(entry.external_attr >> 16)
            if key in seen or entry.flag_bits & 1 or mode not in {0, stat.S_IFDIR, stat.S_IFREG}:
                raise ContractError('handoff ZIP has duplicate, encrypted, linked or special entries')
            if (entry.is_dir() and mode == stat.S_IFREG) or (not entry.is_dir() and mode == stat.S_IFDIR):
                raise ContractError('handoff ZIP entry type is inconsistent')
            seen.add(key)
            if not entry.is_dir():
                files.add(key)
                total += entry.file_size
        if total > MAX_SOURCE_BYTES:
            raise ContractError('source ZIP exceeds the canonical 8GiB limit')
        for name in seen:
            parts = name.split('/')
            if any('/'.join(parts[:i]) in files for i in range(1, len(parts))):
                raise ContractError('handoff ZIP file is also a parent directory')
        if not {'bundle-manifest.json', 'sha256sums'}.issubset(files):
            raise ContractError('handoff ZIP lacks manifest/checksums')
        destination.mkdir(mode=0o700)
        for entry in entries:
            path = destination / entry.filename
            path.parent.mkdir(parents=True, exist_ok=True)
            if entry.is_dir():
                path.mkdir(exist_ok=True)
            else:
                with bundle.open(entry) as incoming, path.open('xb') as output:
                    shutil.copyfileobj(incoming, output, BLOCK)
                os.chmod(path, 0o600)
    verify_checksums(destination)


def finalize(archive: Path, expected_sha256: str, destination: Path, *, collector=None, verifier=None, hydrator=None,
             blob_cache: Path | None = None, resume_inputs: Path | None = None, dependency_zip: Path | None = None,
             backends=None, previous_handoff: Path | None = None) -> dict:
    destination = no_links(destination)
    if sum(value is not None for value in (resume_inputs, blob_cache, dependency_zip)) > 1:
        raise ContractError('offline input root, OCI blob cache and dependency ZIP are mutually exclusive')
    if resume_inputs is not None:
        resume_inputs = no_links(resume_inputs)
        if resume_inputs == destination or resume_inputs in destination.parents or destination in resume_inputs.parents:
            raise ContractError('offline input root must not overlap release output')
    if destination.exists():
        raise ContractError('release output must be a new directory')
    destination.parent.mkdir(parents=True, exist_ok=True)
    preflight_publication(destination.parent)
    # Test doubles are injectable in the Python API only; the public CLI has
    # no skip-proof or skip-validator option. A completed checkpoint must pass
    # the same source/proof/consumer validation again; the OCI byte cache still
    # cannot change any pin, source binding, dependency resolution or proof.
    # Keep failed acquisition cache outside this finalizer's disposable staging.
    collector = collector or partial(collect, failure_cache_parent=destination.parent)
    staging = Path(tempfile.mkdtemp(prefix='.enterprise-release-', dir=destination.parent))
    checkpoint = None
    published = False
    try:
        snapshot = staging / 'authenticated-source.zip'
        authenticated_copy(archive, snapshot, expected_sha256.lower())
        handoff = staging / 'handoff'
        extract_source(snapshot, handoff)
        manifest_path = handoff / 'bundle-manifest.json'
        manifest, source = inspect_source(manifest_path)
        descriptor = manifest.get('offline_producer', {})
        prefix = str(descriptor.get('archive_prefix', ''))
        if descriptor.get('version') != 1 or not re.fullmatch(r'[A-Za-z][A-Za-z0-9]*', prefix):
            raise ContractError('handoff lacks the official standalone producer contract')
        original_offline = manifest.get('offline_build', {})
        if original_offline.get('mode') != 'none' or original_offline.get('enabled') is not False:
            raise ContractError('already-bound releases must reuse their original companion, not be regenerated')
        output = staging / 'complete'
        output.mkdir(mode=0o700)
        checks = {'verifier': verifier, 'hydrator': hydrator}
        options = {'backends': backends} if backends else {}
        if dependency_zip is not None:
            # Reuse: verified in place, never copied, never regenerated.
            bound = dependency_bundle.resolve(manifest_path, output, dependency_zip=dependency_zip,
                                              **options, **checks)
        else:
            if resume_inputs is not None:
                inputs = resume_inputs
                verify_completed_inputs(inputs, manifest_path)
            else:
                # This private owned container is outside disposable packaging
                # staging. Even a failed input publication leaves its completed
                # producer stage recoverable without another multi-GiB copy.
                checkpoint = Path(tempfile.mkdtemp(prefix='.enterprise-input-checkpoint-', dir=destination.parent))
                inputs = checkpoint / 'inputs'
                if blob_cache is not None:
                    collector(manifest_path, inputs, blob_cache=blob_cache, **options)
                else:
                    collector(manifest_path, inputs, **options)
            # A collector return value is not sufficient: resolve re-reads the
            # proof and runs the canonical consumer on the packaged bytes.
            bound = dependency_bundle.resolve(manifest_path, output, inputs=inputs, **options, **checks)
        commit = manifest['source_commit']
        handoff_name = f'{prefix}_Enterprise_Handoff_{commit}.zip'
        manifest['offline_build'] = bound['offline_build']
        atomic_json(manifest_path, manifest)
        release_guide.write(handoff, previous=previous_handoff)
        write_checksums(handoff)
        target = output / handoff_name
        write_zip(handoff, target)
        # Verify the transport, not merely the staging tree. This also ensures
        # that the manifest checksum and dependency binding survive packaging.
        roundtrip = staging / 'roundtrip'
        extract_source(target, roundtrip)
        companion = Path(bound['companion_path'])
        dependency_bundle.check(roundtrip / 'bundle-manifest.json', companion)
        reused = bound['decision'] == 'reused'
        receipt = {'format': 'enterprise-offline-release-capsule', 'version': 2,
                   'status': 'complete', 'source_commit': commit,
                   'dependency_key': bound['dependency_key'], 'backends': bound['backends'],
                   'handoff': {'file': handoff_name, 'sha256': hash_file(target)},
                   'companion': {'file': companion.name, 'sha256': hash_file(companion), 'reused': reused}}
        atomic_json(output / 'release-capsule.json', receipt)
        publish_directory(output, destination)
        published = True
        return receipt
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        if checkpoint is not None:
            if published:
                shutil.rmtree(checkpoint, ignore_errors=True)
            elif checkpoint.exists():
                # Early acquisition failures leave only an empty owned wrapper
                # after the producer retains its untrusted OCI byte cache.
                try:
                    checkpoint.rmdir()
                except OSError:
                    print(f"[Enterprise producer] Input checkpoint container retained: {checkpoint}",
                          file=sys.stderr, flush=True)
                    try:
                        for candidate in sorted(checkpoint.iterdir()):
                            if candidate.is_dir() and (candidate / 'offline-build-manifest.json').is_file():
                                print(f"[Enterprise producer] Resume candidate (revalidation required): {candidate}",
                                      file=sys.stderr, flush=True)
                    except OSError:
                        # The known container path is sufficient to recover;
                        # diagnostics must not replace the original failure.
                        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--handoff-zip', type=Path, required=True)
    parser.add_argument('--expected-sha256', required=True)
    parser.add_argument('--output', type=Path, required=True)
    reuse = parser.add_mutually_exclusive_group()
    reuse.add_argument('--oci-blob-cache', type=Path,
                       help='optional read-only previous producer directory; all reused OCI bytes are re-verified and the full offline build remains mandatory')
    reuse.add_argument('--offline-input-root', type=Path,
                       help='read-only completed input checkpoint; its dependency binding, full payload and existing offline proof are revalidated before packaging')
    reuse.add_argument('--dependency-zip', type=Path,
                       help='reuse the dependency ZIP of an earlier release; refused unless its dependencies match and it is unmodified')
    parser.add_argument('--backend', action='append', dest='backends',
                        help='inference backend whose image the dependency ZIP must carry (default: external only)')
    parser.add_argument('--previous-handoff', type=Path,
                        help='previous source handoff ZIP, used to describe changes in release-notes.json')
    args = parser.parse_args()
    try:
        receipt = finalize(args.handoff_zip, args.expected_sha256, args.output, blob_cache=args.oci_blob_cache,
                           resume_inputs=args.offline_input_root, dependency_zip=args.dependency_zip,
                           backends=args.backends, previous_handoff=args.previous_handoff)
    except (ContractError, OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        parser.exit(1, f'Enterprise standalone producer failed: {type(exc).__name__}: {exc}\n')
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
