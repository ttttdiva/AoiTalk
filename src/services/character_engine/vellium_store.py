"""Branch-local Vellium projections derived from the authorized encrypted event stream.

Use inside the caller's transaction after subject authorization and snapshot selection.
Unlike pg_temp.ce_* (synthetic SQL), the original rows, including keys, vector bytes
and all JSON fields, stay inside authenticated envelopes. Only ordering and scope
are indexed. A binding lock serializes whole-set replacement and logical key checks.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import sqlalchemy as sa

from ...security.field_crypto import (
    FieldCryptoError, decrypt_json_value_if_needed, encrypt_json_value, is_encrypted_value,
)
from .models import Binding
from .store import conflict

# Vellium 49be0c0 server/db/schema.ts. Scope already identifies singleton rows.
_KEYS = {
    "ce_profiles": (), "ce_sessions": (), "ce_memories": ("id",),
    "ce_embeddings": ("content_hash", "model_key"), "ce_events": ("id",),
    "ce_beliefs": ("id",), "ce_goals": ("id",), "ce_snapshots": (),
    "ce_analysis_log": ("message_id",), "ce_runs": ("id",), "ce_retrievals": ("message_id",),
}
_TABLES = {
    name: sa.table(
        "vellium_" + name,
        sa.column("session_id", sa.Uuid()), sa.column("character_id", sa.Uuid()),
        sa.column("owner_id", sa.String(128)), sa.column("branch_id", sa.String(64)),
        sa.column("generation", sa.BigInteger()), sa.column("ordinal", sa.BigInteger()),
        sa.column("payload", sa.Text()),
    )
    for name in _KEYS
}
Projection = dict[str, list[dict[str, Any]]]


def _scope(binding, branch_id):
    if not isinstance(branch_id, str) or not branch_id.strip() or len(branch_id) > 64:
        raise ValueError("Invalid Vellium branch")
    return dict(session_id=binding.session_id, character_id=binding.character_id,
                owner_id=binding.owner_id, branch_id=branch_id, generation=binding.generation)


def _aad(scope, name, ordinal):
    return json.dumps(["vellium/v1", str(scope["session_id"]), str(scope["character_id"]),
                       scope["owner_id"], scope["branch_id"], scope["generation"], name, ordinal],
                      separators=(",", ":"))


def _check_keys(row, columns, seen):
    key = tuple(row.get(column) for column in columns)
    if any(not isinstance(item, str) or not item for item in key) or key in seen:
        raise ValueError("Missing or duplicate Vellium row key")
    seen.add(key)


def _prepare(scope, name, rows):
    if name not in _KEYS or not isinstance(rows, list):
        raise ValueError("Invalid Vellium projection")
    expected = {**scope, "chat_id": scope["session_id"]}
    keys, tokens, sequences = set(), set(), set()
    values = []
    for ordinal, source in enumerate(rows):
        row = dict(source)
        if any(str(row[k]) != str(v) for k, v in expected.items() if k in row):
            raise ValueError("Vellium row scope mismatch")
        _check_keys(row, _KEYS[name], keys)
        if name == "ce_events":
            _check_keys(row, ("idempotency_key",), tokens)
            seq = row.get("seq", ordinal + 1)
            if type(seq) is not int or seq <= 0 or seq in sequences:
                raise ValueError("Invalid event sequence")
            sequences.add(seq)
        if name == "ce_embeddings":
            blob, dim = row.get("vector_blob"), row.get("dim")
            if type(dim) is not int or dim <= 0 or not isinstance(blob, bytes) or len(blob) != dim * 4:
                raise ValueError("Invalid embedding dimensions")
            row["vector_blob"] = base64.b64encode(blob).decode("ascii")
        payload = encrypt_json_value({"row": row}, aad=_aad(scope, name, ordinal))
        values.append(dict(scope, ordinal=ordinal, payload=payload))
    return values


def _binding(scope):
    return sa.and_(Binding.session_id == scope["session_id"], Binding.character_id == scope["character_id"],
                   Binding.owner_id == scope["owner_id"], Binding.generation == scope["generation"])


def _owner(table, scope):
    return sa.and_(*(table.c[k] == scope[k] for k in ("session_id", "character_id", "owner_id")))


async def replace_projection(db, binding: Binding, branch_id: str, rows: Projection) -> None:
    """Replace supplied collections, evict obsolete projections, never delete source events."""
    scope = _scope(binding, branch_id)
    prepared = {name: _prepare(scope, name, items) for name, items in rows.items()}
    await db.flush()
    lock = sa.select(Binding.generation).where(_binding(scope)).with_for_update()
    if await db.scalar(lock) is None:
        raise conflict()
    for name, table in _TABLES.items():
        remove = table.delete().where(_owner(table, scope))
        if name not in prepared:
            remove = remove.where(sa.or_(table.c.branch_id != branch_id, table.c.generation != binding.generation))
        await db.execute(remove)
        if prepared.get(name):
            await db.execute(table.insert(), prepared[name])


async def load_projection(db, binding: Binding, branch_id: str) -> Projection:
    """Use one statement snapshot, including a live binding-generation check."""
    scope = _scope(binding, branch_id)
    result = {name: [] for name in _TABLES}
    query = sa.union_all(*(
        sa.select(sa.literal(name).label("collection"), table.c.ordinal, table.c.payload)
        .where(_owner(table, scope), table.c.branch_id == branch_id, table.c.generation == binding.generation,
               sa.exists().where(_binding(scope)))
        for name, table in _TABLES.items()
    )).order_by("collection", "ordinal")
    for name, ordinal, payload in await db.execute(query):
        if ordinal != len(result[name]) or not is_encrypted_value(payload):
            raise FieldCryptoError("Invalid Vellium projection")
        row = decrypt_json_value_if_needed(payload, aad=_aad(scope, name, ordinal))["row"]
        if name == "ce_embeddings":
            row["vector_blob"] = base64.b64decode(row["vector_blob"], validate=True)
        result[name].append(row)
    return result
