"""Narrow helpers for the v2 standalone Gateway Codex job route.

This module does not schedule work. It validates the pinned launch shape, reads an
exact dispatcher gate in read-only mode at worker admission, and verifies one job's
complete official CLI JSONL result.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import time
from typing import Any
from urllib.parse import quote
import uuid

from home_mcp_gateway.codex_job import (
    MAX_JSONL_BYTES, OFFICIAL_ENTRYPOINT_SUFFIX, APP_SERVER_TRANSPORT, APP_SERVER_SPEC_KEYS,
    app_server_enabled, validate_app_server_spec, canonical_file, make_argv,
    validate_app_server_command, make_app_server_argv, command_line_chars,
    validate_command_line, parse_codex_jsonl,
)
from home_mcp_gateway import jobs

from src.runtime_paths import SOURCE_ROOT


class GatewayJobAdapter:
    """Launch exactly one stable keyed job through the existing D80 jobs primitive."""

    def __init__(self, runtime_dir: str | None = None):
        self.runtime_dir = runtime_dir

    def _restore_identity(self, result: dict[str, Any]) -> dict[str, Any]:
        fields = set(result.get("metadata_truncated_fields", ())) & {"command", "dispatcher_binding"}
        if fields and result.get("job_id"):
            try:
                metadata = jobs.read_job_metadata(result["job_id"], self.runtime_dir)
                if metadata.get("job_id") == result["job_id"]:
                    result = {**result, **{key: metadata[key] for key in fields if key in metadata}}
            except (OSError, ValueError, TypeError):
                pass
        return result

    def start(self, request: dict[str, Any], idempotency_key: str, request_fingerprint: str,
              dispatcher_binding: dict[str, Any]) -> dict[str, Any]:
        options = {}
        if request.get("transport") == APP_SERVER_TRANSPORT:
            options = {"transport": APP_SERVER_TRANSPORT, "app_server": request["app_server"]}
        worker = SOURCE_ROOT / "scripts" / "aoitalk_gateway_job_worker.py"
        return self._restore_identity(jobs.job_start_internal(
            request["command"], cwd=request["cwd"], runtime_dir=self.runtime_dir,
            idempotency_key=idempotency_key, request_fingerprint=request_fingerprint,
            dispatcher_binding=dispatcher_binding, worker_command=[str(worker), "--gateway-root",
                str(Path(jobs.__file__).resolve().parents[1])], **options))

    def status(self, gateway_job_id: str) -> dict[str, Any]:
        status = jobs.job_status(gateway_job_id, self.runtime_dir)
        try:
            metadata = jobs.read_job_metadata(gateway_job_id, self.runtime_dir)
            if metadata.get("transport") == APP_SERVER_TRANSPORT:
                status.update(transport=metadata.get("transport"), app_server=metadata.get("app_server"),
                              app_server_runtime=metadata.get("app_server_runtime"))
                try:
                    status["steer_evidence"] = jobs.read_job_steer_evidence(gateway_job_id, self.runtime_dir)
                except (OSError, ValueError, TypeError, RecursionError):
                    status["steer_evidence"] = []
                    status["error_code"] = "appserver_steer_evidence_unavailable"
        except (OSError, ValueError, TypeError):
            if status.get("transport") == APP_SERVER_TRANSPORT:
                status["error_code"] = "appserver_metadata_unavailable"
        return self._restore_identity(status)


def worker_launch_guard(binding: dict[str, Any], launch_data: dict[str, Any]) -> str:
    """Verify actual Popen data, keyed metadata identity, and the exact pinned op read-only."""
    from home_mcp_gateway.jobs import dispatcher_binding_valid, explicit_env_digest, keyed_fingerprint_from_env_digest
    if not dispatcher_binding_valid(binding):
        return "unavailable"
    launch_keys = {"command", "cwd", "idempotency_key", "request_fingerprint", "dispatcher_request_fingerprint", "explicit_env_digest"}
    is_app_server = isinstance(launch_data, dict) and launch_data.get("transport") == APP_SERVER_TRANSPORT
    if is_app_server:
        launch_keys |= {"transport", "app_server"}
    if (not isinstance(launch_data, dict) or set(launch_data) != launch_keys
            or not isinstance(launch_data.get("command"), list)
            or not all(isinstance(arg, str) for arg in launch_data["command"])
            or not isinstance(launch_data.get("cwd"), str)
            or launch_data.get("idempotency_key") != binding["op_key"]
            or launch_data.get("dispatcher_request_fingerprint") != binding["request_fingerprint"]):
        return "mismatch"
    if is_app_server and not app_server_enabled():
        return "closed"
    try:
        if launch_data["explicit_env_digest"] != explicit_env_digest({}):
            return "mismatch"
        if is_app_server:
            validate_app_server_command(launch_data["command"])
            validate_app_server_spec(launch_data["app_server"], cwd=launch_data["cwd"])
            expected_keyed_fingerprint = keyed_fingerprint_from_env_digest(
                launch_data["command"], launch_data["cwd"], launch_data["explicit_env_digest"],
                launch_data["dispatcher_request_fingerprint"], binding, transport=APP_SERVER_TRANSPORT,
                app_server=launch_data["app_server"])
        else:
            expected_keyed_fingerprint = keyed_fingerprint_from_env_digest(
                launch_data["command"], launch_data["cwd"], launch_data["explicit_env_digest"],
                launch_data["dispatcher_request_fingerprint"], binding)
        if launch_data["request_fingerprint"] != expected_keyed_fingerprint:
            return "mismatch"
        db_path = Path(binding["db_path"]).resolve(strict=True)
        uri = "file:" + quote(str(db_path).replace("\\", "/"), safe="/:\\") + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=0.2)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        try:
            manifest = conn.execute("SELECT * FROM manifests WHERE manifest_id=?", (binding["manifest_id"],)).fetchone()
            root = conn.execute("SELECT max_epoch FROM roots WHERE root_source_id=?", (binding["root_source_id"],)).fetchone()
            job = conn.execute("SELECT * FROM jobs WHERE manifest_id=? AND job_id=?", (binding["manifest_id"], binding["job_id"])).fetchone()
            operation = conn.execute("SELECT * FROM ops WHERE op_key=?", (binding["op_key"],)).fetchone()
            execution = conn.execute("SELECT * FROM codex_execution WHERE manifest_id=? AND job_id=?",
                                      (binding["manifest_id"], binding["job_id"])).fetchone()
            if None in (manifest, root, job, operation, execution):
                return "unavailable"
            raw = bytes(manifest["raw"])
            if hashlib.sha256(raw).hexdigest() != binding["manifest_digest"] or manifest["digest"] != binding["manifest_digest"]:
                return "unavailable"
            if (manifest["root_source_id"] != binding["root_source_id"] or manifest["root_epoch"] != binding["root_epoch"]
                    or root["max_epoch"] > binding["root_epoch"]):
                return "unavailable"
            if manifest["generation"] != binding["generation"]:
                return "closed"
            now = time.time()
            if (manifest["state"] != "armed" or not now < (manifest["arm_expires_at"] or 0)
                    or not now < manifest["expires_at"]):
                return "closed"
            if (job["route"] != "gateway-codex" or job["create_key"] != binding["op_key"]
                    or job["state"] not in ("starting", "running", "blocked") or operation["op"] != "codex_start"
                    or operation["manifest_id"] != binding["manifest_id"] or operation["job_id"] != binding["job_id"]
                    or operation["generation"] != binding["generation"]):
                return "closed"
            if operation["state"] not in ("intent", "uncertain", "receipted"):
                return "closed"
            if job["state"] == "blocked" and not job["maybe_executing"]:
                return "closed"
            if operation["request_digest"] != binding["request_digest"]:
                return "mismatch"
            actual_op_digest = hashlib.sha256(operation["request_json"].encode("utf-8")).hexdigest()
            if actual_op_digest != binding["request_digest"] or actual_op_digest != operation["request_digest"]:
                return "mismatch"
            try:
                op_request = json.loads(operation["request_json"])
                stored_request = json.loads(job["create_json"])
            except (ValueError, TypeError):
                return "mismatch"
            from .work_dispatcher import canonical, parse_manifest
            try:
                pinned_manifest = parse_manifest(raw, binding["manifest_digest"])
            except Exception:
                return "unavailable"
            pinned = next((entry for entry in pinned_manifest["jobs"] if entry["job_id"] == binding["job_id"]), None)
            if (pinned is None or pinned.get("route") != "gateway-codex" or pinned["create_key"] != binding["op_key"]
                    or pinned["snapshot_digest"] != job["snapshot_digest"]
                    or canonical(stored_request) != canonical(pinned["create_request"])
                    or operation["request_json"] != job["create_json"]
                    or canonical(op_request) != canonical(pinned["create_request"])):
                return "mismatch"
            if (launch_data["command"] != pinned["create_request"].get("command")
                    or launch_data["cwd"] != pinned["create_request"].get("cwd")):
                return "mismatch"
            if is_app_server:
                if (pinned["create_request"].get("transport") != APP_SERVER_TRANSPORT
                        or launch_data["app_server"] != pinned["create_request"].get("app_server")
                        or operation["request_json"] != canonical(pinned["create_request"])
                        or binding["request_fingerprint"] != binding["request_digest"]):
                    return "mismatch"
            elif "transport" in pinned["create_request"] or "app_server" in pinned["create_request"]:
                return "mismatch"
            if operation["state"] == "receipted":
                try:
                    receipt = json.loads(operation["receipt_json"] or "null")
                except ValueError:
                    return "mismatch"
                if (not isinstance(receipt, dict) or receipt.get("gateway_job_id") != binding["gateway_job_id"]
                        or receipt.get("status") not in ("starting", "running")):
                    return "closed"
            if (execution["route"] != "gateway-codex" or execution["gateway_job_id"].lower() != binding["gateway_job_id"].lower()
                    or execution["manifest_digest"] != binding["manifest_digest"]
                    or execution["request_fingerprint"] != binding["request_fingerprint"]
                    or execution["op_key"] != binding["op_key"] or execution["request_digest"] != binding["request_digest"]
                    or execution["generation"] != binding["generation"]
                    or execution["state"] not in ("reserved", "running", "unknown")):
                return "mismatch"
            # The dependency helper is a read-only view over this exact database connection.
            from .work_dispatcher import load_dependency_view
            graph, view = load_dependency_view(conn, manifest)
            if graph is None:
                return "unavailable"
            if view.get(binding["job_id"], ("ready", ""))[0] != "ready":
                return "closed"
            return "open"
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
        return "unavailable"


def steer_guard(binding: dict[str, Any], metadata: dict[str, Any], *, require_running: bool = True) -> str:
    """Read-only steer admission, or immutable receipt integrity after terminal state.

    The launch arm lease authorizes only a new child. An accepted running turn can
    receive a steer after that lease ends. Receipt reads also survive disarm and
    manifest expiry, but never bypass pinned identity, generation or root epoch.
    """
    from home_mcp_gateway.jobs import (dispatcher_binding_valid, explicit_env_digest,
                       keyed_fingerprint_from_env_digest, stable_job_id)
    if not dispatcher_binding_valid(binding):
        return "unavailable"
    if not isinstance(metadata, dict):
        return "mismatch"
    if require_running and not app_server_enabled():
        return "closed"
    try:
        if (metadata.get("job_id") != binding["gateway_job_id"]
                or stable_job_id(binding["op_key"]) != binding["gateway_job_id"]
                or metadata.get("dispatcher_binding") != binding
                or metadata.get("idempotency_key") != binding["op_key"]
                or metadata.get("dispatcher_request_fingerprint") != binding["request_fingerprint"]
                or metadata.get("explicit_env_digest") != explicit_env_digest({})
                or metadata.get("transport") != APP_SERVER_TRANSPORT):
            return "mismatch"
        try:
            command = validate_app_server_command(metadata.get("command"))
            spec = validate_app_server_spec(metadata.get("app_server"), cwd=metadata.get("cwd"))
        except (OSError, ValueError, TypeError):
            return "mismatch"
        fingerprint = keyed_fingerprint_from_env_digest(
            command, metadata["cwd"], metadata["explicit_env_digest"], binding["request_fingerprint"], binding,
            transport=APP_SERVER_TRANSPORT, app_server=spec)
        if metadata.get("request_fingerprint") != fingerprint:
            return "mismatch"
        db_path = Path(binding["db_path"]).resolve(strict=True)
        uri = "file:" + quote(str(db_path).replace("\\", "/"), safe="/:\\") + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=0.2)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        try:
            manifest = conn.execute("SELECT * FROM manifests WHERE manifest_id=?", (binding["manifest_id"],)).fetchone()
            root = conn.execute("SELECT max_epoch FROM roots WHERE root_source_id=?", (binding["root_source_id"],)).fetchone()
            job = conn.execute("SELECT * FROM jobs WHERE manifest_id=? AND job_id=?", (binding["manifest_id"], binding["job_id"])).fetchone()
            operation = conn.execute("SELECT * FROM ops WHERE op_key=?", (binding["op_key"],)).fetchone()
            execution = conn.execute("SELECT * FROM codex_execution WHERE manifest_id=? AND job_id=?",
                                     (binding["manifest_id"], binding["job_id"])).fetchone()
            if any(row is None for row in (manifest, root, job, operation, execution)):
                return "unavailable"
            raw = bytes(manifest["raw"])
            if (hashlib.sha256(raw).hexdigest() != binding["manifest_digest"]
                    or manifest["digest"] != binding["manifest_digest"]):
                return "mismatch"
            if (manifest["root_source_id"] != binding["root_source_id"] or manifest["root_epoch"] != binding["root_epoch"]
                    or root["max_epoch"] > binding["root_epoch"]):
                return "closed"
            if manifest["generation"] != binding["generation"]:
                return "closed"
            if require_running and (manifest["state"] != "armed" or not time.time() < manifest["expires_at"]):
                return "closed"
            if (job["route"] != "gateway-codex" or job["create_key"] != binding["op_key"]
                    or operation["op"] != "codex_start" or operation["manifest_id"] != binding["manifest_id"]
                    or operation["job_id"] != binding["job_id"] or operation["generation"] != binding["generation"]
                    or execution["route"] != "gateway-codex" or execution["gateway_job_id"] != binding["gateway_job_id"]
                    or execution["manifest_digest"] != binding["manifest_digest"]
                    or execution["request_fingerprint"] != binding["request_fingerprint"]
                    or execution["op_key"] != binding["op_key"] or execution["request_digest"] != binding["request_digest"]
                    or execution["generation"] != binding["generation"]
                    or execution["root_source_id"] != binding["root_source_id"] or execution["root_epoch"] != binding["root_epoch"]):
                return "mismatch"
            if require_running and (job["state"] != "running" or execution["state"] != "running"
                                    or metadata.get("status") != "running"):
                return "closed"
            if operation["state"] not in ("intent", "uncertain", "receipted"):
                return "closed"
            request_digest = hashlib.sha256(operation["request_json"].encode("utf-8")).hexdigest()
            if (request_digest != binding["request_digest"] or request_digest != operation["request_digest"]
                    or request_digest != binding["request_fingerprint"] or operation["request_json"] != job["create_json"]):
                return "mismatch"
            from .work_dispatcher import canonical, parse_manifest
            try:
                pinned_manifest = parse_manifest(raw, binding["manifest_digest"])
                pinned = next((entry for entry in pinned_manifest["jobs"] if entry["job_id"] == binding["job_id"]), None)
                op_request = json.loads(operation["request_json"])
                stored_request = json.loads(job["create_json"])
            except Exception:
                return "mismatch"
            if (pinned is None or pinned.get("route") != "gateway-codex" or pinned["create_key"] != binding["op_key"]
                    or pinned["snapshot_digest"] != job["snapshot_digest"] or job["message"] != pinned["message"]
                    or job["send_key"] != pinned["send_key"]
                    or pinned_manifest["root_source_id"] != manifest["root_source_id"]
                    or pinned_manifest["root_epoch"] != manifest["root_epoch"]
                    or pinned_manifest["expires_at"] != manifest["expires_at"]
                    or operation["request_json"] != canonical(pinned["create_request"])
                    or canonical(stored_request) != canonical(pinned["create_request"])
                    or canonical(op_request) != canonical(pinned["create_request"])):
                return "mismatch"
            request = pinned["create_request"]
            if (request.get("transport") != APP_SERVER_TRANSPORT or request.get("app_server") != spec
                    or request.get("command") != command or request.get("cwd") != metadata.get("cwd")):
                return "mismatch"
            if operation["state"] == "receipted":
                try:
                    receipt = json.loads(operation["receipt_json"] or "null")
                except ValueError:
                    return "mismatch"
                if not isinstance(receipt, dict) or receipt.get("gateway_job_id") != binding["gateway_job_id"]:
                    return "mismatch"
            return "open"
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
        return "unavailable"
