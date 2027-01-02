"""Private digest-only proof for an explicitly staged Muse history recovery."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

_HEX = re.compile(r"^[0-9a-f]{64}$")
_IDENTITY_FIELDS = ("owner_id", "agent_id", "revision_id", "remote_target_key",
                    "credential_ref", "vm_id", "node_id", "thread_id", "auth_fingerprint",
                    "role_mode", "role_revision_id", "role_context_sha256")
_RECEIPT_FIELDS = frozenset({"version", "owner_id", "session_id", "agent_id", "revision_id",
                             "original_run_id", "nonce_sha256", "binding_sha256"})


def nonce_digest(nonce: str) -> str:
    if not isinstance(nonce, str) or not nonce:
        raise ValueError("missing nonce")
    return hashlib.sha256(nonce.encode("utf-8")).hexdigest()


def binding_digest(binding: Mapping[str, Any]) -> str:
    identity = {key: binding.get(key) for key in _IDENTITY_FIELDS}
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=True,
                                     separators=(",", ":")).encode("ascii")).hexdigest()


def make_receipt(binding: Mapping[str, Any]) -> dict[str, Any]:
    values = {"version": 1, "owner_id": binding.get("owner_id"),
              "session_id": binding.get("remote_target_key"), "agent_id": binding.get("agent_id"),
              "revision_id": binding.get("revision_id"), "original_run_id": binding.get("current_run_id"),
              "nonce_sha256": nonce_digest(binding.get("current_turn_nonce")),
              "binding_sha256": binding_digest(binding)}
    if not valid_receipt(values):
        raise ValueError("invalid reconciliation identity")
    return values


def valid_receipt(value: Any) -> bool:
    return (isinstance(value, Mapping) and set(value) == _RECEIPT_FIELDS
            and type(value.get("version")) is int and value.get("version") == 1
            and all(isinstance(value.get(k), str) and 0 < len(value[k]) <= 255
                    for k in ("owner_id", "session_id", "agent_id", "revision_id", "original_run_id"))
            and all(isinstance(value.get(k), str) and _HEX.fullmatch(value[k]) is not None
                    for k in ("nonce_sha256", "binding_sha256")))
