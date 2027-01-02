"""アプリ設定・音声状態・会話の担当系ルート (server.py から移設)"""

from src.runtime_paths import HOME_ROOT
from ...llm.route_billing import main_billing_matches

import asyncio
import copy
import logging
import json
import math
import os
from ...services.browser_agent_models import browser_settings_payload, validate_browser_settings_update
import re
import sys
from threading import Lock
import time
from typing import TYPE_CHECKING, Any, Literal
import uuid

from src.api.operations import Application, Depends, RequestValidationError
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ...config_errors import (
    CharacterLookupError,
    CharacterNotFoundError,
    add_character_lookup_context,
    character_lookup_http_detail,
    character_lookup_http_status,
)
from ..router_helpers import cookie_auth_dependency
from ...persona_slot import current as persona
from ...features import Features
# edition:personal begin personal-ai
from ...services.shared_resources.muse import muse_section
# edition:personal end personal-ai
from .payloads import SettingsBatchPayload, SettingsPayload
# edition:personal begin personal-ai
from ...services.dola_basic_chat import ENABLED_KEY as _DOLA_BASIC_CHAT_ENABLED_KEY
# edition:personal end personal-ai
from ...services.settings_route_billing import check_setting_changes
from ...services.runtime_policy_utils import MODEL_ROUTING_PROVIDERS
from ...services.quick_search_service import LOCAL_SEARCH_ENGINE_VALUES, get_local_search_engines
from ...services.model_roles_service import (
    ModelRolesPersistenceError,
    ModelRolesVersionConflict,
    model_roles_view,
    update_model_roles,
)
from ...llm.sglang_url import enforce_enterprise_sglang_model
from ...security.settings_public import (
    CLI_TRUSTED_WINDOWS_AGENT_IDS_SETTING_KEY,
    format_setting_log_value,
    is_admin_only_setting_key,
    mask_model_routing_classes,
    mask_secret_dict,
    public_setting_patch_payload,
)
from ...services.embedding_feature import (
    embedding_enabled,
    invalidate_runtime_embedding_cache,
)
from ...app_config_store import (
    load_stored_app_config_sync,
    update_app_config_keys_sync,
    OPENROUTER_ENABLE_TOOLS_KEY,
    OPENROUTER_ENABLE_TOOLS_SOURCE_PATH,
    OPENROUTER_ENABLE_TOOLS_USER_PROVENANCE,
)

if TYPE_CHECKING:
    from ..server import WebChatServer

logger = logging.getLogger(__name__)


def _web_acquisition_settings_payload(config: Any, *, is_admin: bool, live: bool = True) -> dict[str, Any]:
    """Build the public/admin settings payload for shared web acquisition backends."""
    raw_binary = str(config.get("web_acquisition.firecrawl_local.binary_path", "") or "").strip()
    raw_chrome = str(config.get("web_acquisition.firecrawl_local.chrome_path", "") or "").strip()
    raw_home = str(
        config.get("web_acquisition.firecrawl_local.home_dir", "data/web_acquisition/firecrawl_home")
        or "data/web_acquisition/firecrawl_home"
    ).strip()
    raw_adaptive = str(
        config.get("web_acquisition.adaptive_storage_path", "data/web_acquisition/adaptive_elements.db")
        or "data/web_acquisition/adaptive_elements.db"
    ).strip()

    firecrawl_payload: dict[str, Any] = {
        "enabled": config.get("web_acquisition.firecrawl_local.enabled", True) is not False,
        "browser": str(config.get("web_acquisition.firecrawl_local.browser", "auto") or "auto"),
        "start_timeout_seconds": int(config.get("web_acquisition.firecrawl_local.start_timeout_seconds", 20) or 20),
        "idle_shutdown_seconds": int(config.get("web_acquisition.firecrawl_local.idle_shutdown_seconds", 600) or 600),
        "scrape_timeout_ms": int(config.get("web_acquisition.firecrawl_local.scrape_timeout_ms", 30000) or 30000),
        "job_timeout_seconds": int(config.get("web_acquisition.firecrawl_local.job_timeout_seconds", 120) or 120),
        "max_concurrency": int(config.get("web_acquisition.firecrawl_local.max_concurrency", 4) or 4),
        "map_limit_max": int(config.get("web_acquisition.firecrawl_local.map_limit_max", 500) or 500),
        "crawl_limit_max": int(config.get("web_acquisition.firecrawl_local.crawl_limit_max", 50) or 50),
        "crawl_depth_max": int(config.get("web_acquisition.firecrawl_local.crawl_depth_max", 3) or 3),
        "binary_configured": bool(raw_binary),
        "chrome_configured": bool(raw_chrome),
        "cloud_disabled": True,
    }
    if live:
        from ...services.web_acquisition.firecrawl_local import resolve_binary, resolve_chrome

        firecrawl_payload["binary_detected"] = bool(resolve_binary(raw_binary or None))
        firecrawl_payload["chrome_detected"] = bool(resolve_chrome(raw_chrome or None))
    if is_admin:
        firecrawl_payload["binary_path"] = raw_binary
        firecrawl_payload["patched_sha256"] = str(
            config.get("web_acquisition.firecrawl_local.patched_sha256", "") or ""
        ).strip()
        firecrawl_payload["home_dir"] = raw_home
        firecrawl_payload["chrome_path"] = raw_chrome

    payload: dict[str, Any] = {
        "selection_profile": str(config.get("web_acquisition.selection_profile", "conservative") or "conservative"),
        "scrapling_enabled": config.get("web_acquisition.scrapling_enabled", True) is not False,
        "public_cache_ttl_seconds": int(config.get("web_acquisition.public_cache_ttl_seconds", 900) or 900),
        "public_cache_max_entries": int(config.get("web_acquisition.public_cache_max_entries", 256) or 256),
        "min_quality_score": float(config.get("web_acquisition.min_quality_score", 0.45) or 0.45),
        "firecrawl_local": firecrawl_payload,
    }
    if is_admin:
        payload["adaptive_storage_path"] = raw_adaptive
    return payload


class FastshSettingsUpdate(BaseModel):
    enabled: StrictBool


class FastshSettingsResponse(BaseModel):
    enabled: bool
    configured_enabled: bool
    env_override: bool | None
    available: bool
    version: str | None
    can_edit: bool


class MuseResetCurrentVMRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dry_run: StrictBool = True


class MuseResetCurrentVMResponse(BaseModel):
    status: Literal["ready", "unchanged", "updated"]


class MuseSignInState(BaseModel):
    status: Literal["ok", "sign_in_required", "signing_in", "unknown"]
    checked_at: str | None
    message: str


class MuseAllowedAgentPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: uuid.UUID


class MuseCanonicalPair(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: uuid.UUID
    revision_id: uuid.UUID


class MuseCanonicalUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pair: MuseCanonicalPair
    expected: MuseCanonicalPair | None


class ModelRolesErrorResponse(BaseModel):
    detail: str


class ModelRolesLLMRouteSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["llm"]
    provider: str
    model: str
    effort: str | None
    billing: Literal["free", "paid"] | None = None
    campaign: str | None = None


class ModelRolesPoolRouteSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["pool"]
    pool_id: str


ModelRolesRouteSchema = ModelRolesLLMRouteSchema | ModelRolesPoolRouteSchema


class ModelRolesImageGenerationSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    primary: ModelRolesLLMRouteSchema | None


class ModelRoleRoutesSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    routes: list[ModelRolesRouteSchema]


def _inherited_model_role() -> ModelRoleRoutesSchema:
    return ModelRoleRoutesSchema(routes=[])


class ModelRolesRolesSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    image_generation: ModelRolesImageGenerationSchema
    summarize: ModelRoleRoutesSchema = Field(default_factory=_inherited_model_role)
    code: ModelRoleRoutesSchema = Field(default_factory=_inherited_model_role)
    review: ModelRoleRoutesSchema = Field(default_factory=_inherited_model_role)
    research: ModelRoleRoutesSchema = Field(default_factory=_inherited_model_role)
    title: ModelRoleRoutesSchema = Field(default_factory=_inherited_model_role)


class ModelRolesViewSchema(BaseModel):
    version: int
    roles: ModelRolesRolesSchema
    billing_classes: dict[str, Literal["free", "subscription", "paid", "local"]]


_MODEL_ROLES_UPDATE_OPENAPI = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["expected_version", "roles"],
                    "properties": {
                        "expected_version": {"type": "integer", "minimum": 0},
                        "roles": {
                            "$ref": "#/components/schemas/ModelRolesRolesSchema"
                        },
                    },
                }
            }
        },
    }
}

_MODEL_ROLES_AUTH_RESPONSES = {
    401: {"model": ModelRolesErrorResponse, "description": "Authentication required"},
}

# edition:personal begin personal-ai
_MUSE_REMOTE_TARGET_KEY = "remote_targets.muse"
# edition:personal end personal-ai
# edition:personal begin personal-ai
_MUSE_REMOTE_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.:/@+-]{1,256}$")
# edition:personal end personal-ai
# edition:personal begin personal-ai
_MUSE_REMOTE_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
# edition:personal end personal-ai
# edition:personal begin personal-ai
_MUSE_REMOTE_MAX_LIST_ITEMS = 64
# edition:personal end personal-ai
# edition:personal begin personal-ai
_MUSE_REMOTE_MAX_STATE_ROOT_CHARS = 4096
# edition:personal end personal-ai
# edition:personal begin personal-ai
_MUSE_REMOTE_MAX_RECONCILE_SECONDS = 600.0
# edition:personal end personal-ai
_PERSONAL_DEADLINE_CHAT_DRAFT_KEY = "personal.deadline_chat_draft.enabled"
_PC_BRIDGE_REMOTE_ENABLED_KEY = "pc_bridge.remote_enabled"
_CLI_TRUSTED_WINDOWS_AGENT_IDS_MAX_ITEMS = 256
# edition:personal begin personal-ai
_MUSE_REMOTE_MAX_POLL_SECONDS = 60.0
# edition:personal end personal-ai


# edition:personal begin personal-ai
def _validate_muse_remote_target(value: Any) -> dict[str, Any]:
    """Validate the strict, server-owned Muse remote target settings object."""

    if not isinstance(value, dict):
        raise ValueError("Invalid Muse remote target settings")

    allowed_fields = {
        "enabled",
        "egress_enabled",
        "authenticated",
        "credential_ref",
        "state_root",
        "vm_id",
        "node_id",
        "auth_fingerprint",
        "allowed_owner_ids",
        "allowed_agent_ids",
        "wait_seconds",
        "reconcile_timeout_seconds",
        "poll_interval_seconds",
        "chat_agent_id",
        "chat_agent_revision_id",
        "agent_revision_id",
        "revision_id",
    }
    if set(value) - allowed_fields:
        raise ValueError("Invalid Muse remote target settings")

    normalized: dict[str, Any] = {}
    for key in ("enabled", "egress_enabled", "authenticated"):
        if key not in value:
            continue
        item = value[key]
        if not isinstance(item, bool):
            raise ValueError("Invalid Muse remote target settings")
        normalized[key] = item

    for key in ("credential_ref", "vm_id", "node_id"):
        if key not in value:
            continue
        item = value[key]
        if not isinstance(item, str):
            raise ValueError("Invalid Muse remote target settings")
        item = item.strip()
        if not _MUSE_REMOTE_IDENTIFIER_RE.fullmatch(item):
            raise ValueError("Invalid Muse remote target settings")
        normalized[key] = item

    if "auth_fingerprint" in value:
        fingerprint = value["auth_fingerprint"]
        if not isinstance(fingerprint, str):
            raise ValueError("Invalid Muse remote target settings")
        fingerprint = fingerprint.strip()
        if not _MUSE_REMOTE_FINGERPRINT_RE.fullmatch(fingerprint):
            raise ValueError("Invalid Muse remote target settings")
        normalized["auth_fingerprint"] = fingerprint.lower()

    if "state_root" in value:
        state_root = value["state_root"]
        if not isinstance(state_root, str):
            raise ValueError("Invalid Muse remote target settings")
        state_root = state_root.strip()
        if (
            not state_root
            or len(state_root) > _MUSE_REMOTE_MAX_STATE_ROOT_CHARS
            or "\x00" in state_root
        ):
            raise ValueError("Invalid Muse remote target settings")
        from pathlib import Path

        try:
            root = Path(state_root)
            if not root.is_absolute() or not root.is_dir():
                raise ValueError("Invalid Muse remote target settings")
            home = Path.home()
            if os.path.normcase(os.path.realpath(root)) == os.path.normcase(
                os.path.realpath(home)
            ):
                raise ValueError("Invalid Muse remote target settings")
        except (OSError, RuntimeError, TypeError):
            raise ValueError("Invalid Muse remote target settings") from None
        state_root = str(root)
        normalized["state_root"] = state_root

    for key in ("allowed_owner_ids", "allowed_agent_ids"):
        if key not in value:
            continue
        raw_ids = value[key]
        if not isinstance(raw_ids, list) or len(raw_ids) > _MUSE_REMOTE_MAX_LIST_ITEMS:
            raise ValueError("Invalid Muse remote target settings")
        ids: list[str] = []
        seen: set[str] = set()
        for raw_id in raw_ids:
            if not isinstance(raw_id, str):
                raise ValueError("Invalid Muse remote target settings")
            try:
                canonical_id = str(uuid.UUID(raw_id.strip()))
            except (ValueError, AttributeError):
                raise ValueError("Invalid Muse remote target settings") from None
            if canonical_id not in seen:
                seen.add(canonical_id)
                ids.append(canonical_id)
        normalized[key] = ids

    pin_keys = {"chat_agent_id", "chat_agent_revision_id", "agent_revision_id", "revision_id"}
    if pin_keys & value.keys():
        binding = _muse_canonical_binding(value)
        if binding is None or "chat_agent_revision_id" not in value:
            raise ValueError("Invalid Muse remote target settings")
        normalized["chat_agent_id"] = binding.agent_id
        normalized["chat_agent_revision_id"] = binding.agent_revision_id
        for key in ("agent_revision_id", "revision_id"):
            if key in value:
                normalized[key] = binding.agent_revision_id

    from ...services.muse_remote_execution import MAX_WAIT_SECONDS

    timing_bounds = {
        "wait_seconds": (0.0, float(MAX_WAIT_SECONDS), False),
        "reconcile_timeout_seconds": (0.0, _MUSE_REMOTE_MAX_RECONCILE_SECONDS, True),
        "poll_interval_seconds": (0.0, _MUSE_REMOTE_MAX_POLL_SECONDS, True),
    }
    for key, (minimum, maximum, exclusive_minimum) in timing_bounds.items():
        if key not in value:
            continue
        item = value[key]
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError("Invalid Muse remote target settings")
        numeric = float(item)
        if not math.isfinite(numeric):
            raise ValueError("Invalid Muse remote target settings")
        if (numeric <= minimum if exclusive_minimum else numeric < minimum) or numeric > maximum:
            raise ValueError("Invalid Muse remote target settings")
        normalized[key] = numeric

    if normalized.get("enabled") is True:
        if (
            normalized.get("egress_enabled") is not True
            or normalized.get("authenticated") is not True
        ):
            raise ValueError("Invalid Muse remote target settings")
        if not all(
            normalized.get(key)
            for key in (
                "credential_ref",
                "state_root",
                "vm_id",
                "auth_fingerprint",
            )
        ):
            raise ValueError("Invalid Muse remote target settings")
        if not normalized.get("allowed_owner_ids") or not normalized.get(
            "allowed_agent_ids"
        ):
            raise ValueError("Invalid Muse remote target settings")

    return normalized
# edition:personal end personal-ai


# edition:personal begin personal-ai
def _muse_canonical_binding(target: Any):
    from ...services.remote_llm_consumers import resolve_canonical_muse_binding
    return resolve_canonical_muse_binding({"remote_targets": {
        "muse": target,
    }})
# edition:personal end personal-ai


# edition:personal begin personal-ai
def _muse_canonical_public(target: Any) -> dict[str, Any]:
    binding = (_muse_canonical_binding(target)
               if isinstance(target, dict) and "chat_agent_revision_id" in target else None)
    return {"configured": binding is not None,
            "agent_id": binding.agent_id if binding else None,
            "revision_id": binding.agent_revision_id if binding else None}
# edition:personal end personal-ai


# edition:personal begin personal-ai
def _read_stored_muse_target():
    # Read the parent to distinguish a missing key from JSON null, preserving the AAD path.
    from sqlalchemy import select
    from ...app_config_store import _db_deps, GLOBAL_CONFIG_KEY, APP_CONFIG_MISSING
    from ...security.field_crypto import decrypt_json_secret_leaves
    _, get_db, model = _db_deps()
    with get_db().get_sync_session() as session:
        parent = session.execute(select(model.value["remote_targets"]).where(
            model.key == GLOBAL_CONFIG_KEY)).scalar_one_or_none()
    if not isinstance(parent, dict) or "muse" not in parent:
        return APP_CONFIG_MISSING
    target = parent["muse"]
    wrapped = decrypt_json_secret_leaves({"remote_targets": {
        "muse": target,
    }},
                                         aad_prefix="app_config_settings.value")
    return wrapped["remote_targets"]["muse"]
# edition:personal end personal-ai


# edition:personal begin personal-ai
def _muse_remote_target_summary(value: Any) -> dict[str, Any]:
    """Expose only non-sensitive readiness assertions and allowlist counts."""

    target = value if isinstance(value, dict) else {}
    nonempty = bool(target)

    def _present(key: str) -> bool:
        item = target.get(key)
        return isinstance(item, str) and bool(item.strip())

    def _count(key: str) -> int:
        item = target.get(key)
        return len(item) if isinstance(item, list) else 0

    return {
        "configured": nonempty,
        "enabled": target.get("enabled") is True,
        "egress_enabled": target.get("egress_enabled") is True,
        "authenticated_configured": target.get("authenticated") is True,
        "credential_ref_present": _present("credential_ref"),
        "state_root_present": _present("state_root"),
        "vm_id_present": _present("vm_id"),
        "node_id_present": _present("node_id"),
        "auth_fingerprint_present": _present("auth_fingerprint"),
        "allowed_owner_count": _count("allowed_owner_ids"),
        "allowed_agent_count": _count("allowed_agent_ids"),
    }
# edition:personal end personal-ai


# edition:personal begin personal-ai
def _muse_remote_target_profile_enabled() -> bool:
    """Fail closed when the current feature profile cannot use Muse remote."""

    try:
        return not Features.is_enterprise() and Features.remote_server_view()
    except Exception:
        return False
# edition:personal end personal-ai


def _attach_server_timing(
    response: JSONResponse,
    name: str,
    started_at: float,
) -> JSONResponse:
    """Attach a stable, proxy-safe Server-Timing diagnostic to *response*."""

    duration_ms = max(0.0, (time.perf_counter() - started_at) * 1000.0)
    response.headers["Server-Timing"] = f"{name};dur={duration_ms:.1f}"
    return response


def _request_correlation_ids(request: Request | None) -> tuple[str | None, str | None]:
    """Read optional correlation headers without echoing their raw values."""

    if request is None:
        return None, None
    headers = request.headers
    return (
        headers.get("x-request-id") or headers.get("x-correlation-id"),
        headers.get("x-trace-id"),
    )


def _character_lookup_http_exception(
    exc: BaseException,
    *,
    request: Request | None = None,
    not_found_status: int = 404,
) -> HTTPException:
    """Map a character lookup failure to a secret-free HTTP exception."""

    if isinstance(exc, CharacterNotFoundError):
        return HTTPException(
            status_code=not_found_status,
            detail="Character not found",
        )
    request_id, trace_id = _request_correlation_ids(request)
    typed = add_character_lookup_context(
        exc,
        request_id=request_id,
        trace_id=trace_id,
    )
    return HTTPException(
        status_code=character_lookup_http_status(typed),
        detail=character_lookup_http_detail(typed),
    )


def _load_character_catalog(config: Any) -> tuple[list[str], list[dict[str, str]]]:
    """Load character names and slug options with one catalog lookup.

    ``Config.get_available_characters`` is a compatibility projection over
    ``get_available_character_options``.  Prefer that richer projection when
    available so the API does not issue the same database list query twice;
    lightweight configs that only implement the legacy method retain their
    existing fallback behavior.
    """

    option_loader = getattr(config, "get_available_character_options", None)
    if callable(option_loader):
        character_options = option_loader()
        if not isinstance(character_options, list):
            character_options = list(character_options or [])
        characters = sorted(
            {
                option["name"]
                for option in character_options
                if isinstance(option, dict) and option.get("name")
            }
        )
        return characters, character_options

    characters_loader = getattr(config, "get_available_characters", None)
    if not callable(characters_loader):
        return [], []
    characters = list(characters_loader())
    return characters, [{"slug": name, "name": name} for name in characters]


_EMBEDDING_MASTER_KEY = "search.embedding_enabled"
_EMBEDDING_RUNTIME_MODULE = "src.rag.embedding"


def _sync_embedding_master_runtime(value: Any) -> None:
    """Mirror a persisted embedding master switch onto an already-live wrapper.

    The embedding master flag is only the DB authority; the runtime observer
    reads that row itself.  This hook therefore never creates, imports, loads or
    starts the model and never awaits IPC: it only looks up the *existing*
    ``src.rag.embedding`` module in ``sys.modules`` (importing the RAG package
    can pull heavyweight optional dependencies), asks its passive
    ``peek_embedding_runtime()`` for a live wrapper, and calls the synchronous
    ``apply_master_enabled()`` counterpart that marks the gate and schedules the
    graceful drain.  Failure here is logged, never raised: the setting has
    already been persisted at this point.
    """
    try:
        module = sys.modules.get(_EMBEDDING_RUNTIME_MODULE)
        peek = getattr(module, "peek_embedding_runtime", None)
        runtime = peek() if callable(peek) else None
        apply_master_enabled = getattr(runtime, "apply_master_enabled", None)
        if callable(apply_master_enabled):
            apply_master_enabled(value)
    except Exception as exc:  # noqa: BLE001 - persistence already succeeded
        logger.warning(
            "Embedding master runtime sync failed: exception_type=%s",
            type(exc).__name__,
        )
    if value is True:
        # The legacy in-memory Docs queue pauses while the master is OFF. Wake
        # it on ON without importing Docs or awaiting indexing in the settings
        # response path.
        try:
            docs_module = sys.modules.get("src.rag.docs_index")
            resume = getattr(docs_module, "flush_pending_docs_reindex", None)
            if not callable(resume):
                return
            loop = asyncio.get_running_loop()
            pending = resume()
            try:
                loop.create_task(
                    pending,
                    name="aoitalk:resume-docs-reindex-after-embedding-on",
                )
            except Exception:
                pending.close()
                raise
        except Exception as exc:  # noqa: BLE001 - persistence already succeeded
            logger.warning(
                "Docs index resume after embedding ON failed: exception_type=%s",
                type(exc).__name__,
            )


# edition:personal begin personal-ai
class _MuseResetPorts:
    """Concrete reset ports, bound to the server's initialized database."""

    def __init__(self, server, *, journal_path=None):
        from ...services.muse_reset_files import MuseResetFiles

        self.server = server
        self.files = MuseResetFiles()
        self.journal_path = journal_path

    def exclusive(self):
        from ...services.shared_resources.muse import muse_section

        return muse_section(config=self.server.config, session_factory=self.server._db_manager.get_session)

    async def read_target(self):
        from ...services.muse_reset_store import read_muse_target

        return await read_muse_target(self.server._db_manager)

    async def compare_and_swap_target(self, before, after):
        from ...services.muse_reset_store import compare_and_swap_muse_target

        return await compare_and_swap_muse_target(before, after, self.server._db_manager)

    async def read_file(self, target):
        return await self.files.read_file(target)

    async def replace_file(self, before, vm_id):
        return await self.files.replace_file(before, vm_id)

    async def rollback_file(self, before, written):
        return await self.files.rollback_file(before, written)

    async def assigned_vm(self, snapshot):
        from ...services.muse_reset_service import official_assigned_vm

        return await asyncio.wait_for(official_assigned_vm(snapshot), timeout=30)

    async def has_active_or_queued_work(self):
        from ...utils import sqlite_connection
        from sqlalchemy import select
        from ...memory.models import AgentRun, KanbanCard

        async def check_db():
            async with await self.server._db_manager.get_session() as db:
                # A card may not have selected its executor yet, so any waiting or running card counts.
                checks = (
                    select(KanbanCard.id).where(KanbanCard.folded_into.is_(None), KanbanCard.status.in_(("queued", "running"))).limit(1),
                    select(AgentRun.id).where(AgentRun.executor_id == "muse",
                                              AgentRun.status.in_(("queued", "running"))).limit(1),
                )
                for statement in checks:
                    if (await db.execute(statement)).first() is not None:
                        return True
            return False

        def check_journal():
            path = self.journal_path or HOME_ROOT / "data" / "agent_link.sqlite3"
            if not path.exists():
                return False
            with sqlite_connection.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2) as db:
                return db.execute(
                    "SELECT 1 FROM turns WHERE channel=? AND phase IN (?,?,?) LIMIT 1",
                    (
                        "muse",
                        "prepared",
                        "sent",
                        "uncertain",
                    ),
                ).fetchone() is not None

        return await asyncio.wait_for(check_db(), timeout=5) or await asyncio.wait_for(
            asyncio.to_thread(check_journal), timeout=5
        )
# edition:personal end personal-ai


def register_config_routes(app: Application, server: "WebChatServer") -> None:
    """config / voice_status / characters / settings / character 切替ルートを登録する"""
    # edition:personal begin personal-ai
    from ...services.muse_sign_in_service import register_config

    if getattr(server, "config", None) is not None:
        register_config(server.config, session_factory=getattr(getattr(server, "_db_manager", None), "get_session", None))
    # edition:personal end personal-ai
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)
    from .model_benchmark_routes import register_model_benchmark_routes
    register_model_benchmark_routes(app, server, require_auth)
    from .model_performance_routes import register_model_performance_routes
    register_model_performance_routes(app, server, require_auth)

    fastsh_settings_lock = Lock()
    disabled_models_lock = asyncio.Lock()

    def persist_fastsh_enabled(enabled: bool) -> bool:
        key = "agent_jobs.fastsh_enabled"
        with fastsh_settings_lock:
            if not update_app_config_keys_sync({key: enabled}):
                return False
            server.config.set(key, enabled)
            return True

    async def fastsh_settings_payload(request: Request) -> dict[str, Any]:
        from ...services.fastsh_runtime import fastsh_status
        status = await asyncio.to_thread(fastsh_status, server.config)
        return {**status, "can_edit": await server._is_admin_user(request)}

    @app.get("/api/aoidots/fastsh-settings", response_model=FastshSettingsResponse)
    async def get_fastsh_settings(request: Request, _: None = Depends(require_auth)):
        return await fastsh_settings_payload(request)

    @app.patch("/api/aoidots/fastsh-settings", response_model=FastshSettingsResponse)
    async def update_fastsh_settings(payload: FastshSettingsUpdate, request: Request,
                                     _: None = Depends(require_auth)):
        if not await server._is_admin_user(request):
            raise HTTPException(status_code=403, detail="Administrator privileges required")
        if not await asyncio.to_thread(persist_fastsh_enabled, payload.enabled):
            raise HTTPException(status_code=500, detail="Fastsh 設定を保存できませんでした")
        return await fastsh_settings_payload(request)

    # edition:personal begin personal-ai
    async def gpt_dots_connection_test(request: Request):
        """Check Slack API access without sending."""
        if not await server._is_admin_user(request):
            raise HTTPException(status_code=403, detail="Administrator privileges required")
        from ...services.slack_dm_transport import SlackDMTransport, SlackError, record_readiness

        import os
        token = os.getenv("GPT_DOTS_SLACK_USER_TOKEN", "").strip()
        target = str(server.config.get("gpt_dots.target", "") or "").strip()
        bot_id = str(server.config.get("gpt_dots.bot_id", "") or "").strip()
        def record(team_id: str, channel: str, ready: bool) -> None:
            try:
                record_readiness(target, team_id, channel, ready, bot_id=bot_id, event="retry" if ready else "")
            except OSError:
                logger.warning("GPT dots readiness could not be stored")
        if not token or not target:
            record("", "", False)
            detail = "Slack のトークンと送信先を設定してください。"
            return JSONResponse({"ok": False, "message": detail})
        if not re.fullmatch(r"B[A-Z0-9]+", bot_id):
            record("", "", False)
            detail = "dots の Slack Bot ID を設定してください。"
            return JSONResponse({"ok": False, "message": detail})
        try:
            checked = await SlackDMTransport(token).check(target)
            record(str(checked.get("team_id") or ""), str(checked.get("channel") or ""), True)
        except SlackError as exc:
            record("", "", False)
            return JSONResponse({"ok": False, "message": str(exc)})
        except Exception:
            record("", "", False)
            logger.warning("GPT dots connection check failed", exc_info=False)
            detail = "Slack に接続できませんでした。"
            return JSONResponse({"ok": False, "message": detail})
        missing = checked.get("missing_optional_scopes", [])
        detail = " 添付の送受信に必要な権限が不足しています: " + ", ".join(missing) if missing else ""
        return JSONResponse({"ok": True, "message": "Slack の認証と DM の接続を確認しました。GPT dots が返事をするかは、次の依頼で分かります。" + detail})
    # edition:personal end personal-ai

    @app.get("/api/config")
    async def get_config(request: Request, _: None = Depends(require_auth)):
        """Get configuration"""
        # Handle both dict and Config object
        if hasattr(server.config, "config"):
            # Config object
            config_dict = server.config.config
            llm_model = config_dict.get("llm_model", "unknown")
            llm_provider = config_dict.get("llm_provider", "unknown")
            speech_config = config_dict.get("speech_recognition", {})
        else:
            # Plain dict
            llm_model = server.config.get("llm_model", "unknown")
            llm_provider = server.config.get("llm_provider", "unknown")
            speech_config = server.config.get("speech_recognition", {})

        # エージェントツール系の場合はプロバイダー名のみを表示
        # (antigravity-cli, codex, claude codeなどはモデル名ではなくツール名を表示)
        agent_tool_providers = ["antigravity-cli", "codex-cli", "claude-cli", "grok-cli"]
        if llm_provider in agent_tool_providers:
            # エージェントツール系の場合はモデル名をプロバイダー名に置き換え
            llm_model = llm_provider

        speech_engine = speech_config.get("current_engine", "unknown")
        speech_model = (
            speech_config.get("engines", {})
            .get(speech_engine, {})
            .get("model", "unknown")
        )

        # セッションIDを取得
        from ...utils.app_session import get_session_id

        session_id = get_session_id()
        character_name = await persona().current_name(server, request)

        # Debug logging
        logger.info(
            f"API Config Response - LLM: {llm_model} ({llm_provider}), ASR: {speech_engine} ({speech_model})"
        )

        return JSONResponse(
            {
                "character_name": character_name,
                "max_history": server.manager.max_history,
                "llm_model": llm_model,
                "llm_provider": llm_provider,
                "llm_billing": "paid" if main_billing_matches(server.config, llm_provider, llm_model) else None,
                "asr_engine": speech_engine,
                "asr_model": speech_model,
                "session_id": session_id,
            }
        )

    # edition:personal begin voice
    @app.get("/api/voice_status")
    async def get_voice_status(_: None = Depends(require_auth)):
        """Get voice recognition status"""
        return JSONResponse(
            {
                "ready": server.voice_recognition_ready,
                "rms": server.current_rms,
                "recording": server.is_recording,
            }
        )
    # edition:personal end voice

    persona().register_config_routes(app, server, require_auth)

    # ── Settings API Endpoints ──────────────────────────────────────────
    # Allowed settings that can be modified via WebUI
    ALLOWED_SETTINGS = {
        # edition:personal begin personal-ai
        "gpt_dots.target": {"type": "str"},
        "gpt_dots.bot_id": {"type": "str"},
        # edition:personal end personal-ai
        # edition:personal begin personal-ai
        # The Muse remote target is one server-owned document with a dedicated
        # strict validator below; child dotted keys are intentionally absent.
        _MUSE_REMOTE_TARGET_KEY: {"type": "object"},
        # edition:personal end personal-ai
        _PC_BRIDGE_REMOTE_ENABLED_KEY: {"type": "bool"},
        # edition:personal begin personal-ai
        _DOLA_BASIC_CHAT_ENABLED_KEY: {"type": "bool"},
        # edition:personal end personal-ai
        # Provider visibility is a global, UI-only preference.  The enclosing
        # application config is DB-backed and the route's existing admin gate
        # protects writes; it is deliberately not consulted by LLM execution
        # or session authorization.
        "llm_provider_visibility": {"type": "object"},
        "llm_provider_visibility.hidden_provider_ids": {"type": "str_list"},
        "external_llm.auto_approve": {"type": "bool"},
        # edition:personal begin voice
        "speech_recognition.current_engine": {
            "type": "enum",
            "values": ["tinyasr", "whisper"],
        },
        # edition:personal end voice
        # edition:personal begin media
        # The motion workflow `generate_media` uses for videos: a registered ComfyUI workflow name (API-format JSON
        # with {{prompt}} placeholders) or an absolute file path.  Unset, a video is a batch of independent frames.
        "comfyui.video_workflow": {"type": "str"},
        # edition:personal end media
        # This is the sole PATCH-configurable Trusted Windows allow-list key.
        # Other trusted_windows controls remain outside the WebUI settings API.
        CLI_TRUSTED_WINDOWS_AGENT_IDS_SETTING_KEY: {
            "type": "uuid_list",
            "max": _CLI_TRUSTED_WINDOWS_AGENT_IDS_MAX_ITEMS,
        },
        # edition:personal begin media
        "integrations.spotify.enabled": {"type": "bool"},
        # edition:personal end media
        # 外部送信ポリシーはモデル役割の設定と独立させる。
        "external_model_privacy.mode": {
            "type": "enum",
            "values": ["direct", "protected", "local_only"],
        },
        "external_model_privacy.ip_address_policy": {
            "type": "enum",
            "values": ["legacy", "off", "private", "all"],
        },
        "external_model_privacy.review_policy": {
            "type": "enum",
            "values": ["never", "high_risk", "always"],
        },
        "external_model_privacy.notify": {"type": "bool"},
        "external_model_privacy.semantic_redaction_enabled": {"type": "bool"},
        "external_model_privacy.local_provider": {
            "type": "enum",
            "values": ["ollama", "sglang", "openai_compatible_local"],
        },
        "external_model_privacy.local_model": {"type": "str"},
        "external_model_privacy.redaction_terms": {"type": "str_list"},
        "external_model_privacy.trusted_local_hosts": {"type": "str_list"},
        "external_model_privacy.raw_media_policy": {
            "type": "enum",
            "values": ["block", "confirm"],
        },
        "external_model_privacy.cache_enabled": {"type": "bool"},
        # Cloud Advisor is an independent parent-owned advisory capability;
        # route/policy controls are intentionally separate from role routing
        # topology and never expose credentials or review payloads.
        "browser_agent": {"type": "object"},
        "cloud_advisor.mode": {
            "type": "enum",
            "values": ["disabled", "manual", "automatic"],
        },
        "cloud_advisor.provider": {
            "type": "enum",
            # Web ChatGPT is a first-class Cloud Advisor route, but it is a
            # parent-owned browser façade rather than an API-provider factory
            # target.  Credentials/profile details remain out of settings.
            "values": [
                "openai",
                "deepinfra",
                # edition:personal begin personal-ai
                "chatgpt-web",
                # edition:personal end personal-ai
            ],
        },
        "cloud_advisor.model": {"type": "str"},
        "cloud_advisor.reasoning_effort": {
            "type": "enum",
            "values": [
                "none",
                "minimal",
                "low",
                "medium",
                "high",
                "xhigh",
                "max",
            ],
        },
        # edition:personal begin personal-ai
        "chatgpt_web.profile_dir": {"type": "str"},
        "chatgpt_web.response_timeout_seconds": {
            "type": "int",
            "min": 1,
            "max": 3600,
        },
        "chatgpt_web.max_rounds_per_turn": {
            "type": "int",
            "min": 1,
            "max": 100,
        },
        # edition:personal end personal-ai
        # OpenAI データ共有インセンティブ（無料枠）の推定設定
        "openai.data_sharing_incentive_enabled": {"type": "bool"},
        "openai.usage_tier": {
            "type": "enum",
            "values": ["tier_1_2", "tier_3_plus"],
        },
        "openai.usage_api.refresh_seconds": {
            "type": "int",
            "min": 60,
            "max": 3600,
        },
        "openai.usage_api.unavailable_margin_ratio": {
            "type": "float",
            "min": 0.0,
            "max": 1.0,
        },
        "openai.provider_circuit.probe_interval_minutes": {
            "type": "int",
            "min": 5,
            "max": 1440,
        },
        "openai.billing_scope_id": {"type": "str"},
        "search.knowledge_enabled": {"type": "bool"},
        # User-requested EmbeddingGemma2 master switch (typed bool; persisted
        # through the existing PATCH settings machinery unchanged).
        "search.embedding_enabled": {"type": "bool"},
        "search.embedding_resident": {"type": "bool"},
        # The matching ``enable_tools_source`` marker is written by the store
        # in the same atomic patch; it is deliberately not a settable key.
        "openrouter.enable_tools": {"type": "bool"},
        "reasoning.enabled": {"type": "bool"},
        "reasoning.display_mode": {
            "type": "enum",
            "values": ["silent", "progress", "detailed", "debug"],
        },
        "search.provider": {
            "type": "enum",
            "values": ["openai", "local"],
        },
        # edition:personal begin sns
        "search.x_provider": {"type": "enum", "values": ["grok_build", "grok_api", "x_api", "grok_bot", "grok_web", "x_cookie", "yahoo"]},
        # edition:personal end sns
        "search.local_engines": {"type": "str_list", "values": sorted(LOCAL_SEARCH_ENGINE_VALUES)},
        "search.openai_model": {"type": "str"},
        "search.fetch_content_enabled": {"type": "bool"},
        "search.fetch_content_max_urls": {"type": "int", "min": 0, "max": 6},
        "search.multi_query_enabled": {"type": "bool"},
        "search.max_context_chars": {"type": "int", "min": 1200, "max": 32000},
        "search.jev_rerank_enabled": {"type": "bool"},
        "search.jev_rerank_searxng_public": {"type": "bool"},
        "web_acquisition.selection_profile": {
            "type": "enum",
            "values": ["conservative", "measured"],
        },
        "web_acquisition.scrapling_enabled": {"type": "bool"},
        "web_acquisition.public_cache_ttl_seconds": {"type": "int", "min": 0, "max": 86400},
        "web_acquisition.public_cache_max_entries": {"type": "int", "min": 1, "max": 4096},
        "web_acquisition.min_quality_score": {"type": "float", "min": 0.0, "max": 1.0},
        "web_acquisition.adaptive_storage_path": {"type": "str"},
        "web_acquisition.firecrawl_local.enabled": {"type": "bool"},
        "web_acquisition.firecrawl_local.binary_path": {"type": "str"},
        "web_acquisition.firecrawl_local.patched_sha256": {"type": "str"},
        "web_acquisition.firecrawl_local.home_dir": {"type": "str"},
        "web_acquisition.firecrawl_local.chrome_path": {"type": "str"},
        "web_acquisition.firecrawl_local.browser": {
            "type": "enum",
            "values": ["auto", "never", "always"],
        },
        "web_acquisition.firecrawl_local.start_timeout_seconds": {"type": "int", "min": 5, "max": 120},
        "web_acquisition.firecrawl_local.idle_shutdown_seconds": {"type": "int", "min": 0, "max": 86400},
        "web_acquisition.firecrawl_local.scrape_timeout_ms": {"type": "int", "min": 1000, "max": 120000},
        "web_acquisition.firecrawl_local.job_timeout_seconds": {"type": "int", "min": 10, "max": 600},
        "web_acquisition.firecrawl_local.max_concurrency": {"type": "int", "min": 1, "max": 16},
        "web_acquisition.firecrawl_local.map_limit_max": {"type": "int", "min": 1, "max": 1000},
        "web_acquisition.firecrawl_local.crawl_limit_max": {"type": "int", "min": 1, "max": 200},
        "web_acquisition.firecrawl_local.crawl_depth_max": {"type": "int", "min": 0, "max": 5},
        # Agent/Tool toggles
        "agents.filesystem.enabled": {"type": "bool"},
        "agents.project_management.enabled": {"type": "bool"},
        # Optional personal deadline chat draft tool; defaults off and is
        # managed through the existing admin-only settings API.
        _PERSONAL_DEADLINE_CHAT_DRAFT_KEY: {"type": "bool"},
        # External DOTS dialogue remains off unless the fixed, owner-bound
        # dedicated connection is configured and the administrator opts in.
        "mcp_enabled": {"type": "bool"},
        "tts.yomi_linter.enabled": {"type": "bool"},
        "tts.yomi_linter.model_id": {"type": "str"},
        "tts.yomi_linter.device": {
            "type": "enum",
            "values": ["cpu", "cuda", "auto"],
        },
        "tts.yomi_linter.quantization": {
            "type": "enum",
            "values": ["int8", "none"],
        },
        "tts.yomi_linter.confidence_threshold": {
            "type": "float",
            "min": 0.0,
            "max": 1.0,
        },
        "tts.yomi_linter.log_detections": {"type": "bool"},
        "model_routing.media.image_mode": {
            "type": "enum",
            "values": ["auto", "always", "off"],
        },
        "model_routing.media.video_mode": {
            "type": "enum",
            "values": ["auto", "off"],
        },
        "mage_vl.enabled": {"type": "bool"},
        "mage_vl.managed": {"type": "bool"},
        "mage_vl.preload_on_start": {"type": "bool"},
        "mage_vl.model": {"type": "str"},
        "mage_vl.base_url": {"type": "str"},
        "mage_vl.api_key": {"type": "str"},
        "mage_vl.server_command": {"type": "str"},
        "mage_vl.startup_timeout_seconds": {"type": "int", "min": 1, "max": 3600},
        "mage_vl.inference_timeout_seconds": {"type": "int", "min": 1, "max": 7200},
        "mage_vl.max_video_bytes": {
            "type": "int",
            "min": 1,
            "max": 524288000,
        },
        "mage_vl.max_video_duration_seconds": {
            "type": "int",
            "min": 0,
            "max": 86400,
        },
        "mage_vl.video_backend": {
            "type": "enum",
            "values": ["frames"],
        },
        "mage_vl.codec_engine": {
            "type": "enum",
            "values": ["traditional", "neural"],
        },
        "mage_vl.num_frames": {"type": "int", "min": 1, "max": 128},
        "mage_vl.max_pixels": {"type": "int", "min": 0, "max": 4000000},
        "mage_vl.max_new_tokens": {"type": "int", "min": 1, "max": 8192},
    }
    from ...llm.manager import TARGET_CLIENT_PROVIDERS

    class_provider_values = {
        "vision": [""] + sorted((MODEL_ROUTING_PROVIDERS | {"routing-profile"}) - {"claude-cli", "grok-cli", "deepseek"}),
        # 専用client factoryが生成できるproviderだけを許可する。
        # claude/grok はメディア向け互換APIでは使えるが、target factory未対応。
        "clip_ingest": [""] + sorted(TARGET_CLIENT_PROVIDERS),
        "clip_ingest_strong": [""] + sorted(TARGET_CLIENT_PROVIDERS),
        "project_automation": [""] + sorted(TARGET_CLIENT_PROVIDERS),
        "video": ["", "mage_vl"],
    }
    for route_class in ("vision", "clip_ingest", "clip_ingest_strong", "project_automation", "video"):
        ALLOWED_SETTINGS[f"model_routing.classes.{route_class}.inherit"] = {"type": "bool"}
        ALLOWED_SETTINGS[f"model_routing.classes.{route_class}.provider"] = {
            "type": "enum",
            "values": class_provider_values[route_class],
        }
        ALLOWED_SETTINGS[f"model_routing.classes.{route_class}.model"] = {"type": "str"}
        ALLOWED_SETTINGS[f"model_routing.classes.{route_class}.base_url"] = {"type": "str"}
        ALLOWED_SETTINGS[f"model_routing.classes.{route_class}.api_key"] = {"type": "str"}
    ALLOWED_SETTINGS["model_routing.classes.vision.reasoning_effort"] = {"type": "str"}
    ALLOWED_SETTINGS["model_routing.classes.vision.mode"] = {"type": "str"}
    ALLOWED_SETTINGS["model_routing.classes.clip_ingest.reasoning_effort"] = {"type": "str"}
    ALLOWED_SETTINGS["model_routing.classes.clip_ingest_strong.reasoning_effort"] = {"type": "str"}
    ALLOWED_SETTINGS["model_routing.classes.clip_ingest.mode"] = {"type": "str"}
    ALLOWED_SETTINGS["model_routing.classes.project_automation.reasoning_effort"] = {
        "type": "str"
    }
    ALLOWED_SETTINGS["model_routing.classes.project_automation.mode"] = {
        "type": "enum",
        "values": ["", "inherit", "dedicated"],
    }
    ALLOWED_SETTINGS["model_routing.classes.video.reasoning_effort"] = {"type": "str"}
    ALLOWED_SETTINGS["model_routing.classes.video.mode"] = {"type": "str"}
    ALLOWED_SETTINGS["model_routing.classes.audio.engine"] = {
        "type": "enum",
        "values": ["speech_recognition", "llm", "off"],
    }
    ALLOWED_SETTINGS["model_routing.classes.audio.inherit"] = {"type": "bool"}
    ALLOWED_SETTINGS["model_routing.classes.audio.reasoning_effort"] = {"type": "str"}
    ALLOWED_SETTINGS["model_routing.classes.audio.mode"] = {"type": "str"}
    for field in ("provider", "model", "base_url", "api_key"):
        ALLOWED_SETTINGS[f"model_routing.classes.audio.{field}"] = (
            {
                "type": "enum",
                "values": ["openai", "gemini", "openrouter", "kimi", "openai_compatible_local", "sglang", "ollama", "antigravity-cli", ""],
            }
            if field == "provider"
            else {"type": "str"}
        )

    def _normalize_provider_visibility_ids(value: Any) -> list[str]:
        """Normalize the global provider hide list without creating an ACL."""

        if isinstance(value, str):
            values = value.split(",")
        elif isinstance(value, (list, tuple, set)):
            values = value
        else:
            return []
        result: list[str] = []
        seen: set[str] = set()
        for item in values:
            normalized = str(item or "").strip().lower()
            if normalized and normalized not in seen:
                seen.add(normalized)
                result.append(normalized)
        return result

    def _general_settings(*, is_admin: bool, live: bool) -> dict[str, Any]:
        """Configuration only. The legacy full view also requests runtime state."""
        raw_mage_vl = server.config.get("mage_vl", {}) or {}
        safe_mage_vl = mask_secret_dict(
            dict(raw_mage_vl) if isinstance(raw_mage_vl, dict) else {},
            is_admin=is_admin,
        )
        if live:
            try:
                from ...services.mage_vl_service import get_mage_vl_service

                safe_mage_vl["state"] = get_mage_vl_service(server.config).status()
            except Exception as exc:
                logger.warning("Mage-VL status could not be read: %s", type(exc).__name__)
                safe_mage_vl["state"] = {"state": "error", "error": "状態を確認できません。"}

        raw_model_routing = server.config.get("model_routing", {}) or {}
        safe_model_routing = (
            dict(raw_model_routing) if isinstance(raw_model_routing, dict) else {}
        )
        raw_classes = safe_model_routing.get("classes", {}) or {}
        if isinstance(raw_classes, dict):
            safe_model_routing["classes"] = mask_model_routing_classes(
                raw_classes,
                is_admin=is_admin,
            )

        search_fetch_limit = server.config.get("search.fetch_content_max_urls", 3)
        browser = browser_settings_payload(server.config)
        settings = {
            # edition:personal begin personal-ai
            "gpt_dots": {
                "user_oauth_token_configured": bool(os.getenv("GPT_DOTS_SLACK_USER_TOKEN", "").strip()),
                "target": server.config.get("gpt_dots.target", ""),
                "bot_id": server.config.get("gpt_dots.bot_id", ""),
            },
            # edition:personal end personal-ai
            "external_llm": {
                "auto_approve": server.config.get(
                    "external_llm.auto_approve", True
                )
            },
            "personal": {
                "deadline_chat_draft": {
                    "enabled": server.config.get(
                        _PERSONAL_DEADLINE_CHAT_DRAFT_KEY, False
                    )
                }
            },
            "llm_provider_visibility": {
                "hidden_provider_ids": _normalize_provider_visibility_ids(
                    server.config.get(
                        "llm_provider_visibility.hidden_provider_ids", []
                    )
                )
            },
            "external_model_privacy": {
                "mode": server.config.get(
                    "external_model_privacy.mode", "direct"
                ),
                "ip_address_policy": server.config.get(
                    "external_model_privacy.ip_address_policy", "legacy"
                ),
                "review_policy": server.config.get(
                    "external_model_privacy.review_policy", "high_risk"
                ),
                "notify": bool(
                    server.config.get("external_model_privacy.notify", True)
                ),
                "semantic_redaction_enabled": bool(
                    server.config.get(
                        "external_model_privacy.semantic_redaction_enabled", True
                    )
                ),
                "local_provider": server.config.get(
                    "external_model_privacy.local_provider",
                    "openai_compatible_local",
                ),
                "local_model": server.config.get(
                    "external_model_privacy.local_model", ""
                ),
                "redaction_terms": server.config.get(
                    "external_model_privacy.redaction_terms", []
                ),
                "trusted_local_hosts": server.config.get(
                    "external_model_privacy.trusted_local_hosts", []
                ),
                "raw_media_policy": server.config.get(
                    "external_model_privacy.raw_media_policy", "block"
                ),
                "cache_enabled": bool(
                    server.config.get("external_model_privacy.cache_enabled", True)
                ),
            },
            "browser_agent": {
                **browser,
                "pc_bridge_required": not browser["jev_enabled"],
                "jev_configured": bool(os.environ.get("JEV_API_KEY", "").strip()),
            },
            "pc_bridge": {
                "remote_enabled": server.config.get(
                    _PC_BRIDGE_REMOTE_ENABLED_KEY, False
                ) is True
            },
            "cloud_advisor": {
                "mode": server.config.get(
                    "cloud_advisor.mode", "disabled"
                ),
                "provider": server.config.get(
                    "cloud_advisor.provider", "openai"
                ),
                "model": str(
                    server.config.get("cloud_advisor.model", "") or ""
                ).strip(),
                "reasoning_effort": server.config.get(
                    "cloud_advisor.reasoning_effort", "high"
                ),
            },
            # edition:personal begin personal-ai
            "chatgpt_web": {
                "profile_dir": server.config.get(
                    "chatgpt_web.profile_dir", ""
                ),
                "response_timeout_seconds": server.config.get(
                    "chatgpt_web.response_timeout_seconds", 900
                ),
                "max_rounds_per_turn": server.config.get(
                    "chatgpt_web.max_rounds_per_turn", 20
                ),
            },
            # edition:personal end personal-ai
            "model_routing": safe_model_routing,
            "mage_vl": safe_mage_vl,
            "speech_recognition": server.config.get("speech_recognition", {}),
            "knowledge": {
                "enabled": server.config.get("search.knowledge_enabled", False)
            },
            "reasoning": {
                "enabled": server.config.get("reasoning.enabled", False),
                "display_mode": server.config.get(
                    "reasoning.display_mode", "progress"
                ),
            },
            "search": {
                "provider": server.config.get("search.provider", "openai"),
                "x_provider": server.config.get("search.x_provider", "grok_build"),
                "local_engines": get_local_search_engines(server.config),
                "fetch_content_enabled": server.config.get("search.fetch_content_enabled", True) is not False,
                "fetch_content_max_urls": int(3 if search_fetch_limit is None else search_fetch_limit),
                "multi_query_enabled": server.config.get("search.multi_query_enabled", True) is not False,
                "max_context_chars": int(server.config.get("search.max_context_chars", 8000) or 8000),
                "jev_rerank_enabled": server.config.get("search.jev_rerank_enabled", False),
                "jev_rerank_searxng_public": server.config.get("search.jev_rerank_searxng_public", False),
                "openai_model": str(
                    server.config.get("search.openai_model") or ""
                ).strip(),
                "knowledge_enabled": server.config.get(
                    "search.knowledge_enabled", False
                ),
                # Master ON/OFF for user-requested EmbeddingGemma2 usage.
                # Effective boolean: absent key keeps the historical default.
                "embedding_resident": server.config.get("search.embedding_resident", False) is True,
                "embedding_enabled": embedding_enabled(
                    {"search": server.config.get("search", {})}
                ),
            },
            "web_acquisition": _web_acquisition_settings_payload(server.config, is_admin=is_admin, live=live),
            "agents": {
                "filesystem": {
                    "enabled": server.config.get(
                        "agents.filesystem.enabled", True
                    )
                },
                "project_management": {
                    "enabled": server.config.get(
                        "agents.project_management.enabled", True
                    )
                },
                "mcp": {
                    "enabled": (
                        not Features.is_enterprise()
                        and server.config.get("mcp_enabled", True)
                    )
                },
                # edition:personal begin media
                "spotify": {
                    "enabled": server.config.get(
                        "integrations.spotify.enabled",
                        server.config.get("spotify.enabled", False),
                    ),
                },
                # edition:personal end media
            },
            # edition:personal begin media
            "integrations": {
                "spotify": {
                    "enabled": server.config.get(
                        "integrations.spotify.enabled", False
                    ),
                }
            },
            "spotify": {
                "enabled": server.config.get("integrations.spotify.enabled", False),
            },
            # edition:personal end media
            "tts": {
                "yomi_linter": {
                    "enabled": server.config.get("tts.yomi_linter.enabled", False),
                    "model_id": server.config.get(
                        "tts.yomi_linter.model_id",
                        "ayousanz/yomi-linter-modernbert-ja-130m",
                    ),
                    "device": server.config.get("tts.yomi_linter.device", "cpu"),
                    "quantization": server.config.get(
                        "tts.yomi_linter.quantization", "int8"
                    ),
                    "confidence_threshold": server.config.get(
                        "tts.yomi_linter.confidence_threshold", 0.5
                    ),
                    "log_detections": server.config.get(
                        "tts.yomi_linter.log_detections", True
                    ),
                }
            },
        }
        # Remote target values are never returned directly.  Even the
        # presence summary is administrator-only and hidden by profiles
        # where remote-server access is unavailable.
        # edition:personal begin personal-ai
        if is_admin and _muse_remote_target_profile_enabled():
            settings["remote_targets"] = {
                "muse": _muse_remote_target_summary(
                    server.config.get(_MUSE_REMOTE_TARGET_KEY, {})
                ),
            }
        # edition:personal end personal-ai
        return settings

    def _model_editor(ledger_rows):
        """Pure editor projection. No request, session or owner-specific history."""
        from ...jobs import model_ledger, model_lifecycle, model_selection, purpose_selection
        from ...jobs.harness_routes import job_scope_harness_catalog
        from ...jobs.model_catalog import model_catalog

        public_ledger_rows = model_ledger.public_ledger(server.config, _resolved=ledger_rows)
        return {
            "model_ledger": public_ledger_rows,
            "disabled_models": server.config.get(model_ledger.SETTING_KEY, []),
            "model_job_scope_editor": True,
            "model_job_harness_scope_groups": job_scope_harness_catalog(public_ledger_rows),
            "purpose_allowance_groups": purpose_selection.public_groups(),
            "model_catalog": model_catalog(server.config),
            "model_lifecycle": model_lifecycle.public_lifecycle(server.config, public_ledger_rows),
            "model_selection": model_selection.settings(server.config),
        }

    async def _team_settings(request: Request):
        from ...jobs.team_detection import detect_providers, provider_refresh_pending
        from ...jobs.team_composition import automatic_campaign_budget_available, paused_harnesses
        from ...jobs import model_ledger, quota_status
        from ...jobs.quota_status import _OBSERVATION_MAX_AGE, cached, refresh_pending
        from dataclasses import replace
        from datetime import datetime, timedelta, timezone
        quota_snapshot = cached()
        now = datetime.now(timezone.utc)
        registry = getattr(server._kanban(), "executors", None)
        providers = detect_providers(server.config, registry, force=request.query_params.get("refresh_agent_detection") == "1")
        ledger_rows = await asyncio.to_thread(model_ledger.ledger, server.config)
        for item in providers:
            status = quota_snapshot.get(item["id"])
            if item["id"] == "openai" and (free_openai := quota_snapshot.get("free:openai_free")) is not None:
                readings = {key: value for key, value in free_openai.model_readings.items()
                            if value.resets_at and value.resets_at > now
                            and timedelta(0) <= now - value.observed_at <= _OBSERVATION_MAX_AGE}
                if readings:
                    group_labels = {"1m": "Sol", "10m": "Luna"}
                    detail = " / ".join(f"{group_labels.get(key, key)} {reading.used_ratio:.1%} 使用"
                                        for key, reading in readings.items())
                    status = replace(free_openai, resets_at=min(reading.resets_at for reading in readings.values()),
                                     detail=f"モデル群別の日次無料枠（実測） {detail}")
            if item["id"] == "antigravity" and status and status.model_statuses.get("gemini"):
                status = status.model_statuses["gemini"]
            if item["id"] == "gemini" and (promo := quota_snapshot.get("free:gemini-promo")) is not None:
                status = replace(promo, detail=(f"プロモーションクレジット残額 USD {promo.available_credit_usd:.2f}"
                                               if promo.available_credit_usd is not None else promo.detail))
            if status is None:
                item["quota"] = {"used_ratio": None, "resets_at": None, "source": "unknown",
                                 "exhausted_until": None, "hours_since_reset": 0.0, "probe": False,
                                 "recovery_pending": False,
                                 "next_check_at": None, "observed_at": None, "windows": [],
                                 "detail": "使用量は不明"}
            else:
                item["quota"] = {
                    "used_ratio": status.used_ratio,
                    "resets_at": status.resets_at.isoformat() if status.resets_at else None,
                    "source": status.source,
                    "exhausted_until": status.exhausted_until.isoformat() if status.exhausted_until else None,
                    "hours_since_reset": status.hours_since_reset,
                    "detail": status.detail,
                    "probe": status.probe,
                    "recovery_pending": status.recovery_pending,
                    "next_check_at": status.next_check_at.isoformat() if status.next_check_at else None,
                    "observed_at": status.observed_at.isoformat() if status.observed_at else None,
                    "windows": [
                        {"key": window.key, "used_ratio": window.used_ratio, "minutes": window.minutes,
                         "resets_at": window.resets_at.isoformat() if window.resets_at else None,
                         "rolls_over": window.rolls_over}
                        for window in status.windows
                    ],
                }
        paused = paused_harnesses(server.config)
        selected = [item["id"] for item in providers if item["available"] is True and item["id"] not in paused]
        manager = getattr(server, "_db_manager", None)
        billing = server.config.get("agent_jobs.provider_billing", {}) or {}
        from ...jobs import model_priority
        owner_id = None
        history = None
        owner_priorities_list: list[dict[str, Any]] = []
        owner_priority_map: dict[tuple[str, str], str] = {}
        if manager is not None:
            getter = getattr(server, "_get_user_info_from_request", None)
            user_info = await getter(request) if callable(getter) else None
            owner_id = str(
                (user_info or {}).get("id")
                or (user_info or {}).get("user_id")
                or ("default_user" if getattr(server, "auth_enabled", True) is False else "")
            ).strip()
            if owner_id:
                try:
                    async with await manager.get_session() as session:
                        active_rules = await model_priority.load_active_rules_safe(
                            session, owner_id, statuses=quota_snapshot, now=now
                        )
                    owner_priorities_list = [
                        model_priority.serialize_rule(rule, quota_snapshot, now)
                        for rule in active_rules
                    ]
                    owner_priority_map = model_priority.active_priority_map(active_rules, quota_snapshot, now)
                except Exception:
                    owner_priorities_list = []
                    owner_priority_map = {}
        ranking_inputs = {}
        if manager is not None:
            try:
                from ...jobs import routing as _routing
                async with await manager.get_session() as session:
                    ranking_inputs = {"running": await _routing._running_counts(session)}
                    if owner_id:
                        history = await _routing._route_history(session, server.config)
            except Exception:
                ranking_inputs = {}
        credit_allowance_summary = {}
        # edition:personal begin free-team
        from ...services import credit_allowance as ca
        from ...services import credit_allowance_service as allowance

        for prov in sorted(ca.SUPPORTED_PROVIDERS):
            if prov != "openai" and ca.stored_record(server.config, prov) is None:
                continue
            view = ca.describe_from_config(server.config, prov)
            if manager is not None:
                try:
                    async with await manager.get_session() as session:
                        view = await allowance.describe(session, prov, include_actor=False)
                except Exception:
                    logger.warning("Credit ledger unavailable for %s", prov)
            credit_allowance_summary[prov] = allowance.admin_settings_summary(view)
        # edition:personal end free-team
        # Background provider refresh can populate history. Limit the editor to the fields it uses.
        editor_provider_keys = {"id", "label", "available", "quota", "api", "status", "status_label"}
        for item in providers:
            if item["id"] in {"hiapi", "deepinfra"} and billing.get(item["id"]) == "paid":
                meter = quota_status.for_route(quota_snapshot, item["id"], billing="paid", now=now)
                if meter and meter.admissible is False:
                    item["status_label"] = "枠切れ"
            item.setdefault("status_label", {
                "not_configured": "未設定", "unavailable": "サーバーエラー", "unknown": "確認中", "paused": "未確認",
            }.get(item.get("status"), "利用可能" if item.get("available") else "確認中"))
        providers = [
            {key: value for key, value in item.items()
             if key in editor_provider_keys}
            for item in providers
        ]
        editor = await asyncio.to_thread(_model_editor, ledger_rows)
        for row, item in zip(ledger_rows, editor["model_ledger"], strict=True):
            if label := model_ledger.route_status_label(row, quota_snapshot, history, owner_id, now, registry):
                item["status_label"] = label
            if item.get("funding_class") == "granted_credit":
                summary = credit_allowance_summary.get(item["executor"])
                if summary:
                    item["credit_allowance_status"] = {k: summary[k] for k in (
                        "open", "reason", "reason_label", "safety_offset_usd", "effective_cap_usd", "limit_usd",
                    )}
        return {
            **editor,
            "providers": providers,
            "credit_allowance": credit_allowance_summary,
            "detection_refreshing": provider_refresh_pending(server.config) or refresh_pending(),
            "model_priorities": owner_priorities_list,
            "auto_routes": await asyncio.to_thread(
                model_ledger.preview_routes, server.config,
                selected, billing,
                registry=registry, campaign_budget_available=await automatic_campaign_budget_available(server.config, selected),
                providers=providers, priorities=owner_priority_map, **ranking_inputs,
            ),
        }
    @app.get("/api/settings")
    async def get_settings(
        request: Request,
        _: None = Depends(require_auth),
        section: Literal["full", "preferences", "models"] = "full",
    ):
        """Return preferences or the model editor on demand. Omitting section preserves the full API."""
        if len(request.query_params.getlist("section")) > 1:
            raise RequestValidationError([{
                "loc": ["query", "section"], "type": "value_error",
                "msg": "設定の範囲は一つだけ指定してください。",
            }])
        try:
            # Check the current principal before starting any team queries.
            # Responses are not reused across requests, accounts or changes.
            admin = await server._is_admin_user(request)
            full = section == "full"
            settings = {} if section == "models" else _general_settings(is_admin=admin, live=full)
            if admin and section != "preferences":
                settings["job_team"] = await _team_settings(request)
            schema = ALLOWED_SETTINGS if section != "models" else {}
            return JSONResponse({"settings": settings, "schema": schema}, headers={"Cache-Control": "private, no-store"})
        except HTTPException:
            raise
        except Exception as exc:
            logger.error("Failed to get settings: %s", type(exc).__name__)
            raise HTTPException(status_code=500, detail="設定を取得できません。") from exc

    @app.get(
        "/api/model-roles",
        response_model=ModelRolesViewSchema,
        responses=_MODEL_ROLES_AUTH_RESPONSES,
    )
    async def get_model_roles(
        _: None = Depends(require_auth),
    ):
        return JSONResponse(
            await asyncio.to_thread(model_roles_view, server.config),
            headers={"Cache-Control": "private, no-store"},
        )

    @app.put(
        "/api/model-roles",
        response_model=ModelRolesViewSchema,
        openapi_extra=_MODEL_ROLES_UPDATE_OPENAPI,
        responses={
            **_MODEL_ROLES_AUTH_RESPONSES,
            400: {
                "model": ModelRolesErrorResponse,
                "description": "Invalid JSON payload or model role settings",
            },
            403: {
                "model": ModelRolesErrorResponse,
                "description": "Administrator privileges required",
            },
            409: {
                "model": ModelRolesErrorResponse,
                "description": "The expected model_roles version is stale",
                "content": {
                    "application/json": {
                        "example": {"detail": "model_roles_version_conflict"}
                    }
                },
            },
            500: {
                "model": ModelRolesErrorResponse,
                "description": "The model_roles setting could not be persisted",
            },
        },
    )
    async def put_model_roles(
        request: Request,
        _: None = Depends(require_auth),
    ):
        actor = await human_admin(request)
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="JSON payload is required") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="model_roles payload must be an object")
        if set(payload) != {"expected_version", "roles"}:
            raise HTTPException(
                status_code=400,
                detail="model_roles payload requires expected_version and roles",
            )
        expected_version = payload.get("expected_version")
        if (
            isinstance(expected_version, bool)
            or not isinstance(expected_version, int)
            or expected_version < 0
        ):
            raise HTTPException(status_code=400, detail="expected_version must be a non-negative integer")
        roles = payload.get("roles")
        if not isinstance(roles, dict):
            raise HTTPException(status_code=400, detail="roles must be an object")
        if await human_admin(request) != actor:
            raise HTTPException(status_code=403, detail="Administrator privileges required")
        try:
            result = await asyncio.to_thread(
                update_model_roles,
                server.config,
                roles,
                expected_version,
            )
        except ModelRolesVersionConflict as exc:
            raise HTTPException(
                status_code=409,
                detail="model_roles_version_conflict",
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ModelRolesPersistenceError as exc:
            logger.error("Failed to persist model_roles configuration")
            raise HTTPException(
                status_code=500,
                detail="Failed to persist model_roles configuration",
            ) from exc
        return JSONResponse(result, headers={"Cache-Control": "private, no-store"})

    async def human_admin(request: Request) -> str:
        scope = dict(request.scope)
        scope["headers"] = [(k, v) for k, v in request.scope.get("headers", [])
                            if k.lower() != b"x-internal-auth" and not k.lower().startswith(b"x-forwarded-")]
        user = await server._get_user_info_from_request(Request(scope))
        if (not isinstance(user, dict) or str(user.get("role", "")).lower() != "admin"
                or user.get("is_agent") or user.get("_authority_source") not in {"web_session", "bearer"}
                or any(user.get(k) not in {None, "", "human", "user"}
                       for k in ("actor_type", "principal_kind"))):
            raise HTTPException(status_code=403, detail="Administrator privileges required")
        try:
            owner = str(uuid.UUID(str(user.get("id"))))
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(status_code=403, detail="Authenticated human UUID is required") from None
        return owner

    from .decision_settings import register_decision_settings_routes
    from .model_selection import register_model_selection_routes

    register_model_selection_routes(app, server, require_auth, human_admin)
    register_decision_settings_routes(app, server, require_auth, human_admin)

    # edition:personal begin personal-ai
    async def eligible_muse_revision(owner_id: str, agent_id: str) -> str:
        from ...services.agent_identity_service import AgentIdentityService
        from ...services.agent_revision_v2 import resolve_agent_role_route_v2

        identity = AgentIdentityService(server._db_manager, config=server.config)
        agent = await identity.get_agent(agent_id)
        if not agent or agent.get("state") != "active" or str(agent.get("created_by")) != owner_id:
            raise HTTPException(status_code=404, detail="Eligible Agent not found")
        revisions = await identity.list_revisions(agent_id, limit=1)
        if not revisions or "remote_agent_delegate" not in revisions[0].get("capability_ceiling", []):
            raise HTTPException(status_code=404, detail="Eligible Agent not found")
        try:
            route, _source = resolve_agent_role_route_v2(server.config, revisions[0], "operator")
        except (ValueError, RuntimeError):
            route = None
        if not isinstance(route, dict) or (route.get("kind"), route.get("provider"), route.get("model")) != ("llm", "muse-remote", "muse-chat"):
            raise HTTPException(status_code=404, detail="Eligible Agent not found")
        return str(revisions[0]["id"])
    # edition:personal end personal-ai

    # edition:personal begin personal-ai
    async def canonical_admin(request: Request) -> str:
        owner = await human_admin(request)
        if not _muse_remote_target_profile_enabled():
            raise HTTPException(status_code=403, detail="This setting is disabled in the current profile")
        return owner
    # edition:personal end personal-ai

    # edition:personal begin personal-ai
    @app.post("/api/settings/remote-targets/muse/sign-in", response_model=MuseSignInState)
    async def start_muse_sign_in(request: Request, _: None = Depends(require_auth)):
        await canonical_admin(request)
        from ...services import muse_sign_in_service
        try:
            return await muse_sign_in_service.start_sign_in()
        except Exception:
            raise HTTPException(status_code=503, detail="Muse sign-in unavailable") from None
    # edition:personal end personal-ai

    # edition:personal begin personal-ai
    @app.get("/api/settings/remote-targets/muse/sign-in", response_model=MuseSignInState)
    async def get_muse_sign_in(request: Request, _: None = Depends(require_auth)):
        await canonical_admin(request)
        from ...services import muse_sign_in_service
        return muse_sign_in_service.state()
    # edition:personal end personal-ai

    # edition:personal begin personal-ai
    @app.delete("/api/settings/remote-targets/muse/sign-in", response_model=MuseSignInState)
    async def cancel_muse_sign_in(request: Request, _: None = Depends(require_auth)):
        await canonical_admin(request)
        from ...services import muse_sign_in_service
        try:
            await muse_sign_in_service.cancel_sign_in()
            return muse_sign_in_service.state()
        except Exception:
            raise HTTPException(status_code=503, detail="Muse sign-in unavailable") from None
    # edition:personal end personal-ai

    # edition:personal begin personal-ai
    @app.get("/api/settings/remote-targets/muse/canonical-agent")
    async def get_muse_canonical_agent(request: Request, _: None = Depends(require_auth)):
        await canonical_admin(request)
        return _muse_canonical_public(_read_stored_muse_target())
    # edition:personal end personal-ai

    # edition:personal begin personal-ai
    @app.put("/api/settings/remote-targets/muse/canonical-agent")
    async def put_muse_canonical_agent(payload: MuseCanonicalUpdate, request: Request,
                                       _: None = Depends(require_auth)):
        owner = await canonical_admin(request)
        async with muse_section(config=server.config, session_factory=server._db_manager.get_session):
            for _ in range(3):
                target = _read_stored_muse_target()
                if (not isinstance(target, dict) or not isinstance(target.get("allowed_owner_ids"), list)
                        or owner not in target["allowed_owner_ids"]):
                    raise HTTPException(status_code=403, detail="Muse owner is not allowed")
                current = _muse_canonical_public(target)
                expected = payload.expected
                if ((expected is None and current["configured"]) or
                        (expected is not None and (current["agent_id"], current["revision_id"]) !=
                         (str(expected.agent_id), str(expected.revision_id)))):
                    raise HTTPException(status_code=409, detail="Muse canonical binding changed")
                agent_id, revision_id = str(payload.pair.agent_id), str(payload.pair.revision_id)
                if not payload.pair.agent_id.int or not payload.pair.revision_id.int:
                    raise HTTPException(status_code=422, detail="Invalid canonical binding")
                agents = target.get("allowed_agent_ids")
                if not isinstance(agents, list) or agent_id not in agents:
                    raise HTTPException(status_code=403, detail="Muse agent is not allowed")
                if await eligible_muse_revision(owner, agent_id) != revision_id:
                    raise HTTPException(status_code=404, detail="Eligible Agent revision not found")
                updated = copy.deepcopy(target)
                updated["chat_agent_id"] = agent_id
                updated["chat_agent_revision_id"] = revision_id
                for alias in ("agent_revision_id", "revision_id"):
                    if alias in updated:
                        updated[alias] = revision_id
                if _muse_canonical_binding(updated) is None:
                    raise HTTPException(status_code=409, detail="Conflicting legacy Muse binding")
                if update_app_config_keys_sync({
                    _MUSE_REMOTE_TARGET_KEY: updated,
                },
                        expected_values={
                            _MUSE_REMOTE_TARGET_KEY: target,
                        }):
                    server.config.set(_MUSE_REMOTE_TARGET_KEY, updated)
                    return _muse_canonical_public(updated)
            raise HTTPException(status_code=409, detail="Muse target changed or could not be saved")


    @app.post("/api/settings/remote-targets/muse/reset-current-vm",
              response_model=MuseResetCurrentVMResponse)
    async def reset_muse_current_vm(payload: MuseResetCurrentVMRequest, request: Request,
                                    _: None = Depends(require_auth)):
        from ...services.muse_reset_service import ResetConflict, reset_current_vm

        owner = await canonical_admin(request)
        manager = server._db_manager
        if manager is None or not manager.is_initialized():
            raise HTTPException(status_code=503, detail="Muse reset unavailable")
        ports = _MuseResetPorts(server)
        try:
            async with muse_section(config=server.config, session_factory=server._db_manager.get_session) as section:
                result = await reset_current_vm(ports, owner_id=owner, dry_run=payload.dry_run)
                if result.get("status") == "updated":
                    # This readback also covers a commit whose acknowledgement failed.
                    target = await ports.read_target()
                    server.config.set(_MUSE_REMOTE_TARGET_KEY, copy.deepcopy(target))
                if result.get("status") == "uncertain":
                    section.mark_uncertain()
                    raise HTTPException(status_code=503, detail="Muse reset outcome uncertain")
                return result
        except PermissionError:
            raise HTTPException(status_code=403, detail="Muse sole owner required") from None
        except ResetConflict:
            raise HTTPException(status_code=409, detail="Muse reset conflict") from None
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=503, detail="Muse reset unavailable or outcome uncertain") from None
    # edition:personal end personal-ai

    # edition:personal begin personal-ai
    @app.post("/api/settings/remote-targets/muse/allowed-agents")
    async def register_muse_allowed_agent(
        payload: MuseAllowedAgentPayload,
        request: Request,
        _: None = Depends(require_auth),
    ):
        # Resolve the principal independently of any client-supplied identity.
        scope = dict(request.scope)
        scope["headers"] = [
            (key, value) for key, value in request.scope.get("headers", [])
            if key.lower() != b"x-internal-auth" and not key.lower().startswith(b"x-forwarded-")
        ]
        user = await server._get_user_info_from_request(Request(scope))
        if (not isinstance(user, dict) or str(user.get("role", "")).lower() != "admin"
                or user.get("is_agent") or user.get("_authority_source") not in {"web_session", "bearer"}
                or any(user.get(key) not in {None, "", "human", "user"}
                       for key in ("actor_type", "principal_kind"))):
            raise HTTPException(status_code=403, detail="Administrator privileges required")
        try:
            owner_id = str(uuid.UUID(str(user.get("id"))))
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(status_code=403, detail="Authenticated human UUID is required") from None
        if not _muse_remote_target_profile_enabled():
            raise HTTPException(status_code=403, detail="This setting is disabled in the current profile")

        agent_id = str(payload.agent_id)
        await eligible_muse_revision(owner_id, agent_id)

        async with muse_section(config=server.config, session_factory=server._db_manager.get_session):
            # Compare the complete target under the existing store's row lock so
            # owner authorization and all opaque options survive concurrent edits.
            for _attempt in range(3):
                config = load_stored_app_config_sync()
                target = config.get("remote_targets", {}).get("muse")
                if not isinstance(target, dict):
                    raise HTTPException(status_code=403, detail="Muse owner is not allowed")
                owners = target.get("allowed_owner_ids")
                if not isinstance(owners, list) or owner_id not in owners:
                    raise HTTPException(status_code=403, detail="Muse owner is not allowed")
                agents = target.get("allowed_agent_ids")
                if not isinstance(agents, list):
                    raise HTTPException(status_code=409, detail="Invalid Muse agent allowlist")
                updated = copy.deepcopy(target)
                if agent_id not in agents:
                    updated["allowed_agent_ids"].append(agent_id)
                if update_app_config_keys_sync(
                    {
                        _MUSE_REMOTE_TARGET_KEY: updated,
                    },
                    expected_values={
                        _MUSE_REMOTE_TARGET_KEY: target,
                    },
                ):
                    server.config.set(_MUSE_REMOTE_TARGET_KEY, updated)
                    return {"agent_id": agent_id, "allowed_agent_count": len(updated["allowed_agent_ids"])}
            raise HTTPException(status_code=409, detail="Muse target changed or could not be saved")
    # edition:personal end personal-ai


    @app.patch("/api/settings/batch")
    async def update_settings_batch(
        payload: SettingsBatchPayload,
        request: Request,
        _: None = Depends(require_auth),
    ):
        """Save several settings as one unit: every item is validated before any item is saved."""
        if not 1 <= len(payload.items) <= 30:
            raise HTTPException(status_code=400, detail="items must contain between 1 and 30 entries")
        changes = {item.key: item.value for item in payload.items}
        if len(changes) != len(payload.items):
            raise HTTPException(status_code=400, detail="Duplicate setting key")
        # Keys with their own save path (tests, team composition, ...) are single-key only.
        special = {
            "agent_jobs.team", "agent_jobs.model_catalog", "agent_jobs.model_lifecycle", "agent_jobs.model_selection",
            _EMBEDDING_MASTER_KEY, "search.embedding_resident", _PERSONAL_DEADLINE_CHAT_DRAFT_KEY,
        }
        # edition:personal begin personal-ai
        special |= {"gpt_dots.test", _MUSE_REMOTE_TARGET_KEY}
        # edition:personal end personal-ai
        for key in changes:
            if key in special:
                raise HTTPException(status_code=400, detail=f"Setting '{key}' cannot be saved in a batch")
        rejection = check_setting_changes(server.config, changes)
        if rejection:
            raise HTTPException(status_code=400, detail=rejection)
        # Phase 1: validate every item without saving.  Project Automation fields are validated against their
        # sibling fields, so they are validated while saving (phase 2) and undone with the rest on failure.
        sibling_validated = "model_routing.classes.project_automation."
        for item in payload.items:
            if item.key.startswith(sibling_validated) and item.key in ALLOWED_SETTINGS:
                continue
            await _update_setting(
                SettingsPayload(key=item.key, value=item.value, persist=payload.persist), request, dry_run=True
            )
        # Phase 2: save in order; a failure restores the keys this request already saved.
        previous = {key: copy.deepcopy(server.config.get(key)) for key in changes}
        saved: list[str] = []
        results = []
        try:
            for item in payload.items:
                result = await _update_setting(
                    SettingsPayload(key=item.key, value=item.value, persist=payload.persist), request
                )
                saved.append(item.key)
                results.append(json.loads(result.body) if isinstance(result, JSONResponse) else result)
        except Exception:
            for key in reversed(saved):
                try:
                    if payload.persist:
                        server.config.save_to_file(key, previous[key])
                    else:
                        server.config.set(key, previous[key])
                except Exception:  # noqa: BLE001 - report the original failure
                    logger.exception("Failed to restore setting %s after a failed batch save", key)
            raise
        return {"success": True, "results": results}

    @app.patch("/api/settings")
    async def update_setting(
        payload: SettingsPayload,
        request: Request,
        _: None = Depends(require_auth),
    ):
        rejection = check_setting_changes(server.config, {payload.key: payload.value})
        if rejection:
            raise HTTPException(status_code=400, detail=rejection)
        return await _update_setting(payload, request)

    async def _update_setting(payload: SettingsPayload, request: Request, dry_run: bool = False):
        """Update a configuration setting"""
        key = payload.key
        value = payload.value
        persist = payload.persist

        # edition:personal begin personal-ai
        if key == "gpt_dots.test":
            return await gpt_dots_connection_test(request)
        # edition:personal end personal-ai

        # edition:personal begin personal-ai
        if key == "claude_duet.channel_url":
            from ...services.claude_duet_transport import normalize_channel_url, owner_allowed
            from ...services.claude_duet_browser_transport import verify_channel_rebind
            from ...services.remote_agent_channel import RemoteAgentError

            getter = getattr(server, "_get_user_info_from_request", None)
            info = await getter(request) if callable(getter) else None
            owner = str(info.get("id") or info.get("user_id") or "").strip() if isinstance(info, dict) else ""
            if not owner_allowed(server.config, owner) or not await server._is_admin_user(request):
                raise HTTPException(status_code=403, detail="Claude Duet owner only")
            if dry_run or not persist or not isinstance(value, dict) or set(value) != {"expected", "channel_url"}:
                raise HTTPException(status_code=400, detail="Use one persistent Duet channel update with its previous URL")
            previous, new = value["expected"], normalize_channel_url(value["channel_url"])
            if not normalize_channel_url(previous) or not new or normalize_channel_url(previous) == new:
                raise HTTPException(status_code=400, detail="Invalid or unchanged Duet channel")
            if server.config.get(key) != previous:
                raise HTTPException(status_code=409, detail="Duet channel changed; read the current setting first")
            try:
                async with verify_channel_rebind(server.config, owner, new) as observed_model:
                    if not await asyncio.to_thread(update_app_config_keys_sync, {key: new},
                                                   expected_values={key: previous}):
                        raise HTTPException(status_code=409, detail="Duet channel changed or could not be saved")
                    server.config.set(key, new)
            except (RemoteAgentError, TimeoutError) as error:
                raise HTTPException(status_code=409, detail="The new Duet channel is not verified in the bound browser") from error
            return JSONResponse({"success": True, "key": key, "selected_model": observed_model})
        # edition:personal end personal-ai

        if key in {"agent_jobs.model_selection", "agent_jobs.model_catalog"}:
            if not await server._is_admin_user(request):
                raise HTTPException(status_code=403, detail="Administrator privileges required")
            from ...jobs import model_selection
            from ...jobs.model_catalog import model_catalog, validate_catalog
            from ...app_config_store import APP_CONFIG_MISSING

            if not persist or not isinstance(value, dict) or set(value) != {"settings", "expected"}:
                raise HTTPException(status_code=400, detail="モデル設定と編集前の値を指定してください")
            stored = await asyncio.to_thread(load_stored_app_config_sync)
            name = key.split(".")[1]
            saved = (stored.get("agent_jobs") or {}).get(name, APP_CONFIG_MISSING)
            catalog = model_catalog(stored)
            try:
                if name == "model_catalog":
                    # The editor exchanges complete public rows. Persist only writable deltas.
                    new = validate_catalog(value["settings"])
                    expected = validate_catalog(value["expected"])
                    current = validate_catalog(catalog)
                    if set(value["expected"]) != set(catalog):
                        raise HTTPException(status_code=409, detail="モデル一覧が変更されています。再取得してください")
                    if set(value["settings"]) != set(catalog):
                        raise ValueError("モデル一覧が一致しません")
                    # Keep unrecognized rows from a newer or external registration.
                    if isinstance(saved, dict):
                        new.update({ident: row for ident, row in saved.items() if ident not in catalog})
                else:
                    current = model_selection.settings(stored)

                    def complete_policy(raw, *, inherited):
                        raw = model_selection.without_retired({**raw, **inherited})
                        # The validator can fill defaults for a new installation. A
                        # replacement from an editor must not reset omitted bans.
                        policy = model_selection.validate(raw, catalog)
                        if (raw.keys() != policy.keys()
                                or raw["role_order"].keys() != policy["role_order"].keys()
                                or raw["roles"].keys() != policy["roles"].keys()
                                or any(raw["roles"][role].keys() != rule.keys()
                                       for role, rule in policy["roles"].items())):
                            raise ValueError("全役割の選出設定と順位を指定してください")
                        return policy

                    # An older editor preserves fields it cannot express, but
                    # two snapshots from the new editor still compare every field.
                    inherited = {field: current[field]
                                 for field in ("job_model_scope",
                                   "job_harness_scope", "purpose_allowance_policy", "free_trial_jobs")
                                 if field in current and all(isinstance(value[k], dict) and field not in value[k]
                                                             for k in ("settings", "expected"))}
                    new = complete_policy(value["settings"], inherited=inherited)
                    expected = complete_policy(value["expected"], inherited=inherited)
                    # Preserve the dormant value verbatim, without accepting it from an editor.
                    if isinstance(saved, dict) and "ethics_filter_models" in saved:
                        new["ethics_filter_models"] = saved["ethics_filter_models"]
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
            if current != expected or not await asyncio.to_thread(
                update_app_config_keys_sync, {key: new}, expected_values={key: saved}
            ):
                raise HTTPException(status_code=409, detail="モデル設定が変更されています。再取得してください")
            server.config.set(key, new)
            return JSONResponse({"success": True})

        if key == "agent_jobs.model_lifecycle":
            if not await server._is_admin_user(request):
                raise HTTPException(status_code=403, detail="Administrator privileges required")
            from ...jobs import model_ledger, model_lifecycle
            from ...app_config_store import APP_CONFIG_MISSING
            if (not persist or not isinstance(value, dict)
                    or set(value) != {"model_id", "record", "expected_updated_at"}):
                raise HTTPException(status_code=400, detail="Invalid model lifecycle settings")
            stored = await asyncio.to_thread(load_stored_app_config_sync)
            saved = (stored.get("agent_jobs") or {}).get("model_lifecycle", APP_CONFIG_MISSING)
            try:
                updated = model_lifecycle.apply_update(
                    {} if saved is APP_CONFIG_MISSING else saved, value["model_id"], value["record"],
                    value["expected_updated_at"],
                    model_lifecycle.known_ids(server.config, model_ledger.public_ledger(server.config)))
            except model_lifecycle.LifecycleConflict as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from None
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
            if not await asyncio.to_thread(update_app_config_keys_sync, {model_lifecycle.SETTING_KEY: updated},
                                           expected_values={model_lifecycle.SETTING_KEY: saved}):
                raise HTTPException(status_code=409, detail="モデル管理情報が変更されています。再取得してください")
            server.config.set(model_lifecycle.SETTING_KEY, updated)
            return JSONResponse({"success": True, "record": updated.get(value["model_id"])})

        if key == "agent_jobs.team":
            if not await server._is_admin_user(request):
                raise HTTPException(status_code=403, detail="Administrator privileges required")
            from ...app_config_store import APP_CONFIG_MISSING
            from ...jobs.model_ledger import SETTING_KEY, validate_disabled_models

            if (not persist or not isinstance(value, dict)
                    or set(value) != {"disabled_models", "expected_disabled_models"}):
                raise HTTPException(status_code=400, detail="無効なモデルと編集前の一覧を指定してください")
            try:
                updated = validate_disabled_models(value["disabled_models"])
                expected = validate_disabled_models(value["expected_disabled_models"])
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None

            async with disabled_models_lock:
                stored = await asyncio.to_thread(load_stored_app_config_sync)
                saved = (stored.get("agent_jobs") or {}).get("disabled_models", APP_CONFIG_MISSING)
                current = [] if saved is APP_CONFIG_MISSING else saved
                if not isinstance(current, list) or not all(isinstance(item, str) for item in current) or expected != sorted(current):
                    raise HTTPException(status_code=409, detail="モデル設定が変更されています。再取得してください")
                if dry_run:
                    return JSONResponse({"success": True})
                if not await asyncio.to_thread(update_app_config_keys_sync, {SETTING_KEY: updated},
                                               expected_values={SETTING_KEY: saved}):
                    raise HTTPException(status_code=409, detail="モデル設定が変更されています。再取得してください")
                server.config.set(SETTING_KEY, updated)
            return JSONResponse({"success": True})

        # edition:personal begin personal-ai
        if key == _MUSE_REMOTE_TARGET_KEY:
            # The remote target is a privileged, profile-gated server setting
            # even when cookie authentication is disabled for local operation.
            if not await server._is_admin_user(request):
                raise HTTPException(
                    status_code=403,
                    detail="Administrator privileges required",
                )
            if not _muse_remote_target_profile_enabled():
                raise HTTPException(
                    status_code=403,
                    detail="This setting is disabled in the current profile",
                )
            try:
                raw_request_payload = await request.json()
            except Exception:
                raw_request_payload = None
            if (
                not isinstance(raw_request_payload, dict)
                or raw_request_payload.get("persist") is not True
            ):
                raise HTTPException(
                    status_code=400,
                    detail="Muse remote target settings must be persisted",
                )
            pin_keys = {"chat_agent_id", "chat_agent_revision_id", "agent_revision_id", "revision_id"}
            if isinstance(value, dict) and pin_keys & value.keys():
                raise HTTPException(status_code=409, detail="Use canonical binding settings")
            try:
                value = _validate_muse_remote_target(value)
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail="Invalid Muse remote target settings",
                ) from None

            try:
                async with muse_section(config=server.config, session_factory=server._db_manager.get_session):
                    target = _read_stored_muse_target()
                    updated = copy.deepcopy(value)
                    if isinstance(target, dict):
                        for pin in pin_keys:
                            if pin in target:
                                updated[pin] = copy.deepcopy(target[pin])
                    if not update_app_config_keys_sync(
                        {key: updated}, expected_values={key: target}
                    ):
                        raise HTTPException(status_code=409, detail="Muse target changed or could not be saved")
                    server.config.set(key, updated)
                    value = updated

                    logger.info(
                        "Setting updated: %s = %s (persist=%s)",
                        key,
                        format_setting_log_value(key, value),
                        True,
                    )
                    return JSONResponse(
                        public_setting_patch_payload(key, value, persisted=True)
                    )
            except HTTPException:
                raise
            except Exception as exc:
                logger.error(
                    "Failed to update setting: key=%s exception_type=%s",
                    key,
                    type(exc).__name__,
                )
                raise HTTPException(
                    status_code=500,
                    detail="Failed to update setting",
                ) from None
        # edition:personal end personal-ai

        if key in {_EMBEDDING_MASTER_KEY, "search.embedding_resident"}:
            # The embedding master switch is a privileged server setting even
            # when cookie authentication is disabled for local operation.  Refuse here so a
            # non-admin request is rejected before value validation,
            # persistence and any runtime notification.
            if not await server._is_admin_user(request):
                raise HTTPException(
                    status_code=403,
                    detail="Administrator privileges required",
                )

        # edition:personal begin personal-ai
        if key == _DOLA_BASIC_CHAT_ENABLED_KEY:
            from ...services.dola_basic_chat import owner_matches

            getter = getattr(server, "_get_user_info_from_request", None)
            info = await getter(request) if callable(getter) else None
            owner = str(info.get("id") or info.get("user_id") or "").strip() if isinstance(info, dict) else ""
            if not owner_matches(server.config, owner) or not await server._is_admin_user(request):
                raise HTTPException(status_code=403, detail="Dola Basic Chat owner only")
            if not persist:
                raise HTTPException(status_code=400, detail=f"{key} must be persisted")
        # edition:personal end personal-ai

        if key == _PERSONAL_DEADLINE_CHAT_DRAFT_KEY:
            # This is a privileged feature gate even when cookie auth is
            # disabled for local operation.
            if not await server._is_admin_user(request):
                raise HTTPException(
                    status_code=403,
                    detail="Administrator privileges required",
                )

        if getattr(server, "auth_enabled", True) and not await server._is_admin_user(
            request
        ):
            raise HTTPException(
                status_code=403, detail="Administrator privileges required"
            )

        if is_admin_only_setting_key(key) and not await server._is_admin_user(request):
            raise HTTPException(
                status_code=403, detail="Administrator privileges required"
            )

        # Validate the key is allowed
        if key not in ALLOWED_SETTINGS:
            raise HTTPException(
                status_code=400,
                detail=f"Setting '{key}' is not configurable via WebUI",
            )

        # Validate value type and constraints
        setting_schema = ALLOWED_SETTINGS[key]
        try:
            if setting_schema["type"] == "bool":
                if key in {
                    _PERSONAL_DEADLINE_CHAT_DRAFT_KEY,
                    "search.embedding_resident",
                    _PC_BRIDGE_REMOTE_ENABLED_KEY,
                    # edition:personal begin personal-ai
                    _DOLA_BASIC_CHAT_ENABLED_KEY,
                    # edition:personal end personal-ai
                }:
                    if not isinstance(value, bool):
                        raise ValueError(f"Setting '{key}' must be a boolean")
                elif not isinstance(value, bool):
                    value = str(value).lower() in ("true", "1", "yes")
                if value and key in {"model_routing.classes.vision.inherit", "model_routing.classes.clip_ingest.inherit"}:
                    raise ValueError("この用途にはモデルを指定してください")
            elif setting_schema["type"] == "float":
                value = float(value)
                if "min" in setting_schema and value < setting_schema["min"]:
                    raise ValueError(f"Value must be >= {setting_schema['min']}")
                if "max" in setting_schema and value > setting_schema["max"]:
                    raise ValueError(f"Value must be <= {setting_schema['max']}")
            elif setting_schema["type"] == "enum":
                if value not in setting_schema["values"]:
                    raise ValueError(
                        f"Value must be one of: {setting_schema['values']}"
                    )
            elif setting_schema["type"] == "str":
                if key == "cloud_advisor.model":
                    # Empty means use canonical_model_for_provider() at
                    # consultation time; this is an intentional setting.
                    value = "" if value is None else str(value).strip()
                else:
                    if key == "search.openai_model" and (
                        not isinstance(value, str) or not value.strip()
                    ):
                        raise ValueError("OpenAI検索モデルを指定してください")
                    value = str(value).strip()
                    # edition:personal begin personal-ai
                    if key == "gpt_dots.target" and value and not re.fullmatch(r"[DU][A-Z0-9]+", value):
                        raise ValueError("Slack の宛先は U で始まるメンバー ID または D で始まる DM ID を指定してください。Bot ID は別欄に入力してください。")
                    # edition:personal end personal-ai
                    # edition:personal begin personal-ai
                    if key == "gpt_dots.bot_id" and value and not re.fullmatch(r"B[A-Z0-9]+", value):
                        raise ValueError("Slack Bot ID は B で始まる ID を指定してください")
                    # edition:personal end personal-ai
                    if key == "web_acquisition.firecrawl_local.patched_sha256":
                        if value and not re.fullmatch(r"[0-9a-fA-F]{64}", value):
                            raise ValueError("Firecrawl Local の SHA-256 は16進数64桁で指定してください")
                        value = value.lower()
                    # edition:personal begin personal-ai
                    if key == "chatgpt_web.profile_dir" and not value:
                        raise ValueError("ChatGPT会話プロファイルの保存先を指定してください")
                    # edition:personal end personal-ai
                    if key in {
                        "web_acquisition.adaptive_storage_path",
                        "web_acquisition.firecrawl_local.binary_path",
                        "web_acquisition.firecrawl_local.home_dir",
                        "web_acquisition.firecrawl_local.chrome_path",
                    }:
                        if any(ch in value for ch in ("\x00", "\r", "\n")):
                            raise ValueError("無効な文字が含まれています")
                        if value.lower().startswith(("http://", "https://")):
                            raise ValueError("Firecrawl Localの設定に外部URLは指定できません（ローカルパスのみ）")
            elif setting_schema["type"] == "int":
                if isinstance(value, bool):
                    raise ValueError(f"Setting '{key}' must be an integer")
                if isinstance(value, float) and not value.is_integer():
                    raise ValueError(f"Setting '{key}' must be an integer")
                try:
                    value = int(value)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError(f"Setting '{key}' must be an integer") from exc
                if "min" in setting_schema and value < setting_schema["min"]:
                    raise ValueError(
                        f"Setting '{key}' must be >= {setting_schema['min']}"
                    )
                if "max" in setting_schema and value > setting_schema["max"]:
                    raise ValueError(
                        f"Setting '{key}' must be <= {setting_schema['max']}"
                    )
            elif setting_schema["type"] == "str_list":
                if key == "search.local_engines" and isinstance(value, list) and any(
                    not isinstance(item, str) for item in value
                ):
                    raise ValueError("Value must be a list of strings")
                if isinstance(value, str):
                    value = [
                        item.strip()
                        for item in value.split(",")
                        if item.strip()
                    ]
                elif isinstance(value, list):
                    value = [
                        str(item or "").strip()
                        for item in value
                        if str(item or "").strip()
                    ]
                else:
                    raise ValueError("Value must be a list of strings")
                if key == "search.local_engines":
                    value = get_local_search_engines({"search": {"local_engines": value}})
                    if not set(value) <= LOCAL_SEARCH_ENGINE_VALUES:
                        raise ValueError("Unknown local search engine")
                if key == "llm_provider_visibility.hidden_provider_ids":
                    value = _normalize_provider_visibility_ids(value)
            elif setting_schema["type"] == "uuid_list":
                if not isinstance(value, list) or not value:
                    raise ValueError("Value must be a non-empty list of UUID strings")
                if len(value) > setting_schema["max"]:
                    raise ValueError(
                        f"Value must contain no more than {setting_schema['max']} UUIDs"
                    )
                normalized_ids: list[str] = []
                seen_ids: set[str] = set()
                for item in value:
                    if not isinstance(item, str):
                        raise ValueError("Value must contain only UUID strings")
                    try:
                        normalized_id = str(uuid.UUID(item))
                    except (ValueError, AttributeError):
                        raise ValueError("Value must contain only UUID strings") from None
                    if normalized_id in seen_ids:
                        raise ValueError("Value must not contain duplicate UUIDs")
                    seen_ids.add(normalized_id)
                    normalized_ids.append(normalized_id)
                value = normalized_ids
            elif setting_schema["type"] == "object":
                if key == "browser_agent":
                    value = validate_browser_settings_update(value)
                if not isinstance(value, dict):
                    raise ValueError("Value must be an object")
                if key == "llm_provider_visibility":
                    value = {
                        "hidden_provider_ids": _normalize_provider_visibility_ids(
                            value.get("hidden_provider_ids", [])
                        )
                    }
            if key.startswith("model_routing.classes.project_automation."):
                from ...services.project_automation_model import (
                    ProjectAutomationRouteError,
                    resolve_project_automation_route,
                )

                current_route = server.config.get(
                    "model_routing.classes.project_automation",
                    {},
                )
                candidate_route = (
                    dict(current_route)
                    if isinstance(current_route, dict)
                    else {}
                )
                route_field = key.rsplit(".", 1)[-1]
                # The legacy scalar editor can be used alongside the current
                # atomic picker. Never bind a stored secret to a new destination.
                if route_field == "provider" and (
                    str(value or "").strip().casefold() !=
                    str(candidate_route.get("provider") or "").strip().casefold()
                ) and any(str(candidate_route.get(field) or "").strip() for field in ("api_key", "base_url")):
                    raise ValueError("提供元を変更する前に専用のキーと接続先を解除してください。")
                if route_field == "base_url" and str(candidate_route.get("api_key") or "").strip() and (
                    str(value or "").strip() != str(candidate_route.get("base_url") or "").strip()
                ):
                    raise ValueError("接続先を変更する前に専用のキーを解除してください。")
                candidate_route[route_field] = value
                candidate_config = {
                    "llm_provider": server.config.get("llm_provider", ""),
                    "llm_model": server.config.get("llm_model", ""),
                    "model_routing": {
                        "classes": {
                            "project_automation": candidate_route,
                        }
                    },
                }
                try:
                    resolve_project_automation_route(candidate_config)
                except ProjectAutomationRouteError as exc:
                    raise ValueError(str(exc)) from exc
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

        # Enterprise SGLang is a paired Compose service, not a user-selectable
        # arbitrary OpenAI-compatible endpoint.  Reject route values at the
        # settings boundary as well as in the client factory, so clip ingest
        # and role routing cannot persist a model that the server does not serve.
        if Features.is_enterprise():
            route_prefix = None
            route_field = None
            parts = key.split(".")
            if (
                len(parts) == 4
                and parts[:2] == ["model_routing", "classes"]
                and parts[-1] in {"provider", "model"}
            ):
                route_prefix = ".".join(parts[:3])
                route_field = parts[-1]
            elif (
                len(parts) == 4
                and parts[:2] == ["model_routing", "overrides"]
                and parts[-1] in {"provider", "model"}
            ):
                route_prefix = ".".join(parts[:3])
                route_field = parts[-1]
            if route_prefix and route_field:
                provider = (
                    str(value or "").strip()
                    if route_field == "provider"
                    else str(server.config.get(f"{route_prefix}.provider", "") or "").strip()
                )
                model = (
                    str(value or "").strip()
                    if route_field == "model"
                    else str(server.config.get(f"{route_prefix}.model", "") or "").strip()
                )
                if provider.lower() == "sglang" and model:
                    try:
                        enforce_enterprise_sglang_model(
                            server.config, provider, model
                        )
                    except (RuntimeError, ValueError) as exc:
                        raise HTTPException(status_code=400, detail=str(exc)) from exc

        # 会社版では、全員に効く送信の方針は管理者だけが変える。
        # 利用者ごとの伏せ字のオン/オフは本人の設定(/api/users/me/settings)にある。
        if (
            Features.is_enterprise()
            and key.startswith(("external_model_privacy.", "cloud_advisor."))
            and not await server._is_admin_user(request)
        ):
            raise HTTPException(status_code=403, detail="Administrator privileges required")

        if Features.is_enterprise() and (
            key in {
                "mcp_enabled",
            }
            or key.startswith("model_routing.media.")
        ) and value is not False:
            raise HTTPException(
                status_code=403,
                detail="This setting is disabled in the Enterprise profile",
            )

        # The embedding master flag must land in the DB: the runtime observer
        # reads the persisted row, so an in-memory-only update would silently
        # desync the gate from what the operator approved.  Refuse before any
        # config mutation.
        if key in {_EMBEDDING_MASTER_KEY, "search.embedding_resident"} and not persist:
            raise HTTPException(
                status_code=400,
                detail=f"{key} must be persisted",
            )

        if dry_run:
            return None

        # Apply the setting
        try:
            if persist:
                # Save to both memory and DB
                success = server.config.save_to_file(key, value)
                if not success:
                    raise HTTPException(
                        status_code=500,
                        detail="Failed to persist setting to DB",
                    )
                if key == OPENROUTER_ENABLE_TOOLS_KEY:
                    # The store wrote the provenance with the value; mirror it.
                    server.config.set(
                        OPENROUTER_ENABLE_TOOLS_SOURCE_PATH,
                        OPENROUTER_ENABLE_TOOLS_USER_PROVENANCE,
                    )
            else:
                # Only update in memory
                server.config.set(key, value)

            # Persistence succeeded (the call above raises otherwise), so the
            # DB row now carries the master flag; tell an already-live embedding
            # wrapper without creating one.  The shared observation cache is
            # dropped first so no runtime notification can leave a stale ON.
            if key == _EMBEDDING_MASTER_KEY:
                invalidate_runtime_embedding_cache(value if isinstance(value, bool) else None)
                _sync_embedding_master_runtime(value)
                if value and server.config.get("search.embedding_resident", False) is True:
                    server.apply_embedding_resident(True)

            if key == "search.embedding_resident":
                server.apply_embedding_resident(value)

            if key == "browser_agent":
                from ...services.pc_bridge_service import get_pc_bridge_hub
                await get_pc_bridge_hub().sync_dedicated_gate()

            if key == _PC_BRIDGE_REMOTE_ENABLED_KEY and value is False:
                from ...services.pc_bridge_service import get_pc_bridge_hub

                hub = get_pc_bridge_hub()
                with hub.lock:
                    connections = list(hub.connections.values())
                for connection in connections:
                    try:
                        await asyncio.wait_for(
                            hub._on_loop(
                                connection,
                                connection.socket.close(
                                    code=4003,
                                    reason="pc_bridge_remote_disabled",
                                ),
                            ),
                            timeout=5,
                        )
                    except Exception:
                        logger.warning(
                            "PC Bridge connection close failed after remote disable"
                        )
                    finally:
                        hub.detach(connection)

            logger.info(
                "Setting updated: %s = %s (persist=%s)",
                key,
                format_setting_log_value(key, value),
                persist,
            )
            return JSONResponse(
                public_setting_patch_payload(key, value, persisted=persist)
            )
        except HTTPException:
            raise
        except Exception as exc:
            logger.error(
                "Failed to update setting: key=%s exception_type=%s",
                key,
                type(exc).__name__,
            )
            raise HTTPException(
                status_code=500,
                detail="Failed to update setting",
            ) from None
