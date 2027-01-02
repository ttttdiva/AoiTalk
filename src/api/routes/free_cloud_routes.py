"""Secret-safe owner interface for the free-only cloud LLM providers.

The key itself is saved through ``/api/llm/provider-settings``; this module validates the few
extra settings (account id, free-plan confirmation) and verifies a saved
key with one real request before the provider is treated as usable.
"""
from __future__ import annotations

import re
from typing import Any

from src.api.operations import Depends
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr

from ...llm import free_cloud_providers as free_cloud

_ACCOUNT_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")


def free_cloud_setting_changes(provider: str, body: dict[str, Any]) -> dict[str, Any]:
    spec = free_cloud.PROVIDERS[provider]
    changes: dict[str, Any] = {}
    account = body.get("account_id")
    if isinstance(account, str) and account.strip():
        if not spec.account_env:
            raise HTTPException(status_code=400, detail="このプロバイダーにアカウント ID は不要です")
        if not _ACCOUNT_ID_RE.fullmatch(account.strip()):
            raise HTTPException(status_code=400, detail="アカウント ID は 32 桁の16進数で指定してください")
        changes[spec.account_config] = account.strip()
    if "free_plan_confirmed" in body:
        if not spec.confirm_env:
            raise HTTPException(status_code=400, detail="free_plan_confirmed はこのプロバイダーでは指定できません")
        if not isinstance(body["free_plan_confirmed"], bool):
            raise HTTPException(status_code=400, detail="free_plan_confirmed は真偽値で指定してください")
        changes[spec.confirm_config] = body["free_plan_confirmed"]
    return changes


class FreeCloudSettingsUpdate(BaseModel):
    """Owner settings other than the key (which goes through ``/api/llm/provider-settings``)."""

    model_config = ConfigDict(extra="forbid")
    account_id: StrictStr | None = None
    free_plan_confirmed: StrictBool | None = None


def refresh_env_credentials(config: Any, provider: str) -> None:
    """Read the current dotenv for an explicit verification, without a server restart."""
    from pathlib import Path
    from dotenv import dotenv_values
    root = getattr(config, "root_dir", None)
    if root is None or not callable(getattr(config, "set", None)):
        return
    path = Path(root) / ".env"
    if not path.is_file():
        return
    values = dotenv_values(path, interpolate=False)
    spec = free_cloud.PROVIDERS[provider]
    # UI-saved values are authoritative until a dotenv credential is explicitly supplied.
    key = next((str(values.get(name) or "").strip() for name in spec.key_env if str(values.get(name) or "").strip()), "")
    if key:
        config.set(spec.key_config, key)
    if spec.account_env:
        account = str(values.get(spec.account_env) or "").strip()
        if _ACCOUNT_ID_RE.fullmatch(account):
            config.set(spec.account_config, account)


async def verify_and_activate(config: Any, provider: str, persist_config_changes) -> dict[str, Any]:
    """Verify a saved key with one real request, remember the verified key and activate the provider.

    Only fixed result fields are returned: never the key, the request or the response body.
    """
    spec = free_cloud.PROVIDERS[provider]
    result = await free_cloud.verify_provider(config, provider, save=False)
    if result.get("verified") and spec.key_required:
        persist_config_changes(
            config, {spec.verified_config: free_cloud.key_fingerprint(free_cloud.configured_key(config, provider))})
    safe = {k: result.get(k) for k in ("provider", "model", "ok", "http", "error", "resp_model",
                                       "tool_calls", "tools_verified", "substituted", "verified")}
    return {**safe, "state": free_cloud.setup_state(config, provider)}


async def verify_pending_providers(config: Any, persist_config_changes) -> None:
    """One bounded startup pass for newly configured keys; no repeated polling."""
    import asyncio
    import logging
    logger = logging.getLogger(__name__)
    for provider in free_cloud.PROVIDER_IDS:
        if free_cloud.unavailable_reason(config, provider) != "connection_not_verified":
            continue
        try:
            await asyncio.wait_for(verify_and_activate(config, provider, persist_config_changes), timeout=75)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Free cloud startup verification deferred: provider=%s error=%s", provider, type(exc).__name__)


def should_verify_on_settings_update(config: Any, provider: str, changes: dict[str, Any]) -> bool:
    """Only spend a live connection-check request when credentials/plan just became verifiable."""
    spec = free_cloud.PROVIDERS[provider]
    if not spec.key_required or not free_cloud.configured_key(config, provider):
        return False
    if spec.account_config in changes:
        return True
    if free_cloud.key_verified(config, provider):
        return False
    return changes.get(spec.confirm_config) is True


def register_free_cloud_routes(app, server, require_admin, persist_config_changes) -> None:
    async def verify_on_startup():
        await verify_pending_providers(server.config, persist_config_changes)

    startup = getattr(server, "_startup_background_tasks", None)
    if isinstance(startup, list):
        startup.append(verify_on_startup)

    @app.get("/api/llm/free-cloud")
    async def list_free_cloud(_: None = Depends(require_admin)):
        return JSONResponse({"providers": [free_cloud.setup_state(server.config, pid) for pid in free_cloud.PROVIDER_IDS]})

    @app.post("/api/llm/free-cloud/{provider}/verify")
    async def verify_free_cloud(provider: str, _: None = Depends(require_admin)):
        if provider not in free_cloud.PROVIDERS:
            raise HTTPException(status_code=404, detail="未対応のプロバイダーです")
        refresh_env_credentials(server.config, provider)
        return JSONResponse(await verify_and_activate(server.config, provider, persist_config_changes))

    @app.post("/api/llm/free-cloud/{provider}/settings")
    async def update_free_cloud_settings(provider: str, update: FreeCloudSettingsUpdate, _: None = Depends(require_admin)):
        if provider not in free_cloud.PROVIDERS:
            raise HTTPException(status_code=404, detail="未対応のプロバイダーです")
        changes = free_cloud_setting_changes(provider, update.model_dump(exclude_none=True))
        if changes:
            persist_config_changes(server.config, changes)
        if should_verify_on_settings_update(server.config, provider, changes):
            # A saved key or account becomes usable only after one real request succeeds.
            return JSONResponse(await verify_and_activate(server.config, provider, persist_config_changes))
        return JSONResponse({"provider": provider, "state": free_cloud.setup_state(server.config, provider)})
