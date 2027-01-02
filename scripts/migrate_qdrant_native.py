"""Migrate Qdrant collections from a loopback source to a loopback native target.

Same-host, same-version (1.16.3) snapshot transfer. The script never starts
or stops any Qdrant service and never touches the production WSL/Docker
instance except through its loopback REST API; both endpoints must be
loopback (127.0.0.1 / ::1 / localhost) and different from each other.

Default mode is a read-only plan: no snapshot is created, no file is
written, nothing is transferred. ``transfer`` needs ``--execute``.
The generic ``cutover`` is unsupported and is refused before stopping
anything: the owned live source dies with AoiTalk, so a cutover from it
cannot succeed, and a single lease check cannot cover a multi-minute
download/recover. The final cold cutover (protected cold copy /
verification / CAS / restore) is serialized dots-side; this script does
not stop AoiTalk or switch any database.

Measured behaviour from dots' independent hot rehearsal (all 5
collections, 509,523 points, snapshot total 8,465,068,032 bytes):
- A ~4.23 GiB media snapshot upload/restore took ~409 s, so snapshot
  operations use a 900 s timeout and an uncertain result is always
  re-verified against the live target instead of assumed.
- A first restore logged 3 gridstore map index path-not-found lines on a
  small collection; the log is never ignored unconditionally. The final
  receipt records matching lines and still requires schema + optimizer
  verification to pass.

Snapshot files are streamed (never loaded fully into RAM) directly into
the target collection's snapshots directory, then restored with the
snapshot name. A receipt (JSON, atomic write) records size/SHA256,
exact counts, config, optimizer state, payload schema, is_empty
aggregate counts, aliases, and log findings, so a later run can resume
instead of re-transferring.
"""
from __future__ import annotations

import argparse
import calendar
import hashlib
import http.client
import json
import os
import sys
import time
import urllib.parse
import uuid
from pathlib import Path

SNAPSHOT_TIMEOUT_SECONDS = 900.0
METADATA_TIMEOUT_SECONDS = 30.0
POLL_INTERVAL_SECONDS = 5.0
RESTORE_DEADLINE_SECONDS = 900.0
CHUNK_SIZE = 1024 * 1024
QDRANT_VERSION = "1.16.3"


class QdrantMigrationError(RuntimeError):
    pass


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _require_loopback(url: str, *, label: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "http":
        raise QdrantMigrationError(f"{label}はloopbackのhttp URLで指定してください: {url}")
    if parsed.username is not None or parsed.password is not None:
        raise QdrantMigrationError(f"{label}にuserinfoを含めないでください: {url}")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise QdrantMigrationError(f"{label}にpath/query/fragmentを含めないでください: {url}")
    host = parsed.hostname
    if host == "localhost":
        # "localhost" and "127.0.0.1" are the same endpoint; normalize so
        # a textual difference cannot bypass the same-endpoint check.
        host = "127.0.0.1"
    if host not in ("127.0.0.1", "::1"):
        raise QdrantMigrationError(f"{label}はloopbackのhttp URLで指定してください: {url}")
    port = parsed.port or 80
    if host == "::1":
        return f"http://[{host}]:{port}"
    return f"http://{host}:{port}"


class QdrantClient:
    """Minimal stdlib client for one loopback Qdrant instance."""

    def __init__(self, base_url: str, *, timeout: float = METADATA_TIMEOUT_SECONDS) -> None:
        self.base_url = _require_loopback(base_url, label="Qdrant endpoint")
        parsed = urllib.parse.urlparse(self.base_url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 80
        self.timeout = timeout

    def _request(
        self, method: str, path: str, body: dict | None = None, *, timeout: float | None = None,
    ) -> dict:
        payload = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        # Snapshot operations take minutes on multi-gigabyte collections;
        # the 900 s constant must actually reach the connection, not stay
        # a declaration while the default 30 s timeout applies.
        connection = http.client.HTTPConnection(
            self.host, self.port, timeout=self.timeout if timeout is None else timeout,
        )
        try:
            connection.request(method, path, body=payload, headers=headers)
            response = connection.getresponse()
            data = response.read()
        except OSError as exc:
            raise QdrantMigrationError(
                f"{self.base_url}{path}への{method}が失敗しました: {type(exc).__name__}"
            ) from exc
        finally:
            connection.close()
        if response.status == 404:
            raise _NotFound(f"{method} {path}が見つかりません")
        if response.status < 200 or response.status >= 300:
            raise QdrantMigrationError(
                f"{self.base_url}{path}への{method}がHTTP {response.status}を返しました: "
                f"{data[:200]!r}"
            )
        try:
            return json.loads(data or b"{}")
        except ValueError as exc:
            raise QdrantMigrationError(f"{self.base_url}{path}の応答がJSONではありません") from exc

    def get_info(self) -> dict:
        return self._request("GET", "/")

    def list_collections(self) -> list[str]:
        payload = self._request("GET", "/collections")
        return [item["name"] for item in payload["result"]["collections"]]

    def get_collection(self, name: str) -> dict:
        return self._request("GET", f"/collections/{name}")["result"]

    def create_snapshot(self, name: str) -> dict:
        return self._request(
            "POST", f"/collections/{name}/snapshots", {"wait": True},
            timeout=SNAPSHOT_TIMEOUT_SECONDS,
        )["result"]

    def list_snapshots(self, name: str) -> list[dict]:
        return self._request("GET", f"/collections/{name}/snapshots")["result"]

    def download_snapshot(self, name: str, snapshot: str, dest_path: Path) -> tuple[int, str]:
        """Stream a snapshot to dest_path; return (size, sha256).

        Bytes land in a dedicated temp file first and are placed with an
        exclusive hard link, so an unowned existing file is never
        overwritten and a partial download never poses as the snapshot.
        The temp name is unique per run (PID + random suffix) and is
        created with exclusive "xb", so an existing tmp (crashed run,
        concurrent run in the same process) is never overwritten and an
        unowned tmp is never touched; a collision is refused, not retried
        over someone else's file. Cleanup after a failure removes only
        the tmp this run created (owned flag): a failure before the
        exclusive open (connect error, non-200) leaves any foreign file
        sharing the tmp name untouched.
        """
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dest_path.with_name(
            f"{dest_path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        )
        connection = http.client.HTTPConnection(
            self.host, self.port, timeout=SNAPSHOT_TIMEOUT_SECONDS,
        )
        digest = hashlib.sha256()
        size = 0
        owned_tmp = False
        try:
            connection.request("GET", f"/collections/{name}/snapshots/{snapshot}")
            response = connection.getresponse()
            if response.status != 200:
                raise QdrantMigrationError(
                    f"snapshot {snapshot}のdownloadがHTTP {response.status}を返しました"
                )
            with open(tmp_path, "xb") as handle:
                # The tmp file is ours only from this exclusive open on;
                # a failure before it must never delete a foreign file
                # that happens to share the tmp name.
                owned_tmp = True
                while True:
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    handle.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
        except FileExistsError as exc:
            # The unique tmp name collided: refuse instead of touching
            # the unowned file.
            raise QdrantMigrationError(
                f"download用tmpが既に存在します: {tmp_path}"
            ) from exc
        except OSError as exc:
            if owned_tmp:
                tmp_path.unlink(missing_ok=True)
            raise QdrantMigrationError(
                f"snapshot {snapshot}のdownloadが中断しました: {type(exc).__name__}"
            ) from exc
        finally:
            connection.close()
        try:
            os.link(tmp_path, dest_path)
        except FileExistsError as exc:
            tmp_path.unlink(missing_ok=True)
            raise QdrantMigrationError(
                f"snapshot {dest_path} は既に存在します。上書きしません"
            ) from exc
        finally:
            tmp_path.unlink(missing_ok=True)
        return size, digest.hexdigest()

    def recover_snapshot(self, name: str, snapshot_path) -> None:
        # Qdrant 1.16.3 requires PUT (POST is not found) and rejects a bare
        # snapshot name as the location ("relative URL without a base").
        # The location must be an absolute file:// URI of a file the
        # target can read (the downloaded snapshot in its snapshots dir).
        # The recover body has no "wait" field; the caller polls until
        # the restored collection matches the source summary.
        if isinstance(snapshot_path, str) and snapshot_path.startswith("file://"):
            location = snapshot_path
        else:
            location = Path(snapshot_path).resolve().as_uri()
        self._request(
            "PUT", f"/collections/{name}/snapshots/recover",
            {"location": location, "priority": "snapshot"},
            timeout=SNAPSHOT_TIMEOUT_SECONDS,
        )

    def list_aliases(self) -> list[dict]:
        return self._request("GET", "/aliases")["result"]["aliases"]

    def create_alias(self, alias: str, collection: str) -> None:
        # Qdrant 1.16.3 serves alias updates at /collections/aliases
        # (POST /aliases is not found).
        self._request("POST", "/collections/aliases", {"actions": [
            {"create_alias": {"alias_name": alias, "collection_name": collection}},
        ]})

    def count_points(self, name: str, filter_: dict | None = None) -> int:
        body: dict = {"exact": True}
        if filter_ is not None:
            body["filter"] = filter_
        return self._request("POST", f"/collections/{name}/points/count", body)["result"]["count"]


class _NotFound(QdrantMigrationError):
    pass


def _collection_summary(client: QdrantClient, name: str) -> dict:
    info = client.get_collection(name)
    # GET points_count is an estimate; the exact count is the verification
    # value (POST /points/count with exact:true).
    return {
        "points_count": client.count_points(name),
        "status": info.get("status"),
        "optimizer_status": info.get("optimizer_status"),
        "config": info.get("config"),
        "payload_schema": info.get("payload_schema") or {},
    }


def _require_qdrant_version(client: QdrantClient, label: str) -> None:
    """Both endpoints must report the same 1.16.3 before any write."""
    try:
        info = client.get_info()
    except QdrantMigrationError as exc:
        raise QdrantMigrationError(f"{label}のversionを確認できません: {exc}") from exc
    version = info.get("version")
    if version != QDRANT_VERSION:
        raise QdrantMigrationError(
            f"{label}のQdrant versionが{version}です。{QDRANT_VERSION}が必要です"
        )


def _is_empty_counts(client: QdrantClient, name: str, fields: list[str]) -> dict[str, int]:
    counts = {}
    for field in sorted(fields):
        counts[field] = client.count_points(
            name, {"must": [{"is_empty": {"key": field}}]},
        )
    return counts


def _scan_target_log(log_path: Path | None, *, since: float) -> dict:
    """Collect gridstore error lines from the target log, restore-bounded.

    The lines are recorded, never silently ignored; verification still
    requires schema + optimizer to match. Matching is locale-independent:
    an ERROR-level gridstore line counts whether the OS message is
    English ("not found") or Japanese ("見つかりません"). Only lines
    from the restore window (timestamp >= since, when parseable) are
    counted; unparseable lines are kept so no evidence is dropped.
    The file is streamed, never read whole.
    """
    findings: dict = {"path": str(log_path) if log_path else None, "matches": 0, "samples": []}
    if log_path is None or not log_path.is_file():
        return findings
    try:
        handle = open(log_path, encoding="utf-8", errors="replace")
    except OSError:
        return findings
    with handle:
        for line in handle:
            lowered = line.lower()
            if "gridstore" not in lowered:
                continue
            if not (
                "error" in lowered
                or "not found" in lowered
                or "見つかりません" in lowered
                or "みつかりません" in lowered
            ):
                continue
            stamp = _log_timestamp_seconds(line)
            if stamp is not None and stamp < since:
                continue
            findings["matches"] += 1
            if len(findings["samples"]) < 5:
                findings["samples"].append(line[:500].rstrip("\n"))
    return findings


def _write_receipt(receipt_dir: Path, collection: str, receipt: dict) -> Path:
    """Atomically and durably write a receipt (fsync + tmp replace)."""
    receipt_dir.mkdir(parents=True, exist_ok=True)
    target = receipt_dir / f"{collection}.json"
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(receipt, ensure_ascii=False, indent=2))
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(target)
    return target


def _read_receipt(receipt_dir: Path, collection: str) -> dict | None:
    path = receipt_dir / f"{collection}.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise QdrantMigrationError(
            f"receipt {path} が壊れています。新規実行として扱いません: {exc}"
        ) from exc
    except OSError as exc:
        raise QdrantMigrationError(f"receipt {path} を読めません: {exc}") from exc


def _receipt_binding(source: QdrantClient, target: QdrantClient, target_storage: Path) -> dict:
    """The ownership identity of a receipt: endpoints + target storage."""
    return {
        "source_endpoint": source.base_url,
        "target_endpoint": target.base_url,
        "target_storage": str(Path(target_storage).resolve()),
    }


_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
# Superscript digits (U+00B9/U+00B2/U+00B3) fold onto the COM/LPT
# device names the same way plain digits do, so COM¹/LPT³ must be
# refused together with the plain COM1-9/LPT1-9 set.
_SUPERSCRIPT_DIGITS = str.maketrans({"¹": "1", "²": "2", "³": "3"})
# A status colour is a scheduling observation, not a correctness gate:
# green/grey/yellow are all acceptable, but an explicit error state
# (red, unknown, or anything unrecognised) is never verified.
_HEALTHY_STATUSES = frozenset({"green", "grey", "yellow"})


def _safe_windows_basename(name: str, *, label: str) -> str:
    """A name must be a safe single Windows basename.

    Collection names come from the source API / --collection and are used
    for the target snapshots directory and the receipt filename, so an
    unsafe name must be refused before any write. The same rule covers
    snapshot names. Rejected: empty, "."/"..", any path separator,
    colon (drive/ADS), the other Windows-illegal characters and control
    characters, a trailing dot or space (Windows silently strips them,
    so "docs." would resolve to "docs"), and Windows reserved device
    names (CON/PRN/AUX/NUL/COM1-9/LPT1-9, with or without an extension,
    including the superscript forms COM¹²³/LPT¹²³).
    """
    if not name or name in (".", ".."):
        raise QdrantMigrationError(f"安全でない{label}です: {name!r}")
    illegal = set('<>:"/\\|?*') | {chr(c) for c in range(0x20)}
    if any(c in illegal for c in name):
        raise QdrantMigrationError(f"安全でない{label}です: {name!r}")
    if name != name.rstrip(". "):
        raise QdrantMigrationError(f"安全でない{label}です: {name!r}")
    stem = name.split(".", 1)[0].upper().translate(_SUPERSCRIPT_DIGITS)
    if stem in _WINDOWS_RESERVED_NAMES:
        raise QdrantMigrationError(f"安全でない{label}です: {name!r}")
    return name


def _safe_snapshot_name(name: str) -> str:
    """A snapshot name must be a plain basename inside the target storage."""
    _safe_windows_basename(name, label="snapshot名")
    if Path(name).is_absolute():
        raise QdrantMigrationError(f"安全でないsnapshot名です: {name!r}")
    return name


def _check_status_not_error(summary: dict, *, label: str) -> None:
    """Refuse an explicit error state; green/grey/yellow are accepted."""
    status = summary.get("status")
    if status not in _HEALTHY_STATUSES:
        raise QdrantMigrationError(
            f"{label}のstatusが{status!r}です。error状態は検証しません"
        )


def _target_summary_or_none(target: QdrantClient, name: str) -> dict | None:
    try:
        return _collection_summary(target, name)
    except _NotFound:
        return None


def _check_source_unchanged(source_summary: dict, receipt: dict, name: str) -> None:
    recorded = receipt.get("source") or {}
    if (
        source_summary.get("points_count") != recorded.get("points_count")
        or source_summary.get("config") != recorded.get("config")
        or source_summary.get("payload_schema") != recorded.get("payload_schema")
    ):
        raise QdrantMigrationError(
            f"sourceのcollection {name} がreceipt作成後に変更されました。再転送はしません"
        )


def _check_target_matches_receipt(current: dict, receipt: dict, name: str) -> None:
    recorded = receipt.get("target") or {}
    if (
        current.get("points_count") != recorded.get("points_count")
        or current.get("config") != recorded.get("config")
        or current.get("payload_schema") != recorded.get("payload_schema")
        or current.get("optimizer_status") != "ok"
        or current.get("status") not in _HEALTHY_STATUSES
    ):
        raise QdrantMigrationError(
            f"targetのcollection {name} がreceiptと一致しません。再転送はしません"
        )


def _repair_missing_aliases(source: QdrantClient, target: QdrantClient, name: str) -> list[str]:
    """Re-create source aliases missing on the target (idempotent).

    An alias that exists on the target pointing at another collection is
    refused, never silently skipped: a moved alias is not a repair.
    """
    source_aliases = [
        a["alias_name"] for a in source.list_aliases() if a["collection_name"] == name
    ]
    target_aliases = {a["alias_name"]: a["collection_name"] for a in target.list_aliases()}
    repaired = []
    for alias in source_aliases:
        if alias in target_aliases and target_aliases[alias] != name:
            raise QdrantMigrationError(
                f"targetのalias {alias} は別collection {target_aliases[alias]} を指しています"
            )
        if alias not in target_aliases:
            target.create_alias(alias, name)
            repaired.append(alias)
    return repaired


def _check_aliases(source: QdrantClient, target: QdrantClient, name: str) -> list[str]:
    """Verify every source alias is on the target pointing at this collection.

    Read-only (no repair): a missing or moved alias fails verification.
    """
    source_aliases = [
        a["alias_name"] for a in source.list_aliases() if a["collection_name"] == name
    ]
    target_aliases = {a["alias_name"]: a["collection_name"] for a in target.list_aliases()}
    for alias in source_aliases:
        if alias not in target_aliases:
            raise QdrantMigrationError(f"targetにalias {alias} がありません")
        if target_aliases[alias] != name:
            raise QdrantMigrationError(
                f"targetのalias {alias} は別collection {target_aliases[alias]} を指しています"
            )
    return source_aliases


def _reverify_receipt(
    source: QdrantClient, target: QdrantClient, name: str,
    receipt: dict, source_summary: dict,
) -> list[str]:
    """Re-verify a verified receipt against the live endpoints.

    The same requirements as a new acceptance: the source is unchanged
    (points/config/schema/is_empty), the live target still matches the
    receipt (points/config/schema/optimizer/is_empty), and every source
    alias is present on the target pointing at this collection. A missing
    alias is re-created; a moved alias is refused. Returns the repaired
    alias names. A receipt without recorded is_empty counts cannot be
    re-verified and is refused.
    """
    _check_source_unchanged(source_summary, receipt, name)
    current = _target_summary_or_none(target, name)
    if current is None or (current.get("points_count") or 0) == 0:
        raise QdrantMigrationError(
            f"targetのcollection {name} がありません。再転送が必要です"
        )
    _check_target_matches_receipt(current, receipt, name)
    fields = sorted((source_summary["payload_schema"] or {}).keys())
    source_empty = _is_empty_counts(source, name, fields)
    target_empty = _is_empty_counts(target, name, fields)
    recorded_source = receipt.get("source") or {}
    recorded_target = receipt.get("target") or {}
    if recorded_source.get("is_empty_counts") is None or recorded_target.get("is_empty_counts") is None:
        raise QdrantMigrationError(
            f"receipt {name} にis_empty集計がありません。再検証できません"
        )
    if (
        source_empty != recorded_source["is_empty_counts"]
        or target_empty != recorded_target["is_empty_counts"]
    ):
        raise QdrantMigrationError(
            f"source/targetのis_empty集計がreceiptと一致しません"
        )
    return _repair_missing_aliases(source, target, name)


def build_plan(source: QdrantClient, target: QdrantClient, collections: list[str]) -> dict:
    """Read-only plan: no snapshot is created and nothing is written."""
    source_names = source.list_collections()
    target_names = target.list_collections()
    aliases = source.list_aliases()
    target_aliases = {item["alias_name"]: item["collection_name"] for item in target.list_aliases()}
    plan: dict = {"collections": {}, "aliases": aliases, "target_aliases": target_aliases}
    for name in collections:
        if name not in source_names:
            raise QdrantMigrationError(f"sourceにcollection {name} がありません")
        summary = _collection_summary(source, name)
        target_state = "missing"
        target_points = None
        if name in target_names:
            target_info = _collection_summary(target, name)
            target_points = target_info["points_count"]
            target_state = "empty" if target_points == 0 else "non-empty"
        plan["collections"][name] = {
            "source": summary,
            "target_state": target_state,
            "target_points_count": target_points,
            "aliases": [a["alias_name"] for a in aliases if a["collection_name"] == name],
        }
    return plan


def _wait_for_restore(
    target: QdrantClient, name: str, expected: dict, *, deadline: float | None = None,
) -> dict:
    """Poll until the restored collection matches the source summary.

    The match is exact points + optimizer ok. The status colour is not
    a gate: a grey source restored as yellow (paused optimizer) is
    healthy when the substantive checks match.
    """
    if deadline is None:
        deadline = RESTORE_DEADLINE_SECONDS
    started = time.monotonic()
    last: dict = {}
    while time.monotonic() < started + deadline:
        try:
            last = _collection_summary(target, name)
        except _NotFound:
            last = {}
        else:
            if (
                last.get("points_count") == expected["points_count"]
                and last.get("optimizer_status") == "ok"
            ):
                # The restore completed, so an explicit error state is
                # refused now instead of being waited out: a red/unknown
                # collection is never verified on metadata alone.
                _check_status_not_error(last, label=f"targetのcollection {name}")
                return last
        time.sleep(POLL_INTERVAL_SECONDS)
    raise QdrantMigrationError(
        f"collection {name} のrestore確認がtimeoutしました: {last}"
    )


def _log_timestamp_seconds(line: str) -> float | None:
    """Leading ISO-8601 timestamp of a Qdrant log line (UTC), or None."""
    head = line[:19]
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return calendar.timegm(time.strptime(head, fmt))
        except ValueError:
            continue
    return None


def transfer_collection(
    source: QdrantClient,
    target: QdrantClient,
    name: str,
    *,
    receipt_dir: Path,
    target_storage: Path,
    target_log: Path | None = None,
) -> dict:
    """Transfer one collection by snapshot; resume from the receipt if valid.

    A receipt is bound to the endpoints + target storage that made it and
    is never reused for another binding. A receipt without a binding is
    refused (fail closed); an old receipt is migrated only by the
    explicit migrate-receipt step, never inside a transfer. A verified
    receipt is resumed only when the source is unchanged and the live
    target still matches it (missing aliases are re-created); a drifted
    source or target is refused, never silently re-transferred. An
    interrupted run leaves a pending receipt before the recover POST;
    the next run verifies the live target against it first and never
    blindly re-transfers.
    """
    # The collection name is used for the target snapshots directory
    # and the receipt filename: validate it as a safe single Windows
    # basename before any read or write. The containment check below
    # builds its base from the name, so an unsafe name must never reach it.
    _safe_windows_basename(name, label="collection名")
    _require_qdrant_version(source, "source")
    _require_qdrant_version(target, "target")
    receipt = _read_receipt(receipt_dir, name)
    binding = _receipt_binding(source, target, target_storage)
    if receipt is not None:
        recorded_binding = receipt.get("binding") or {}
        if recorded_binding and recorded_binding != binding:
            raise QdrantMigrationError(
                "receiptのbindingが現在のendpoint/storageと一致しません。"
                "別endpointのreceiptは再利用しません"
            )
        if not recorded_binding:
            # A binding-less old receipt never claims ownership of the
            # current endpoints: matching aggregates (points/config/
            # schema/is_empty) do not prove the snapshot/instance
            # identity. Fail closed here; migration is a separate
            # explicit step (migrate-receipt), never an automatic
            # rebind inside a transfer.
            raise QdrantMigrationError(
                f"receipt {name} にbindingがありません。"
                "旧receiptの移行は migrate-receipt で明示的に行ってください"
            )
    source_summary = _collection_summary(source, name)
    fields = sorted((source_summary["payload_schema"] or {}).keys())
    already_restored = False

    if receipt is not None and receipt.get("verified") is True:
        current = _target_summary_or_none(target, name)
        if current is not None and (current.get("points_count") or 0) > 0:
            # Full re-verification with the same requirements as a new
            # acceptance (points/config/schema/optimizer/is_empty/aliases);
            # a drifted source, a drifted target, or a moved alias is
            # refused, never silently resumed.
            repaired = _reverify_receipt(source, target, name, receipt, source_summary)
            if repaired:
                created = sorted(
                    set(receipt["aliases"].get("created_on_target") or []) | set(repaired)
                )
                receipt["aliases"]["created_on_target"] = created
            receipt["resumed"] = True
            _write_receipt(receipt_dir, name, receipt)
            return receipt
        # Missing or empty target: fall through to a fresh transfer.
    elif receipt is not None and receipt.get("status") == "pending":
        _check_source_unchanged(source_summary, receipt, name)
        recorded_source = receipt.get("source") or {}
        current = _target_summary_or_none(target, name)
        # The interrupted run's restore already applied only when the
        # live source and target agree on points/config/schema/optimizer
        # AND on the is_empty aggregates; otherwise refuse.
        source_empty = _is_empty_counts(source, name, fields)
        target_empty = (
            _is_empty_counts(target, name, fields) if current is not None else None
        )
        if (
            current is not None
            and current.get("points_count") == recorded_source.get("points_count")
            and current.get("config") == recorded_source.get("config")
            and current.get("payload_schema") == recorded_source.get("payload_schema")
            and current.get("optimizer_status") == "ok"
            and current.get("status") in _HEALTHY_STATUSES
            and source_empty == target_empty
        ):
            # The interrupted run's restore already applied; verify and
            # finalize below without re-transferring.
            already_restored = True
        else:
            raise QdrantMigrationError(
                f"前回の実行が中断され、targetが記録と一致しません。"
                f"receiptとtargetを確認してから再実行してください"
            )

    # Aliases must not be silently dropped or overwritten.
    source_aliases = [a["alias_name"] for a in source.list_aliases() if a["collection_name"] == name]
    target_aliases = {a["alias_name"]: a["collection_name"] for a in target.list_aliases()}
    for alias in source_aliases:
        if alias in target_aliases and target_aliases[alias] != name:
            raise QdrantMigrationError(
                f"targetのalias {alias} は別collection {target_aliases[alias]} を指しています"
            )

    started_at = time.time()
    if already_restored:
        snapshot_info = (receipt or {}).get("snapshot") or {}
        snapshot_name = snapshot_info.get("name")
        size = snapshot_info.get("size")
        sha256 = snapshot_info.get("sha256")
        downloaded = False
        uncertain = True
    else:
        # Target must be missing or empty; never overwrite live data.
        target_summary = _target_summary_or_none(target, name)
        if target_summary is not None and (target_summary.get("points_count") or 0) > 0:
            raise QdrantMigrationError(
                f"targetのcollection {name} は空ではありません "
                f"({target_summary.get('points_count')}件)。上書きしません"
            )

        snapshot = source.create_snapshot(name)
        snapshot_name = _safe_snapshot_name(snapshot["name"])
        expected_size = snapshot.get("size")
        dest = target_storage / "snapshots" / name / snapshot_name
        # Containment: the resolved destination must stay inside the
        # target snapshots directory for this collection.
        base = (target_storage / "snapshots" / name).resolve()
        if base not in dest.resolve().parents:
            raise QdrantMigrationError(f"snapshotの配置先がtarget storage外です: {dest}")
        downloaded = True
        size = sha256 = None
        if dest.is_file():
            # Reuse only a file corroborated by a receipt for this
            # snapshot; an unowned existing file is never overwritten.
            recorded = (receipt or {}).get("snapshot") or {}
            digest = hashlib.sha256()
            with open(dest, "rb") as handle:
                for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
                    digest.update(chunk)
            candidate_sha = digest.hexdigest()
            if recorded.get("name") == snapshot_name and recorded.get("sha256") == candidate_sha:
                size, sha256 = dest.stat().st_size, candidate_sha
                downloaded = False
            else:
                raise QdrantMigrationError(
                    f"未所有の既存snapshot {dest} があります。上書きしません。"
                    "削除するか、対応するreceiptで再実行してください"
                )
        if downloaded:
            size, sha256 = source.download_snapshot(name, snapshot_name, dest)
        if expected_size is not None and size != expected_size:
            raise QdrantMigrationError(
                f"snapshot {snapshot_name} のサイズが一致しません: {size} != {expected_size}"
            )

        # Pending receipt first: the recover POST must never happen
        # without durable ownership info, so an interruption before the
        # response cannot lose it.
        _write_receipt(receipt_dir, name, {
            "collection": name,
            "status": "pending",
            "verified": False,
            "binding": binding,
            "snapshot": {"name": snapshot_name, "size": size, "sha256": sha256},
            "source": source_summary,
            "started_at": started_at,
        })

        uncertain = False
        try:
            target.recover_snapshot(name, dest)
        except QdrantMigrationError as exc:
            # The recover request may have reached the target even though the
            # response was lost; never assume, verify against the live target.
            uncertain = True
            current = _target_summary_or_none(target, name) or {}
            if current.get("points_count") != source_summary["points_count"]:
                raise QdrantMigrationError(
                    f"collection {name} のrestore結果が不明です: {exc}"
                ) from exc
    restored = _wait_for_restore(target, name, source_summary)

    # Exact verification: counts, config, optimizer, payload schema,
    # is_empty aggregate counts per indexed field. The status colour
    # (green/grey/yellow) reflects optimizer scheduling, not correctness:
    # a grey source restored as yellow is verified when the substantive
    # checks match, instead of timing out on the colour alone.
    target_summary = _collection_summary(target, name)
    source_empty = _is_empty_counts(source, name, fields)
    target_empty = _is_empty_counts(target, name, fields)
    checks = {
        "points_count": target_summary["points_count"] == source_summary["points_count"],
        "config": target_summary["config"] == source_summary["config"],
        "optimizer_status": target_summary["optimizer_status"] == "ok",
        "payload_schema": target_summary["payload_schema"] == source_summary["payload_schema"],
        "is_empty_counts": target_empty == source_empty,
        # green/grey/yellow are all acceptable; an explicit error state
        # (red/unknown) is never verified on metadata alone.
        "status": target_summary["status"] in _HEALTHY_STATUSES,
    }
    log_findings = _scan_target_log(target_log, since=started_at)
    verified = all(checks.values())

    created_aliases = []
    if verified:
        for alias in source_aliases:
            if alias not in target_aliases:
                target.create_alias(alias, name)
                created_aliases.append(alias)

    receipt = {
        "collection": name,
        "status": "complete",
        "verified": verified,
        "binding": binding,
        "checks": checks,
        "resumed": already_restored,
        "downloaded": downloaded,
        "uncertain_recover": uncertain,
        "snapshot": {"name": snapshot_name, "size": size, "sha256": sha256},
        "source": {**source_summary, "is_empty_counts": source_empty},
        "target": {**target_summary, "is_empty_counts": target_empty},
        "aliases": {"source": source_aliases, "created_on_target": created_aliases},
        "log_findings": log_findings,
        "timeouts": {
            "snapshot_seconds": SNAPSHOT_TIMEOUT_SECONDS,
            "restore_deadline_seconds": RESTORE_DEADLINE_SECONDS,
        },
        "started_at": started_at,
        "finished_at": time.time(),
    }
    _write_receipt(receipt_dir, name, receipt)
    if not verified:
        failed = [key for key, ok in checks.items() if not ok]
        raise QdrantMigrationError(
            f"collection {name} の検証が失敗しました: {failed}"
        )
    return receipt


def migrate_receipt(
    source: QdrantClient,
    target: QdrantClient,
    name: str,
    *,
    receipt_dir: Path,
    target_storage: Path,
) -> dict:
    """Explicitly migrate a binding-less old receipt to the current binding.

    This is the only way a binding-less receipt gains a binding. The
    minimal order is: input receipt integrity (verified, binding-less,
    collection identity, status/verified consistency) -> metadata
    verification (the same requirements as a new acceptance: source
    unchanged, live target matching the receipt) -> alias repair if
    needed -> GET re-verification of the actual aliases -> binding
    save. A transfer never does this implicitly: matching aggregates
    do not prove snapshot/instance identity, so a transfer with a
    binding-less receipt fails closed. A pending receipt, a drifted
    source/target, a receipt for another collection, or a receipt
    that already has a binding is refused here as well.
    """
    _safe_windows_basename(name, label="collection名")
    _require_qdrant_version(source, "source")
    _require_qdrant_version(target, "target")
    receipt = _read_receipt(receipt_dir, name)
    if receipt is None:
        raise QdrantMigrationError(f"receipt {name} がありません")
    if receipt.get("verified") is not True:
        raise QdrantMigrationError(
            f"receipt {name} はverifiedではありません。"
            "migrate-receiptはverified済みの旧receipt専用です"
        )
    recorded_binding = receipt.get("binding") or {}
    if recorded_binding:
        raise QdrantMigrationError(
            f"receipt {name} には既にbindingがあります。"
            "migrate-receiptはbinding欠落の旧receipt専用です"
        )
    # The receipt must be for the requested collection. This is
    # checked before any API mutation (the alias repair below calls
    # create_alias), so a foreign receipt can never be migrated
    # under the requested name. A missing "collection" field is a
    # legacy receipt with no identity claim and is allowed; a present
    # field that names another collection is refused.
    recorded_collection = receipt.get("collection")
    if recorded_collection is not None and recorded_collection != name:
        raise QdrantMigrationError(
            f"receiptのcollection {recorded_collection!r} が要求された"
            f"collection {name!r} と一致しません。"
            "対象外collectionはAPI mutation前に拒否します"
        )
    # statusとverifiedの整合を先に検査する。status=pendingのreceiptは
    # verified=trueでも昇格しない（transfer側もpendingは拒否する）。
    # status欠落は旧v1のlegacyとして明示的に許す：pendingのreceiptは
    # statusキー自体を持つので、欠落とは区別できる。それ以外のstatus
    # （未知値・nullを含む）は拒否する。
    if "status" in receipt:
        status = receipt["status"]
        if status == "pending":
            raise QdrantMigrationError(
                f"receipt {name} はstatus=pendingです。"
                "verified=trueでもpendingは昇格しません"
            )
        if status != "complete":
            raise QdrantMigrationError(
                f"receipt {name} のstatus {status!r} は"
                "migrate-receiptの対象ではありません"
            )
    binding = _receipt_binding(source, target, target_storage)
    source_summary = _collection_summary(source, name)
    repaired = _reverify_receipt(source, target, name, receipt, source_summary)
    if repaired:
        created = sorted(
            set(receipt["aliases"].get("created_on_target") or []) | set(repaired)
        )
        receipt["aliases"]["created_on_target"] = created
    # Re-read the actual aliases (GET) and collate them against the
    # source before persisting anything. A create_alias response alone
    # does not prove the repair landed (a no-op response is possible);
    # if the reflection cannot be confirmed, refuse with the original
    # receipt unchanged.
    _check_aliases(source, target, name)
    receipt["binding"] = binding
    _write_receipt(receipt_dir, name, receipt)
    return receipt


def run_cutover(
    source: QdrantClient,
    target: QdrantClient,
    collections: list[str],
    *,
    receipt_dir: Path,
    target_storage: Path,
    target_log: Path | None,
    state_dir: Path,
    aoitalk_root: Path,
    gateway_root: Path,
    lifecycle_repo: Path,
) -> dict[str, dict]:
    """The generic cutover is unsupported and is refused before stopping.

    Stopping AoiTalk kills the owned live source, so a cutover from it
    cannot succeed, and a single lease check cannot cover a multi-minute
    download/recover. This function raises before entering any lifecycle
    guard, so AoiTalk is never stopped and nothing is written. The final
    cold cutover (protected cold copy / verification / CAS / restore) is
    serialized dots-side. 58/85 are not modified; the lifecycle is not
    even imported here.
    """
    raise QdrantMigrationError(
        "generic cutoverはunsupportedです。最終cold切替はdots側で"
        "保護cold copy/検証/CAS/restoreを直列化します"
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-url", default="http://127.0.0.1:16333")
    parser.add_argument("--target-url", default="http://127.0.0.1:16399")
    parser.add_argument("--target-storage", default=None)
    parser.add_argument("--receipt-dir", default=None)
    parser.add_argument("--target-log", default=None)
    parser.add_argument("--collection", dest="collections", action="append", default=[])
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("plan", help="read-only plan (default)")
    transfer = sub.add_parser("transfer", help="transfer snapshots to the target")
    transfer.add_argument("--execute", action="store_true", help="actually transfer")
    sub.add_parser("verify", help="re-verify receipts against live endpoints")
    sub.add_parser("migrate-receipt", help="explicitly attach the current binding to a binding-less old receipt")
    cutover = sub.add_parser(
        "cutover", help="unsupported: refused before stopping anything",
    )
    cutover.add_argument("--confirm-cutover", action="store_true")
    cutover.add_argument("--state-dir", required=True)
    cutover.add_argument("--gateway-root", required=True)
    cutover.add_argument("--aoitalk-root", default=None)
    cutover.add_argument("--lifecycle-repo", default=r"D:\Dev\58_BackupOrchestrator")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    command = args.command or "plan"
    if command == "cutover" and not args.confirm_cutover:
        raise QdrantMigrationError("cutoverには --confirm-cutover が必要です")
    source = QdrantClient(args.source_url)
    target = QdrantClient(args.target_url)
    if source.base_url == target.base_url:
        raise QdrantMigrationError("sourceとtargetが同じURLです")
    repo = _repo_root()
    target_storage = Path(args.target_storage) if args.target_storage else repo / "data" / "qdrant"
    receipt_dir = Path(args.receipt_dir) if args.receipt_dir else repo / ".runtime" / "qdrant-migration"
    target_log = Path(args.target_log) if args.target_log else target_storage / "qdrant-native.log"
    collections = args.collections or source.list_collections()
    for name in collections:
        _safe_windows_basename(name, label="collection名")

    if command == "plan":
        print(json.dumps(build_plan(source, target, collections), ensure_ascii=False, indent=2))
        return 0
    if command == "transfer":
        if not args.execute:
            print(json.dumps(build_plan(source, target, collections), ensure_ascii=False, indent=2))
            print("transferには --execute が必要です（既定はread-only plan）")
            return 0
        for name in collections:
            receipt = transfer_collection(
                source, target, name,
                receipt_dir=receipt_dir, target_storage=target_storage,
                target_log=target_log,
            )
            print(f"{name}: verified={receipt['verified']} "
                  f"points={receipt['target']['points_count']} "
                  f"snapshot={receipt['snapshot']['name']}")
        return 0
    if command == "verify":
        # The same requirements as a new acceptance: verified receipt,
        # matching binding, payload schema, is_empty aggregates, and
        # aliases. Points/config/optimizer alone are not enough.
        ok = True
        binding = _receipt_binding(source, target, target_storage)
        for name in collections:
            receipt = _read_receipt(receipt_dir, name)
            if receipt is None:
                print(f"{name}: receiptなし")
                ok = False
                continue
            if receipt.get("verified") is not True:
                print(f"{name}: FAIL verifiedではありません")
                ok = False
                continue
            recorded_binding = receipt.get("binding") or {}
            if not recorded_binding:
                print(f"{name}: FAIL binding欠落（旧receiptは migrate-receipt での明示移行が必要です）")
                ok = False
                continue
            if recorded_binding != binding:
                print(f"{name}: FAIL binding不一致")
                ok = False
                continue
            try:
                source_summary = _collection_summary(source, name)
                _check_aliases(source, target, name)
                _reverify_receipt(source, target, name, receipt, source_summary)
            except QdrantMigrationError as exc:
                print(f"{name}: FAIL {exc}")
                ok = False
                continue
            current = _collection_summary(target, name)
            print(f"{name}: PASS points={current.get('points_count')}")
        return 0 if ok else 1
    if command == "migrate-receipt":
        for name in collections:
            receipt = migrate_receipt(
                source, target, name,
                receipt_dir=receipt_dir, target_storage=target_storage,
            )
            print(f"{name}: bindingを移行しました "
                  f"source={receipt['binding']['source_endpoint']} "
                  f"target={receipt['binding']['target_endpoint']}")
        return 0
    if command == "cutover":
        aoitalk_root = Path(args.aoitalk_root) if args.aoitalk_root else repo
        results = run_cutover(
            source, target, collections,
            receipt_dir=receipt_dir, target_storage=target_storage,
            target_log=target_log, state_dir=Path(args.state_dir),
            aoitalk_root=aoitalk_root, gateway_root=Path(args.gateway_root),
            lifecycle_repo=Path(args.lifecycle_repo),
        )
        for name, receipt in results.items():
            print(f"{name}: verified={receipt['verified']} "
                  f"points={receipt['target']['points_count']}")
        return 0
    raise QdrantMigrationError(f"不明なcommand: {command}")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except QdrantMigrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(2)
