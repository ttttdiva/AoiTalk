"""投稿・メディア運用の操作(``OperationsService`` に足す。個人版だけ)。"""
from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from inspect import isawaitable
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from typing import Any
from uuid import UUID

from ...memory.models import (
    ExternalAction,
    ExternalActionApproval,
    ExternalActionAttempt,
    ExternalConnection,
    MediaPlatformCredential,
    OperationEvent,
    media_credential_state_hash,
)
from ...memory.models.media_operations import PersonaRevision
from ...memory.models.media_operations_content import (
    CONTENT_VARIANT_PLATFORM_VALUES,
    ContentVariant,
    ContentVariantRevision,
    QAAssessment,
    RightsAssessment,
)
from ...memory.models.media_operations_research import ContentItem
from ...memory.models.media_operations_setup import PlatformAccount, PlatformAccountRevision
from ...memory.models.media_provider_capability import MediaProviderCapabilitySnapshot
from ...security.media_credential_crypto import (
    MediaCredentialCryptoError,
    canonical_payload,
    decrypt_media_credential,
    media_credential_ciphertext_key_id,
)
from ...services.media_provider_capability_registry import effective_operation_status, get_provider_capability


class _Ops:
    """``operations_service`` は自分の組み立て中にこの module を読むため、名前は実行時に引く。"""

    def __getattr__(self, name: str):
        from ...services import operations_service

        return getattr(operations_service, name)


ops = _Ops()


MEDIA_ACTION_TYPES = frozenset(
    {
        "media.publish_content",
        "media.update_content",
        "media.delete_content",
        "media.release_product",
    }
)


MEDIA_PLATFORM_VALUES = tuple(str(item) for item in CONTENT_VARIANT_PLATFORM_VALUES)


# Manual fallback metadata remains separate from installed official adapters.
# A recorded manual attempt does not establish a provider publication receipt.
MEDIA_ADAPTER_STATUS: dict[str, dict[str, Any]] = {
    platform: {
        "platform": platform,
        "status": "manual",
        "mode": "manual",
        "provider_calls": False,
        "available": True,
    }
    for platform in MEDIA_PLATFORM_VALUES
}


def _media_revision_content_hash(revision: Any) -> str:
    """Recompute the immutable WS5 revision digest at the publication gate.

    A stored ``content_hash`` is evidence, not authority.  Recomputing the
    digest here prevents a tampered revision whose hash was left unchanged
    from satisfying the QA/Rights readiness check.
    """

    return ops.sha256_json(
        {
            "content_item_id": str(revision.content_item_id),
            "content_item_hash": revision.content_item_hash,
            "persona_revision_id": str(revision.persona_revision_id),
            "persona_revision_hash": revision.persona_revision_hash,
            "platform_account_id": (
                str(revision.platform_account_id)
                if revision.platform_account_id
                else None
            ),
            "platform_account_revision_id": (
                str(revision.platform_account_revision_id)
                if revision.platform_account_revision_id
                else None
            ),
            "platform_account_revision_hash": revision.platform_account_revision_hash,
            "platform": revision.platform,
            "payload": revision.payload_json,
            "generation_output_refs": revision.generation_output_refs_json,
            "source_evidence": revision.source_evidence_json,
        }
    )


def _media_assessment_hash(assessment: Any, revision: Any) -> str:
    """Recompute an append-only QA/Rights digest at the publication gate."""

    policy_id = getattr(assessment, "policy_revision_id", None)
    return ops.sha256_json(
        {
            "revision_id": str(revision.id),
            "revision_hash": revision.content_hash,
            "policy_revision_id": str(policy_id) if policy_id else None,
            "policy_revision_hash": assessment.policy_revision_hash,
            "result": assessment.result,
            "checks": list(getattr(assessment, "checks_json", None) or []),
            "findings": list(getattr(assessment, "findings_json", None) or []),
            "evidence": list(getattr(assessment, "evidence_json", None) or []),
        }
    )


def _normalize_media_action_type(value: Any) -> str:
    """Return one of the four explicitly supported MediaOps action keys."""

    normalized = str(getattr(value, "value", value) or "").strip().lower()
    aliases = {
        "publish": "media.publish_content",
        "update": "media.update_content",
        "delete": "media.delete_content",
        "release": "media.release_product",
    }
    normalized = aliases.get(normalized, normalized)
    if normalized not in MEDIA_ACTION_TYPES:
        raise ops.OperationsValidationError(
            "action_type must be one of media.publish_content, media.update_content, "
            "media.delete_content, or media.release_product"
        )
    return normalized


def _normalized_media_mapping(
    value: Any,
    field: str,
    *,
    default: Mapping[str, Any] | None = None,
    max_bytes: int = 32_000,
) -> dict[str, Any]:
    """Normalize a bounded semantic mapping used by a MediaOps proposal."""

    if value is None:
        value = default or {}
    if not isinstance(value, Mapping):
        raise ops.OperationsValidationError(f"{field} must be an object")
    ops._reject_protected_input_keys(value, field=field)
    normalized = ops._json_safe(dict(value))
    if not isinstance(normalized, dict):  # pragma: no cover - _json_safe contract
        raise ops.OperationsValidationError(f"{field} must be an object")
    if len(ops.canonical_json(normalized).encode("utf-8")) > max_bytes:
        raise ops.OperationsValidationError(f"{field} exceeds {max_bytes} bytes")
    return normalized


def _normalize_media_hash(value: Any, field: str, *, required: bool = False) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ops.OperationsValidationError(f"{field} is required")
        return None
    rendered = str(value).strip().lower()
    if len(rendered) != 64 or any(char not in "0123456789abcdef" for char in rendered):
        raise ops.OperationsValidationError(f"{field} must be a SHA-256 value")
    return rendered


def _normalize_media_platform(value: Any) -> str:
    rendered = str(getattr(value, "value", value) or "").strip().lower()
    if rendered not in MEDIA_PLATFORM_VALUES:
        raise ops.OperationsValidationError(
            "platform must be one of x, pixiv, dlsite, patreon, youtube, instagram, fanza, tiktok"
        )
    return rendered


def _media_provider_operation(action_type: Any, payload: Mapping[str, Any] | None) -> str:
    """Map one typed MediaOps action to the closed registry operation set."""

    from ...services.media_publication_contract import publication_operation
    return publication_operation(str(action_type or "").strip().lower(), payload)


class MediaKernel:
    """``OperationsService`` の投稿・メディア運用の部分。"""

    async def _lock_media_account_actions(self, session: Any, account_id: UUID) -> list[Any]:
        """Media writers lock Action(s), then Account, Persona and Connection.

        Binding changes touch multiple Actions; deterministic UUID order avoids
        cycles with another binding writer. This must run before Account locks.
        """
        return await self._scalars(session, select(ExternalAction)
            .where(ExternalAction.platform_account_id == account_id)
            .order_by(ExternalAction.id).with_for_update()
            .execution_options(populate_existing=True))

    @staticmethod
    def _require_media_models() -> None:
        if any(
            model is None
            for model in (
                ContentItem,
                ContentVariant,
                ContentVariantRevision,
                QAAssessment,
                RightsAssessment,
                PersonaRevision,
                PlatformAccount,
                PlatformAccountRevision,
            )
        ):
            raise ops.OperationsValidationError("MediaOps content models are unavailable")

    @staticmethod
    def _require_provider_models() -> None:
        if MediaProviderCapabilitySnapshot is None:
            raise ops.OperationsInvalidTransitionError(
                "MediaOps provider capability snapshots are unavailable"
            )

    @staticmethod
    def _media_account_revision_content_hash(revision: Any) -> str:
        """Recompute the immutable PlatformAccountRevision digest."""

        return ops.sha256_json(
            {
                "display_name": revision.display_name,
                "publish_capability": revision.publish_capability,
                "media_capability": revision.media_capability,
                "analytics_capability": revision.analytics_capability,
                "credential_status": revision.credential_status,
                "remote_url": revision.remote_url,
                "adapter_ref": revision.adapter_ref,
            }
        )

    @staticmethod
    def _provider_observation(binding: Mapping[str, Any]) -> dict[str, Any]:
        """Build only the redacted observation accepted by the registry."""

        credential = binding.get("credential")
        account_revision = binding.get("account_revision")
        caps = getattr(credential, "capabilities", None)
        if not isinstance(caps, Mapping):
            caps = {}
        return {
            "status": str(getattr(credential, "status", "unknown") or "unknown"),
            "identity": str(caps.get("identity", "unknown") or "unknown"),
            "publish": str(caps.get("publish", "unknown") or "unknown"),
            "media": str(
                caps.get("media", getattr(account_revision, "media_capability", "unknown"))
                or "unknown"
            ),
            "analytics": str(
                caps.get(
                    "analytics",
                    getattr(account_revision, "analytics_capability", "unknown"),
                )
                or "unknown"
            ),
        }

    async def _assert_media_provider_readiness(
        self,
        session: Any,
        actor: Any,
        binding: Mapping[str, Any],
        *,
        action_type: str,
        payload: Mapping[str, Any],
        capability_snapshot_id: UUID | str | None,
        capability_snapshot_hash: str | None,
        adapter_key: str | None,
        adapter_version: str | None,
        credential_state_hash: str | None,
        execution_key: str | None,
    ) -> dict[str, Any]:
        """Validate the full provider execution authority tuple.

        This check is intentionally called both while proposing a provider
        action and immediately before starting its attempt.  It accepts only
        the redacted vault observation and immutable snapshot row; no provider
        request/response body is ever passed through this boundary.
        """

        await self._assert_human(actor)
        self._require_provider_models()
        account = binding.get("account")
        account_revision = binding.get("account_revision")
        credential = binding.get("credential")
        from ...services.media_bridge_connection import manual_bridge
        if manual_bridge(binding.get("connection")):
            raise ops.OperationsInvalidTransitionError("Bridge browser identity does not authorize official API publication")
        if account is None or account_revision is None or credential is None:
            raise ops.OperationsInvalidTransitionError(
                "provider execution requires a pinned account, account revision, and verified credential"
            )

        from ...services.media_publication_contract import official_write_blockers
        blockers = official_write_blockers(str(binding["platform"]), payload)
        if blockers:
            raise ops.OperationsInvalidTransitionError("provider publication is blocked: " + ", ".join(blockers))
        # Resolve only an entirely omitted tuple, from a human-established
        # snapshot. Supplied stale/partial authority is never silently rebound.
        if all(value is None for value in (capability_snapshot_id, capability_snapshot_hash,
                adapter_key, adapter_version, credential_state_hash)):
            from ...services.media_provider_readiness_service import MediaProviderReadinessService
            authority = await MediaProviderReadinessService().resolve_execution_binding(
                session, actor, account.id, operation=_media_provider_operation(action_type, payload))
            if authority is None:
                raise ops.OperationsInvalidTransitionError("a current human-established provider capability snapshot is required")
            capability_snapshot_id = authority["capability_snapshot_id"]
            capability_snapshot_hash = authority["capability_snapshot_hash"]
            adapter_key = authority["adapter_key"]
            adapter_version = authority["adapter_version"]
            credential_state_hash = authority["credential_state_hash"]
        elif credential_state_hash is None and all(value is not None for value in (
                capability_snapshot_id, capability_snapshot_hash, adapter_key, adapter_version)):
            # The wire DTO may pin the public snapshot without a credential
            # digest. Complete only that server-owned field from the freshly
            # verified binding; all supplied snapshot/route pins are still
            # compared against that credential and account below.
            credential_state_hash = binding.get("credential_state_hash")

        snapshot_uuid = ops._as_uuid(capability_snapshot_id, "capability_snapshot_id")
        if snapshot_uuid is None:
            raise ops.OperationsValidationError("capability_snapshot_id is required for a supplied authority tuple")
        snapshot_hash = _normalize_media_hash(
            capability_snapshot_hash,
            "capability_snapshot_hash",
            required=True,
        )
        adapter_key_value = ops._normalize_provider_adapter_value(
            adapter_key,
            "adapter_key",
            required=True,
            max_bytes=128,
        )
        adapter_version_value = ops._normalize_provider_adapter_value(
            adapter_version,
            "adapter_version",
            required=True,
            max_bytes=32,
        )
        credential_hash = _normalize_media_hash(
            credential_state_hash,
            "credential_state_hash",
            required=True,
        )
        execution_key_value = ops._text(
            execution_key,
            "execution_key",
            required=True,
            max_bytes=255,
        )
        assert execution_key_value is not None
        execution_key_value = execution_key_value.strip()
        if not execution_key_value:
            raise ops.OperationsValidationError("execution_key must not be empty")

        snapshot = await self._get_or_404(
            session,
            MediaProviderCapabilitySnapshot,
            snapshot_uuid,
            "capability_snapshot_id",
        )
        await self._assert_entity_access(session, actor, snapshot, permission="read")
        expected_platform = str(binding["platform"])
        operation = _media_provider_operation(action_type, payload)
        if (
            snapshot.provider != expected_platform
            or snapshot.operation != operation
            or snapshot.platform_account_id != account.id
            or snapshot.account_revision_id != account_revision.id
            or snapshot.credential_id != credential.id
            or str(snapshot.account_type or "") != str(account.account_type or "")
            or snapshot.project_id != binding.get("project_id")
            or snapshot.owner_user_id != binding.get("owner_user_id")
        ):
            raise ops.OperationsConflictError(
                "capability snapshot does not match the immutable MediaOps binding"
            )
        if snapshot_hash != str(snapshot.snapshot_hash or "").strip().lower():
            raise ops.OperationsConflictError(
                "capability_snapshot_hash does not match the immutable snapshot"
            )
        if adapter_key_value != str(snapshot.adapter_key or ""):
            raise ops.OperationsConflictError("adapter_key does not match capability snapshot")
        if adapter_version_value != str(snapshot.adapter_version or ""):
            raise ops.OperationsConflictError("adapter_version does not match capability snapshot")

        current_credential_hash = str(binding.get("credential_state_hash") or "").lower()
        if not current_credential_hash or not hmac.compare_digest(
            credential_hash,
            current_credential_hash,
        ):
            raise ops.OperationsConflictError(
                "credential state changed since the capability snapshot was observed"
            )
        if not hmac.compare_digest(
            str(snapshot.credential_state_hash or "").lower(),
            current_credential_hash,
        ):
            raise ops.OperationsConflictError(
                "capability snapshot credential state is stale"
            )
        if int(snapshot.credential_revision or 0) != int(credential.revision or 0):
            raise ops.OperationsConflictError("credential revision changed since the capability snapshot")
        if int(snapshot.account_revision or 0) != int(account_revision.version or 0):
            raise ops.OperationsConflictError("account revision changed since the capability snapshot")
        current_account_revision_hash = self._media_account_revision_content_hash(account_revision)
        if str(account_revision.content_hash or "").lower() != current_account_revision_hash:
            raise ops.OperationsConflictError("PlatformAccountRevision hash is invalid")
        # ContentVariantRevision pins the account-revision digest as part of
        # its immutable publication binding.  Verify that relationship again
        # at the provider boundary; an attacker must not be able to keep the
        # same revision id/version while swapping the account capability row.
        revision_account_hash = getattr(
            binding.get("revision"),
            "platform_account_revision_hash",
            None,
        )
        if revision_account_hash is None or not hmac.compare_digest(
            str(revision_account_hash).lower(),
            current_account_revision_hash,
        ):
            raise ops.OperationsConflictError(
                "ContentVariantRevision account binding hash is stale"
            )

        policy = get_provider_capability(expected_platform) if callable(get_provider_capability) else None
        if policy is None or not callable(effective_operation_status):
            raise ops.OperationsInvalidTransitionError(
                "provider capability registry is unavailable"
            )
        effective = effective_operation_status(
            expected_platform,
            operation,
            observation=self._provider_observation(binding),
        )
        effective_value = getattr(effective, "value", str(effective)).strip().lower()
        if effective_value != "automatable":
            raise ops.OperationsInvalidTransitionError(
                f"provider operation is not automatable ({effective_value})"
            )
        if str(snapshot.status or "").strip().lower() != "automatable":
            raise ops.OperationsInvalidTransitionError(
                "capability snapshot is not automatable"
            )
        if str(snapshot.account_eligibility or "").strip().lower() != "eligible":
            raise ops.OperationsInvalidTransitionError(
                "provider account eligibility is not verified"
            )
        if str(snapshot.registry_version or "") != str(getattr(policy, "registry_version", "")):
            raise ops.OperationsConflictError("provider capability registry version changed")
        current_adapter_key = getattr(policy, "adapter_key", None) or getattr(
            policy,
            "adapter_ref",
            None,
        )
        if str(current_adapter_key or "") != adapter_key_value:
            raise ops.OperationsConflictError("provider adapter key is not current")
        # The registry release and adapter implementation are separate pins.
        # A policy may omit an implementation version while no adapter is
        # verified; when present, the implementation pin is exact and is
        # never conflated with ``registry_version``.
        current_adapter_version = getattr(policy, "adapter_version", None)
        if current_adapter_version is not None and str(current_adapter_version) != adapter_version_value:
            raise ops.OperationsConflictError("provider adapter version is not current")

        return {
            "snapshot": snapshot,
            "operation": operation,
            "capability_snapshot_id": snapshot_uuid,
            "capability_snapshot_hash": snapshot_hash,
            "adapter_key": adapter_key_value,
            "adapter_version": adapter_version_value,
            "credential_state_hash": credential_hash,
            "execution_key": execution_key_value,
        }

    async def _load_media_binding(
        self,
        session: Any,
        actor: Any,
        *,
        content_item_id: UUID | str,
        content_variant_id: UUID | str,
        content_variant_revision_id: UUID | str,
        platform: Any,
        persona_revision_id: UUID | str,
        platform_account_id: UUID | str | None,
        platform_account_revision_id: UUID | str | None,
        connection_id: UUID | str,
        project_id: UUID | str | None = None,
        content_item_hash: str | None = None,
        content_variant_hash: str | None = None,
        content_variant_revision_hash: str | None = None,
        persona_revision_hash: str | None = None,
        platform_account_revision_hash: str | None = None,
        content_variant_revision_version: int | None = None,
    ) -> dict[str, Any]:
        """Load and cross-check every immutable MediaOps proposal binding."""

        self._require_media_models()
        platform_value = _normalize_media_platform(platform)
        item = await self._get_or_404(session, ContentItem, content_item_id, "content_item_id")
        variant = await self._get_or_404(session, ContentVariant, content_variant_id, "content_variant_id")
        revision = await self._get_or_404(
            session,
            ContentVariantRevision,
            content_variant_revision_id,
            "content_variant_revision_id",
        )
        persona_revision = await self._get_or_404(
            session,
            PersonaRevision,
            persona_revision_id,
            "persona_revision_id",
        )
        connection = await self._get_or_404(session, ExternalConnection, connection_id, "connection_id")

        for row, label, permission in (
            (item, "content item", "write"),
            (variant, "content variant", "write"),
            (revision, "content variant revision", "read"),
            (persona_revision, "persona revision", "read"),
            (connection, "connection", "write"),
        ):
            try:
                await self._assert_entity_access(session, actor, row, permission=permission)
            except ops.OperationsAuthorizationError:
                raise
            except Exception as exc:
                raise ops.OperationsAuthorizationError(f"{label} access denied") from exc

        project_uuid = ops._as_uuid(project_id, "project_id", required=False)
        if project_uuid is not None and project_uuid != getattr(item, "project_id", None):
            raise ops.OperationsValidationError("project_id does not match ContentItem")
        project_uuid = getattr(item, "project_id", None)
        owner_id = getattr(item, "owner_user_id", None)

        def _same_scope(row: Any, label: str) -> None:
            if getattr(row, "owner_user_id", None) != owner_id or getattr(row, "project_id", None) != project_uuid:
                raise ops.OperationsValidationError(f"{label} owner/project scope does not match ContentItem")

        _same_scope(variant, "ContentVariant")
        _same_scope(revision, "ContentVariantRevision")
        _same_scope(persona_revision, "PersonaRevision")
        if getattr(connection, "project_id", None) != project_uuid:
            raise ops.OperationsValidationError("connection and ContentItem project_id must match")
        if project_uuid is None and getattr(connection, "owner_user_id", None) != owner_id:
            raise ops.OperationsAuthorizationError("connection owner mismatch")
        if str(getattr(connection, "provider_key", "") or "").strip().lower() != platform_value:
            raise ops.OperationsValidationError("connection provider does not match proposal platform")

        if getattr(variant, "content_item_id", None) != getattr(item, "id", None):
            raise ops.OperationsValidationError("ContentVariant does not belong to ContentItem")
        if getattr(variant, "platform", None) != platform_value:
            raise ops.OperationsValidationError("ContentVariant platform does not match proposal")
        if getattr(revision, "content_variant_id", None) != getattr(variant, "id", None):
            raise ops.OperationsValidationError("ContentVariantRevision does not belong to ContentVariant")
        if getattr(revision, "content_item_id", None) != getattr(item, "id", None):
            raise ops.OperationsValidationError("ContentVariantRevision content item does not match proposal")
        if getattr(revision, "platform", None) != platform_value:
            raise ops.OperationsValidationError("ContentVariantRevision platform does not match proposal")
        if content_variant_revision_version is not None:
            try:
                expected_revision_version = int(content_variant_revision_version)
            except (TypeError, ValueError) as exc:
                raise ops.OperationsValidationError(
                    "content_variant_revision_version must be an integer"
                ) from exc
            if expected_revision_version != int(getattr(revision, "version", 0) or 0):
                raise ops.OperationsConflictError(
                    "content_variant_revision_version does not match immutable revision"
                )
        if getattr(revision, "persona_revision_id", None) != getattr(persona_revision, "id", None):
            raise ops.OperationsValidationError("PersonaRevision does not match ContentVariantRevision")

        account = None
        account_revision = None
        credential = None
        credential_state_hash = None
        if platform_account_id is not None:
            account = await self._get_or_404(session, PlatformAccount, platform_account_id, "platform_account_id")
            await self._assert_entity_access(session, actor, account, permission="read")
            _same_scope(account, "PlatformAccount")
            if getattr(account, "platform", None) != platform_value:
                raise ops.OperationsValidationError("PlatformAccount platform does not match proposal")
            # A publication target must use the exact connection bound to the
            # stable PlatformAccount.  Accepting any same-project connection
            # would let a proposal silently cross-post to another account.
            if getattr(account, "connection_id", None) is None:
                raise ops.OperationsValidationError(
                    "PlatformAccount connection binding is required for publication"
                )
            if getattr(account, "connection_id", None) != getattr(connection, "id", None):
                raise ops.OperationsValidationError(
                    "PlatformAccount connection binding does not match proposal"
                )
            if str(getattr(account, "status", "active") or "").strip().lower() != "active":
                raise ops.OperationsInvalidTransitionError(
                    "paused PlatformAccount cannot be published"
                )
            # The remote provider identity is execution authority even for a
            # legacy opaque/non-vault connection.  Do not let publication
            # silently target a different account than the stable identity.
            if getattr(connection, "remote_account_ref", None) != getattr(account, "account_ref", None):
                raise ops.OperationsInvalidTransitionError(
                    "PlatformAccount connection remote account does not match"
                )
            if getattr(revision, "platform_account_id", None) != getattr(account, "id", None):
                raise ops.OperationsValidationError("PlatformAccount does not match ContentVariantRevision")
            if ops._is_media_vault_reference(getattr(connection, "credential_ref", None)):
                credential = await self._scalar(
                    session,
                    select(MediaPlatformCredential)
                    .where(MediaPlatformCredential.platform_account_id == account.id)
                    .limit(1),
                )
                expected_state_hash = media_credential_state_hash(
                    revision=int(getattr(credential, "revision", 0) or 0),
                    status=getattr(credential, "status", None),
                    connection_type=getattr(credential, "connection_type", None),
                    payload_digest=getattr(credential, "payload_digest", None),
                    capabilities=(
                        getattr(credential, "capabilities", {})
                        if isinstance(getattr(credential, "capabilities", {}), dict)
                        else {}
                    ),
                    verification_code=getattr(credential, "verification_code", None),
                    encryption_key_id=getattr(credential, "encryption_key_id", None),
                ) if credential is not None else None
                try:
                    embedded_key_id = media_credential_ciphertext_key_id(
                        getattr(credential, "encrypted_payload", None)
                    ) if credential is not None else None
                except MediaCredentialCryptoError:
                    embedded_key_id = None
                payload_integrity_ok = False
                if credential is not None:
                    try:
                        payload = decrypt_media_credential(
                            credential.encrypted_payload,
                            credential_id=credential.id,
                            platform_account_id=account.id,
                        )
                        if isinstance(payload, dict):
                            payload_digest = hashlib.sha256(canonical_payload(payload)).hexdigest()
                            payload_integrity_ok = hmac.compare_digest(
                                payload_digest,
                                str(getattr(credential, "payload_digest", "") or ""),
                            )
                    except MediaCredentialCryptoError:
                        payload_integrity_ok = False
                credential_state_hash = expected_state_hash
                if (
                    credential is None
                    or credential.connection_id != connection.id
                    or credential.owner_user_id != account.owner_user_id
                    or credential.project_id != account.project_id
                    or connection.owner_user_id != account.owner_user_id
                    or connection.project_id != account.project_id
                    or str(connection.provider_key or "").strip().lower() != platform_value
                    or str(connection.remote_account_ref or "") != str(account.account_ref or "")
                    or connection.credential_ref != f"credential://media-platform/{credential.id}"
                    or not credential.state_hash
                    or not hmac.compare_digest(str(credential.state_hash), str(expected_state_hash or ""))
                    or embedded_key_id is None
                    or not hmac.compare_digest(
                        str(embedded_key_id),
                        str(getattr(credential, "encryption_key_id", None) or ""),
                    )
                    or not payload_integrity_ok
                    or str(credential.status).strip().lower() != "verified"
                    or not isinstance(getattr(credential, "capabilities", None), dict)
                    or str(credential.capabilities.get("identity", "unknown")).strip().lower() != "available"
                    or str(getattr(credential, "verification_code", "") or "").strip().lower() != "identity_match"
                ):
                    raise ops.OperationsInvalidTransitionError(
                        "Media credential must be provider-verified before publication"
                    )
        elif getattr(revision, "platform_account_id", None) is not None:
            raise ops.OperationsValidationError("platform_account_id is required by ContentVariantRevision")

        if platform_account_revision_id is not None:
            if account is None:
                raise ops.OperationsValidationError("platform_account_id is required with platform_account_revision_id")
            account_revision = await self._get_or_404(
                session,
                PlatformAccountRevision,
                platform_account_revision_id,
                "platform_account_revision_id",
            )
            await self._assert_entity_access(session, actor, account_revision, permission="read")
            _same_scope(account_revision, "PlatformAccountRevision")
            if getattr(account_revision, "platform_account_id", None) != getattr(account, "id", None):
                raise ops.OperationsValidationError("PlatformAccountRevision does not belong to PlatformAccount")
            if getattr(revision, "platform_account_revision_id", None) != getattr(account_revision, "id", None):
                raise ops.OperationsValidationError("PlatformAccountRevision does not match ContentVariantRevision")
            from ...services.media_bridge_connection import manual_bridge
            if manual_bridge(connection):
                latest_id = await session.scalar(select(PlatformAccountRevision.id).where(PlatformAccountRevision.platform_account_id == account.id)
                    .order_by(PlatformAccountRevision.version.desc()).limit(1))
                if (connection.credential_ref is not None or connection.auth_status != "unknown"
                        or connection.metadata_json.get("persona_id") != str(account.persona_id)
                        or connection.metadata_json.get("platform_account_id") != str(account.id)
                        or connection.metadata_json.get("binding_revision_id") != str(account_revision.id)
                        or latest_id != account_revision.id):
                    raise ops.OperationsConflictError("Bridge manual binding revision changed")
        elif getattr(revision, "platform_account_revision_id", None) is not None:
            raise ops.OperationsValidationError("platform_account_revision_id is required by ContentVariantRevision")

        expected_hashes = {
            "content_item_hash": (content_item_hash, getattr(item, "content_hash", None)),
            "content_variant_hash": (content_variant_hash, getattr(variant, "create_hash", None)),
            "content_variant_revision_hash": (
                content_variant_revision_hash,
                getattr(revision, "content_hash", None),
            ),
            "persona_revision_hash": (
                persona_revision_hash,
                getattr(revision, "persona_revision_hash", None) or getattr(persona_revision, "content_hash", None),
            ),
            "platform_account_revision_hash": (
                platform_account_revision_hash,
                getattr(revision, "platform_account_revision_hash", None)
                or (getattr(account_revision, "content_hash", None) if account_revision is not None else None),
            ),
        }
        for label, (supplied, actual) in expected_hashes.items():
            if supplied is None:
                continue
            supplied_value = _normalize_media_hash(supplied, label, required=True)
            actual_value = _normalize_media_hash(actual, label, required=True)
            if supplied_value != actual_value:
                raise ops.OperationsConflictError(f"{label} does not match immutable MediaOps row")

        return {
            "item": item,
            "variant": variant,
            "revision": revision,
            "persona_revision": persona_revision,
            "account": account,
            "account_revision": account_revision,
            "credential": credential,
            "credential_state_hash": credential_state_hash,
            "connection": connection,
            "platform": platform_value,
            "project_id": project_uuid,
            "owner_user_id": owner_id,
        }

    async def _assert_media_publication_readiness(
        self,
        session: Any,
        actor: Any,
        binding: Mapping[str, Any],
    ) -> None:
        """Require the exact current revision to have human QA/Rights clearance.

        Media publication proposals are still proposal-only, but they must not
        be created from an old or unreviewed revision.  Readiness is evaluated
        from the append-only assessment ledgers rather than trusting caller
        supplied ``qa``/``rights`` metadata.  A changed/tampered revision or
        stale assessment therefore fails closed before an ExternalAction row
        is written.
        """

        revision = binding["revision"]
        variant = binding["variant"]
        if binding.get("account") is None or binding.get("account_revision") is None:
            raise ops.OperationsInvalidTransitionError(
                "MediaOps publication requires a pinned PlatformAccountRevision"
            )
        persona_revision = binding.get("persona_revision")
        if persona_revision is None:
            persona_revision = await self._get_or_404(session, PersonaRevision, revision.persona_revision_id, "persona_revision_id")
        if (binding["account"].persona_id is None
                or binding["account"].persona_id != persona_revision.persona_id):
            raise ops.OperationsInvalidTransitionError("persona_account_binding_missing_or_mismatch")
        # A proposal must target the variant's current (highest) immutable
        # revision.  Revisions are append-only and assessments never transfer.
        latest_version = await self._scalar(
            session,
            select(func.max(ContentVariantRevision.version)).where(
                ContentVariantRevision.content_variant_id == variant.id
            ),
        )
        if latest_version is None or int(revision.version or 0) != int(latest_version):
            raise ops.OperationsInvalidTransitionError(
                "MediaOps publication requires the current ContentVariantRevision"
            )
        if getattr(revision, "content_hash", None) is None:
            raise ops.OperationsConflictError("MediaOps revision hash is missing")
        if _media_revision_content_hash(revision) != str(revision.content_hash).lower():
            raise ops.OperationsConflictError("MediaOps revision hash is invalid")

        async def latest(model: Any) -> Any | None:
            return await self._scalar(
                session,
                select(model)
                .where(model.content_variant_revision_id == revision.id)
                .order_by(model.created_at.desc(), model.id.desc())
                .limit(1),
            )

        qa = await latest(QAAssessment)
        rights = await latest(RightsAssessment)
        from ...services.media_platform_readiness import platform_payload_blockers
        from ...services.media_output_integrity import generation_output_blockers

        blockers: list[str] = platform_payload_blockers(revision.payload_json)
        blockers.extend(await generation_output_blockers(session, revision))
        if qa is None:
            blockers.append("qa_missing")
        elif getattr(qa, "content_variant_id", None) != getattr(variant, "id", None):
            blockers.append("qa_variant_mismatch")
        elif qa.revision_hash != revision.content_hash:
            blockers.append("qa_revision_mismatch")
        elif getattr(qa, "assessment_hash", None) != _media_assessment_hash(qa, revision):
            blockers.append("qa_hash_invalid")
        elif str(qa.result).strip().lower() != "passed":
            blockers.append(f"qa_{qa.result}")
        if rights is None:
            blockers.append("rights_missing")
        elif getattr(rights, "content_variant_id", None) != getattr(variant, "id", None):
            blockers.append("rights_variant_mismatch")
        elif rights.revision_hash != revision.content_hash:
            blockers.append("rights_revision_mismatch")
        elif getattr(rights, "assessment_hash", None) != _media_assessment_hash(rights, revision):
            blockers.append("rights_hash_invalid")
        elif str(rights.result).strip().lower() != "cleared":
            blockers.append(f"rights_{rights.result}")
        if blockers:
            raise ops.OperationsInvalidTransitionError(
                "MediaOps publication readiness is blocked: " + ", ".join(blockers)
            )

    async def _normalize_media_typed_payload(
        self,
        payload: Any,
        platform: str,
    ) -> dict[str, Any]:
        """Use the WS5 closed typed payload normalizer when available."""

        if not isinstance(payload, Mapping):
            raise ops.OperationsValidationError("payload must be a typed object")
        try:
            from ...services.media_operations_content_service import _normalize_payload

            normalized, _refs = _normalize_payload(payload, platform)
            return normalized
        except ImportError:  # pragma: no cover - optional legacy installation
            data = {str(key): value for key, value in payload.items()}
            ops._reject_protected_input_keys(data, field="payload")
            if str(data.get("platform") or platform).strip().lower() != platform:
                raise ops.OperationsValidationError("payload platform does not match proposal")
            if not data.get("type"):
                raise ops.OperationsValidationError("payload.type is required")
            return ops._json_safe(data)

    async def _assert_reviewed_media_payload(
        self, binding: Mapping[str, Any], payload: Mapping[str, Any]
    ) -> None:
        """The write body must be the exact revision covered by QA/Rights.

        Recomputing an action hash only proves internal consistency; it does
        not authorize a different caption, visibility, thumbnail or asset.
        Every proposal/revision and approval/attempt uses this same boundary.
        """
        reviewed = getattr(binding["revision"], "payload_json", None)
        from ...services.media_operations_content_service import canonical_publication_payload
        if (not isinstance(reviewed, Mapping)
                or ops.canonical_json(canonical_publication_payload(payload, binding["platform"]))
                != ops.canonical_json(canonical_publication_payload(reviewed, binding["platform"]))):
            raise ops.OperationsConflictError(
                "MediaOps publication payload differs from the reviewed ContentVariantRevision; "
                "create a new content revision and obtain fresh QA/Rights clearance"
            )

    def _media_action_payload(
        self,
        binding: Mapping[str, Any],
        *,
        action_type: str,
        payload: Mapping[str, Any],
        artifact_hashes: Sequence[str],
        qa: Mapping[str, Any],
        rights: Mapping[str, Any],
        schedule: Mapping[str, Any],
        adapter_target: Mapping[str, Any],
        execution_mode: str = "manual",
        capability_snapshot_id: UUID | str | None = None,
        capability_snapshot_hash: str | None = None,
        adapter_key: str | None = None,
        adapter_version: str | None = None,
        credential_state_hash: str | None = None,
        execution_key: str | None = None,
    ) -> dict[str, Any]:
        if execution_mode == "provider" and schedule:
            raise ops.OperationsValidationError(
                "provider schedule metadata must be empty; use the reviewed payload.scheduled_at"
            )
        item = binding["item"]
        variant = binding["variant"]
        revision = binding["revision"]
        persona_revision = binding["persona_revision"]
        account = binding.get("account")
        account_revision = binding.get("account_revision")
        connection = binding["connection"]
        return {
            "operation_key": action_type,
            "action_type": action_type,
            "platform": binding["platform"],
            "connection_id": str(connection.id),
            "connection": ops._connection_snapshot(connection),
            "content_item_id": str(item.id),
            "content_item_hash": str(item.content_hash).lower(),
            "content_variant_id": str(variant.id),
            "content_variant_hash": str(variant.create_hash).lower(),
            "content_variant_revision_id": str(revision.id),
            "content_variant_revision_version": int(revision.version),
            "content_variant_revision_hash": str(revision.content_hash).lower(),
            "persona_revision_id": str(persona_revision.id),
            "persona_revision_hash": str(
                getattr(revision, "persona_revision_hash", None)
                or getattr(persona_revision, "content_hash", None)
            ).lower(),
            "platform_account_id": str(account.id) if account is not None else None,
            "platform_account_revision_id": str(account_revision.id) if account_revision is not None else None,
            "platform_account_revision_hash": (
                str(getattr(revision, "platform_account_revision_hash", None) or account_revision.content_hash).lower()
                if account_revision is not None
                else None
            ),
            "payload": dict(payload),
            "artifact_hashes": list(artifact_hashes),
            "qa": dict(qa),
            "rights": dict(rights),
            "schedule": dict(schedule),
            "adapter_target": dict(adapter_target),
            "execution_mode": execution_mode,
            "capability_snapshot_id": (
                str(capability_snapshot_id)
                if capability_snapshot_id is not None
                else None
            ),
            "capability_snapshot_hash": capability_snapshot_hash,
            "adapter_key": adapter_key,
            "adapter_version": adapter_version,
            "credential_state_hash": credential_state_hash,
            "execution_key": execution_key,
        }

    async def create_media_action(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        action_type: str | None = None,
        operation_key: str | None = None,
        content_item_id: UUID | str,
        content_variant_id: UUID | str,
        content_variant_revision_id: UUID | str,
        persona_revision_id: UUID | str,
        connection_id: UUID | str,
        idempotency_key: str,
        platform: Any,
        payload: Mapping[str, Any],
        artifact_hashes: Sequence[Any] | None = None,
        platform_account_id: UUID | str | None = None,
        platform_account_revision_id: UUID | str | None = None,
        project_id: UUID | str | None = None,
        content_item_hash: str | None = None,
        content_variant_hash: str | None = None,
        content_variant_revision_hash: str | None = None,
        variant_revision_hash: str | None = None,
        persona_revision_hash: str | None = None,
        platform_account_revision_hash: str | None = None,
        content_variant_revision_version: int | None = None,
        variant_revision_version: int | None = None,
        payload_hash: str | None = None,
        qa: Mapping[str, Any] | None = None,
        rights: Mapping[str, Any] | None = None,
        schedule: Mapping[str, Any] | None = None,
        adapter_target: Mapping[str, Any] | None = None,
        execution_mode: str = "manual",
        capability_snapshot_id: UUID | str | None = None,
        capability_snapshot_hash: str | None = None,
        adapter_key: str | None = None,
        adapter_version: str | None = None,
        credential_state_hash: str | None = None,
        execution_key: str | None = None,
        origin_agent_id: UUID | str | None = None,
        origin_agent_run_id: UUID | str | None = None,
        origin_work_item_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        """Create an idempotent, typed MediaOps action proposal.

        This method records intent only.  It never invokes a provider; the
        existing human approval/attempt/reconcile methods own later authority.
        """

        session = self._resolve_session(session)
        if actor is None:
            raise ops.OperationsValidationError("actor is required")
        origin_agent_uuid, origin_run_uuid, origin_work_item_uuid = await ops._validate_typed_origin(
            session,
            origin_agent_id=origin_agent_id,
            origin_agent_run_id=origin_agent_run_id,
            origin_work_item_id=origin_work_item_id,
        )
        normalized_action_type = _normalize_media_action_type(action_type or operation_key)
        key = ops._text(idempotency_key, "idempotency_key", required=True, max_bytes=255)
        platform_value = _normalize_media_platform(platform)
        artifact_values = ops._hash_list(artifact_hashes)
        execution_mode_value = ops._normalize_media_execution_mode(execution_mode)
        if execution_mode_value == "manual" and platform_account_id is not None:
            from ...services.media_bridge_connection import manual_bridge
            candidate = await self._get_or_404(session, PlatformAccount, platform_account_id, "platform_account_id")
            await self._assert_entity_access(session, actor, candidate, permission="write")
            current_connection = await session.get(ExternalConnection, candidate.connection_id) if candidate.connection_id else None
            if manual_bridge(current_connection):
                # A new Action has no Action row yet. Fence its INSERT with the
                # Account lock so binding invalidation cannot miss a phantom
                # proposal using the previous revision. Existing Action writes
                # continue to lock Action first, then Account.
                await session.refresh(candidate, with_for_update=True)
                await session.refresh(current_connection)
        binding = await self._load_media_binding(
            session,
            actor,
            content_item_id=content_item_id,
            content_variant_id=content_variant_id,
            content_variant_revision_id=content_variant_revision_id,
            platform=platform_value,
            persona_revision_id=persona_revision_id,
            platform_account_id=platform_account_id,
            platform_account_revision_id=platform_account_revision_id,
            connection_id=connection_id,
            project_id=project_id,
            content_item_hash=content_item_hash,
            content_variant_hash=content_variant_hash,
            content_variant_revision_hash=content_variant_revision_hash or variant_revision_hash,
            persona_revision_hash=persona_revision_hash,
            platform_account_revision_hash=platform_account_revision_hash,
            content_variant_revision_version=(
                content_variant_revision_version or variant_revision_version
            ),
        )
        await self._assert_media_publication_readiness(session, actor, binding)
        normalized_payload = await self._normalize_media_typed_payload(payload, platform_value)
        await self._assert_reviewed_media_payload(binding, normalized_payload)
        if execution_mode_value == "provider":
            provider_authority = await self._assert_media_provider_readiness(
                session,
                actor,
                binding,
                action_type=normalized_action_type,
                payload=normalized_payload,
                capability_snapshot_id=capability_snapshot_id,
                capability_snapshot_hash=capability_snapshot_hash,
                adapter_key=adapter_key,
                adapter_version=adapter_version,
                credential_state_hash=credential_state_hash,
                execution_key=execution_key or key,
            )
            capability_snapshot_id = provider_authority["capability_snapshot_id"]
            capability_snapshot_hash = provider_authority["capability_snapshot_hash"]
            adapter_key = provider_authority["adapter_key"]
            adapter_version = provider_authority["adapter_version"]
            credential_state_hash = provider_authority["credential_state_hash"]
            execution_key = provider_authority["execution_key"]
        else:
            # Provider-only evidence must never be accepted on a manual action
            # and later activated by mutating one JSON field after approval.
            if any(
                value is not None
                for value in (
                    capability_snapshot_id,
                    capability_snapshot_hash,
                    adapter_key,
                    adapter_version,
                    credential_state_hash,
                )
            ):
                raise ops.OperationsValidationError(
                    "provider capability evidence is only valid for provider execution"
                )
            execution_key = ops._text(execution_key, "execution_key", max_bytes=255)
        qa_value = _normalized_media_mapping(qa, "qa", default={"status": "unknown"})
        rights_value = _normalized_media_mapping(rights, "rights", default={"status": "unknown"})
        schedule_value = _normalized_media_mapping(schedule, "schedule")
        adapter_value = _normalized_media_mapping(
            adapter_target if adapter_target else None,
            "adapter_target",
            default=(
                {
                    "platform": platform_value,
                    "status": "provider",
                    "mode": "provider",
                    "provider_calls": True,
                }
                if execution_mode_value == "provider"
                else MEDIA_ADAPTER_STATUS[platform_value]
            ),
        )
        adapter_platform = _normalize_media_platform(adapter_value.get("platform", platform_value))
        if adapter_platform != platform_value:
            raise ops.OperationsValidationError("adapter_target platform does not match proposal")
        adapter_status = str(adapter_value.get("status") or "").strip().lower()
        if execution_mode_value == "manual":
            if adapter_status != "manual":
                raise ops.OperationsValidationError("only the manual MediaOps adapter is available")
            if adapter_value.get("provider_calls", False) is not False:
                raise ops.OperationsValidationError("MediaOps adapter provider calls are disabled")
            adapter_value = {
                **MEDIA_ADAPTER_STATUS[platform_value],
                **adapter_value,
                "platform": platform_value,
                "status": "manual",
                "mode": "manual",
                "provider_calls": False,
            }
        else:
            if adapter_status not in {"provider", "automatable", "verified"}:
                raise ops.OperationsValidationError("provider adapter target is not executable")
            if adapter_value.get("provider_calls", False) is not True:
                raise ops.OperationsValidationError("provider adapter target must explicitly enable provider calls")
            adapter_value = {
                "platform": platform_value,
                "status": "provider",
                "mode": "provider",
                "provider_calls": True,
                **adapter_value,
                "platform": platform_value,
                "status": "provider",
                "mode": "provider",
                "provider_calls": True,
                "adapter_key": adapter_key,
                "adapter_version": adapter_version,
            }
        action_payload = self._media_action_payload(
            binding,
            action_type=normalized_action_type,
            payload=normalized_payload,
            artifact_hashes=artifact_values,
            qa=qa_value,
            rights=rights_value,
            schedule=schedule_value,
            adapter_target=adapter_value,
            execution_mode=execution_mode_value,
            capability_snapshot_id=capability_snapshot_id,
            capability_snapshot_hash=capability_snapshot_hash,
            adapter_key=adapter_key,
            adapter_version=adapter_version,
            credential_state_hash=credential_state_hash,
            execution_key=execution_key or (key if execution_mode_value == "provider" else None),
        )
        computed_hash = ops.sha256_json(action_payload)
        supplied_hash = _normalize_media_hash(payload_hash, "payload_hash")
        if supplied_hash is not None and supplied_hash != computed_hash:
            raise ops.OperationsConflictError("payload_hash does not match canonical MediaOps proposal")

        scope_conditions = [ExternalAction.idempotency_key == key]
        if binding["project_id"] is None:
            scope_conditions.extend(
                [
                    ExternalAction.project_id.is_(None),
                    ExternalAction.owner_user_id == ops._actor_id(actor),
                ]
            )
        else:
            scope_conditions.append(ExternalAction.project_id == binding["project_id"])
        existing = await self._scalar(session, select(ExternalAction).where(*scope_conditions).limit(1))
        if existing is not None:
            if (
                existing.action_type != normalized_action_type
                or existing.payload_hash != computed_hash
                or list(existing.artifact_hashes or []) != artifact_values
                or existing.origin_agent_id != origin_agent_uuid
                or existing.origin_agent_run_id != origin_run_uuid
                or existing.origin_work_item_id != origin_work_item_uuid
            ):
                raise ops.OperationsConflictError("idempotency key is already bound to a different MediaOps proposal")
            return await self.get_action(session, actor, existing.id)

        action = ExternalAction(
            owner_user_id=binding["owner_user_id"],
            project_id=binding["project_id"],
            opportunity_id=None,
            source_url=None,
            source_snapshot_hash=None,
            connection_id=binding["connection"].id,
            application_draft_id=None,
            application_draft_version=1,
            action_type=normalized_action_type,
            idempotency_key=key,
            payload_json=action_payload,
            payload_hash=computed_hash,
            artifact_hashes=artifact_values,
            action_version=1,
            version=1,
            status="proposed",
            created_by=ops._actor_id(actor),
            content_item_id=binding["item"].id,
            content_variant_id=binding["variant"].id,
            content_variant_revision_id=binding["revision"].id,
            persona_revision_id=binding["persona_revision"].id,
            platform_account_id=binding["account"].id if binding["account"] is not None else None,
            platform_account_revision_id=binding["account_revision"].id if binding["account_revision"] is not None else None,
            platform=platform_value,
            execution_mode=execution_mode_value,
            capability_snapshot_id=(
                provider_authority["capability_snapshot_id"]
                if execution_mode_value == "provider"
                else None
            ),
            capability_snapshot_hash=(
                provider_authority["capability_snapshot_hash"]
                if execution_mode_value == "provider"
                else None
            ),
            adapter_key=(provider_authority["adapter_key"] if execution_mode_value == "provider" else None),
            adapter_version=(
                provider_authority["adapter_version"]
                if execution_mode_value == "provider"
                else None
            ),
            credential_state_hash=(
                provider_authority["credential_state_hash"]
                if execution_mode_value == "provider"
                else None
            ),
            execution_key=(
                provider_authority["execution_key"]
                if execution_mode_value == "provider"
                else execution_key
            ),
            origin_agent_id=origin_agent_uuid,
            origin_agent_run_id=origin_run_uuid,
            origin_work_item_id=origin_work_item_uuid,
        )
        session.add(action)
        try:
            await self._flush_only(session)
        except IntegrityError:
            await self._rollback(session)
            existing = await self._scalar(session, select(ExternalAction).where(*scope_conditions).limit(1))
            if existing is None:
                raise
            if (
                existing.action_type != normalized_action_type
                or existing.payload_hash != computed_hash
                or list(existing.artifact_hashes or []) != artifact_values
                or existing.origin_agent_id != origin_agent_uuid
                or existing.origin_agent_run_id != origin_run_uuid
                or existing.origin_work_item_id != origin_work_item_uuid
            ):
                raise ops.OperationsConflictError("idempotency key is already bound to a different MediaOps proposal")
            return await self.get_action(session, actor, existing.id)
        await self._event(
            session,
            actor=actor,
            entity_type="action",
            entity_id=action.id,
            event_type="action.proposed",
            owner_user_id=action.owner_user_id,
            project_id=action.project_id,
            payload={
                "action_type": normalized_action_type,
                "platform": platform_value,
                "action_version": 1,
                "version": 1,
                "payload_hash": computed_hash,
                "artifact_hashes": artifact_values,
            },
        )
        await self._flush_commit(session)
        return await self.get_action(session, actor, action.id)

    propose_media_action = create_media_action
    create_media_proposal = create_media_action
    propose_media_publication = create_media_action
    create_media_publication = create_media_action
    create_media_operation = create_media_action

    async def _assert_media_action_integrity(
        self,
        session: Any,
        actor: Any,
        action: ExternalAction,
        *,
        require_readiness: bool = True,
    ) -> None:
        """Fail closed if an immutable MediaOps binding or payload was changed."""

        if action.action_type not in MEDIA_ACTION_TYPES:
            return
        raw = action.payload_json if isinstance(action.payload_json, Mapping) else {}
        if not raw:
            raise ops.OperationsConflictError("MediaOps action payload is missing")
        binding = await self._load_media_binding(
            session,
            actor,
            content_item_id=action.content_item_id,
            content_variant_id=action.content_variant_id,
            content_variant_revision_id=action.content_variant_revision_id,
            platform=action.platform or raw.get("platform"),
            persona_revision_id=action.persona_revision_id or raw.get("persona_revision_id"),
            platform_account_id=action.platform_account_id or raw.get("platform_account_id"),
            platform_account_revision_id=action.platform_account_revision_id or raw.get("platform_account_revision_id"),
            connection_id=action.connection_id,
            project_id=action.project_id,
            content_item_hash=raw.get("content_item_hash"),
            content_variant_hash=raw.get("content_variant_hash"),
            content_variant_revision_hash=raw.get("content_variant_revision_hash"),
            persona_revision_hash=raw.get("persona_revision_hash"),
            platform_account_revision_hash=raw.get("platform_account_revision_hash"),
            content_variant_revision_version=raw.get("content_variant_revision_version"),
        )
        execution_mode_value = ops._normalize_media_execution_mode(
            getattr(action, "execution_mode", None) or raw.get("execution_mode", "manual")
        )
        capability_snapshot_id_value = (
            getattr(action, "capability_snapshot_id", None)
            or raw.get("capability_snapshot_id")
        )
        capability_snapshot_hash_value = (
            getattr(action, "capability_snapshot_hash", None)
            or raw.get("capability_snapshot_hash")
        )
        adapter_key_value = getattr(action, "adapter_key", None) or raw.get("adapter_key")
        adapter_version_value = (
            getattr(action, "adapter_version", None) or raw.get("adapter_version")
        )
        credential_state_hash_value = (
            getattr(action, "credential_state_hash", None)
            or raw.get("credential_state_hash")
        )
        execution_key_value = getattr(action, "execution_key", None) or raw.get("execution_key")
        # A normal read/approve/attempt path must only operate on a currently
        # publishable revision.  During ``revise_media_action`` the old action
        # intentionally points at the previous revision, so its immutable
        # payload still needs validation but readiness is evaluated against
        # the replacement binding below.
        if require_readiness:
            await self._assert_media_publication_readiness(session, actor, binding)
        artifact_values = ops._hash_list(action.artifact_hashes)
        if artifact_values != list(action.artifact_hashes or []):
            raise ops.OperationsConflictError("MediaOps artifact hashes are invalid")
        normalized_payload = await self._normalize_media_typed_payload(
            raw.get("payload"),
            binding["platform"],
        )
        await self._assert_reviewed_media_payload(binding, normalized_payload)
        qa_value = _normalized_media_mapping(raw.get("qa"), "qa", default={"status": "unknown"})
        rights_value = _normalized_media_mapping(raw.get("rights"), "rights", default={"status": "unknown"})
        schedule_value = _normalized_media_mapping(raw.get("schedule"), "schedule")
        adapter_value = _normalized_media_mapping(
            raw.get("adapter_target"),
            "adapter_target",
            default=(
                {
                    "platform": binding["platform"],
                    "status": "provider",
                    "mode": "provider",
                    "provider_calls": True,
                }
                if execution_mode_value == "provider"
                else MEDIA_ADAPTER_STATUS[binding["platform"]]
            ),
        )
        adapter_status = str(adapter_value.get("status") or "").strip().lower()
        if execution_mode_value == "manual":
            if (
                str(adapter_value.get("platform") or "").strip().lower() != binding["platform"]
                or adapter_status != "manual"
                or adapter_value.get("provider_calls", False) is not False
            ):
                raise ops.OperationsConflictError("MediaOps adapter target is not the manual adapter")
        elif (
            str(adapter_value.get("platform") or "").strip().lower() != binding["platform"]
            or adapter_status not in {"provider", "automatable", "verified"}
            or adapter_value.get("provider_calls", False) is not True
        ):
            raise ops.OperationsConflictError("MediaOps adapter target is not the provider adapter")
        canonical = self._media_action_payload(
            binding,
            action_type=action.action_type,
            payload=normalized_payload,
            artifact_hashes=artifact_values,
            qa=qa_value,
            rights=rights_value,
            schedule=schedule_value,
            adapter_target=(
                {
                    **MEDIA_ADAPTER_STATUS[binding["platform"]],
                    **adapter_value,
                    "platform": binding["platform"],
                    "status": "manual",
                    "mode": "manual",
                    "provider_calls": False,
                }
                if execution_mode_value == "manual"
                else {
                    **adapter_value,
                    "platform": binding["platform"],
                    "status": "provider",
                    "mode": "provider",
                    "provider_calls": True,
                    "adapter_key": adapter_key_value,
                    "adapter_version": adapter_version_value,
                }
            ),
            execution_mode=execution_mode_value,
            capability_snapshot_id=capability_snapshot_id_value,
            capability_snapshot_hash=(
                _normalize_media_hash(capability_snapshot_hash_value, "capability_snapshot_hash")
                if capability_snapshot_hash_value is not None
                else None
            ),
            adapter_key=adapter_key_value,
            adapter_version=adapter_version_value,
            credential_state_hash=(
                _normalize_media_hash(credential_state_hash_value, "credential_state_hash")
                if credential_state_hash_value is not None
                else None
            ),
            execution_key=execution_key_value,
        )
        expected_raw = canonical
        # Rows created before WS05-C do not carry the additive authority keys;
        # preserve their historical payload hash while normalizing the action
        # columns to the manual default.
        if "execution_mode" not in raw:
            for key in (
                "execution_mode",
                "capability_snapshot_id",
                "capability_snapshot_hash",
                "adapter_key",
                "adapter_version",
                "credential_state_hash",
                "execution_key",
            ):
                expected_raw.pop(key, None)
        if raw != expected_raw or action.payload_hash != ops.sha256_json(expected_raw):
            raise ops.OperationsConflictError("MediaOps payload or immutable binding hash changed")
        if execution_mode_value == "provider" and require_readiness:
            await self._assert_media_provider_readiness(
                session,
                actor,
                binding,
                action_type=action.action_type,
                payload=normalized_payload,
                capability_snapshot_id=capability_snapshot_id_value,
                capability_snapshot_hash=capability_snapshot_hash_value,
                adapter_key=adapter_key_value,
                adapter_version=adapter_version_value,
                credential_state_hash=credential_state_hash_value,
                execution_key=execution_key_value,
            )

    async def revise_media_action(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        action_id: UUID | str | None = None,
        *,
        expected_version: int,
        content_variant_revision_id: UUID | str,
        payload: Mapping[str, Any],
        artifact_hashes: Sequence[Any] | None = None,
        persona_revision_id: UUID | str | None = None,
        platform_account_revision_id: UUID | str | None = None,
        content_item_hash: str | None = None,
        content_variant_hash: str | None = None,
        content_variant_revision_hash: str | None = None,
        variant_revision_hash: str | None = None,
        persona_revision_hash: str | None = None,
        platform_account_revision_hash: str | None = None,
        content_variant_revision_version: int | None = None,
        variant_revision_version: int | None = None,
        payload_hash: str | None = None,
        qa: Mapping[str, Any] | None = None,
        rights: Mapping[str, Any] | None = None,
        schedule: Mapping[str, Any] | None = None,
        adapter_target: Mapping[str, Any] | None = None,
        execution_mode: str | None = None,
        capability_snapshot_id: UUID | str | None = None,
        capability_snapshot_hash: str | None = None,
        adapter_key: str | None = None,
        adapter_version: str | None = None,
        credential_state_hash: str | None = None,
        execution_key: str | None = None,
    ) -> dict[str, Any]:
        """Append a new exact MediaOps revision and invalidate prior approval."""

        session = self._resolve_session(session)
        if actor is None or action_id is None:
            raise ops.OperationsValidationError("actor and action_id are required")
        action = await self._get_or_404(session, ExternalAction, action_id, "action_id", for_update=True)
        if action.action_type not in MEDIA_ACTION_TYPES:
            raise ops.OperationsValidationError("action is not a MediaOps action")
        await self._assert_entity_access(session, actor, action, permission="write")
        await self._check_expected_version(action, expected_version)
        await self._assert_media_action_integrity(
            session,
            actor,
            action,
            require_readiness=False,
        )
        raw = action.payload_json if isinstance(action.payload_json, Mapping) else {}
        prior_execution_mode = ops._normalize_media_execution_mode(
            getattr(action, "execution_mode", None) or raw.get("execution_mode", "manual")
        )
        if execution_mode is not None and ops._normalize_media_execution_mode(execution_mode) != prior_execution_mode:
            raise ops.OperationsConflictError("execution_mode cannot change across an action revision")
        if prior_execution_mode == "provider":
            capability_snapshot_id = capability_snapshot_id or getattr(action, "capability_snapshot_id", None) or raw.get("capability_snapshot_id")
            capability_snapshot_hash = capability_snapshot_hash or getattr(action, "capability_snapshot_hash", None) or raw.get("capability_snapshot_hash")
            adapter_key = adapter_key or getattr(action, "adapter_key", None) or raw.get("adapter_key")
            adapter_version = adapter_version or getattr(action, "adapter_version", None) or raw.get("adapter_version")
            credential_state_hash = credential_state_hash or getattr(action, "credential_state_hash", None) or raw.get("credential_state_hash")
            execution_key = execution_key or getattr(action, "execution_key", None) or raw.get("execution_key")
        elif any(value is not None for value in (capability_snapshot_id, capability_snapshot_hash, adapter_key, adapter_version, credential_state_hash)):
            raise ops.OperationsValidationError("provider capability evidence is only valid for provider execution")
        binding = await self._load_media_binding(
            session,
            actor,
            content_item_id=action.content_item_id,
            content_variant_id=action.content_variant_id,
            content_variant_revision_id=content_variant_revision_id,
            platform=action.platform or raw.get("platform"),
            persona_revision_id=persona_revision_id or action.persona_revision_id or raw.get("persona_revision_id"),
            platform_account_id=action.platform_account_id or raw.get("platform_account_id"),
            platform_account_revision_id=platform_account_revision_id or action.platform_account_revision_id or raw.get("platform_account_revision_id"),
            connection_id=action.connection_id,
            project_id=action.project_id,
            content_item_hash=content_item_hash or raw.get("content_item_hash"),
            content_variant_hash=content_variant_hash or raw.get("content_variant_hash"),
            content_variant_revision_hash=content_variant_revision_hash or variant_revision_hash,
            persona_revision_hash=persona_revision_hash,
            platform_account_revision_hash=platform_account_revision_hash,
            content_variant_revision_version=(
                content_variant_revision_version or variant_revision_version
            ),
        )
        await self._assert_media_publication_readiness(session, actor, binding)
        artifact_values = ops._hash_list(artifact_hashes if artifact_hashes is not None else action.artifact_hashes)
        normalized_payload = await self._normalize_media_typed_payload(payload, binding["platform"])
        await self._assert_reviewed_media_payload(binding, normalized_payload)
        provider_authority = None
        if prior_execution_mode == "provider":
            provider_authority = await self._assert_media_provider_readiness(
                session,
                actor,
                binding,
                action_type=action.action_type,
                payload=normalized_payload,
                capability_snapshot_id=capability_snapshot_id,
                capability_snapshot_hash=capability_snapshot_hash,
                adapter_key=adapter_key,
                adapter_version=adapter_version,
                credential_state_hash=credential_state_hash,
                execution_key=execution_key,
            )
        qa_value = _normalized_media_mapping(qa if qa is not None else raw.get("qa"), "qa", default={"status": "unknown"})
        rights_value = _normalized_media_mapping(rights if rights is not None else raw.get("rights"), "rights", default={"status": "unknown"})
        schedule_value = _normalized_media_mapping(schedule if schedule is not None else raw.get("schedule"), "schedule")
        adapter_input = adapter_target if adapter_target else raw.get("adapter_target")
        adapter_value = _normalized_media_mapping(
            adapter_input if adapter_input else None,
            "adapter_target",
            default=(
                {
                    "platform": binding["platform"],
                    "status": "provider",
                    "mode": "provider",
                    "provider_calls": True,
                }
                if prior_execution_mode == "provider"
                else MEDIA_ADAPTER_STATUS[binding["platform"]]
            ),
        )
        adapter_status = str(adapter_value.get("status") or "").strip().lower()
        if prior_execution_mode == "manual":
            if adapter_status != "manual" or adapter_value.get("provider_calls", False) is not False:
                raise ops.OperationsValidationError("only the manual MediaOps adapter is available")
            adapter_value = {
                **MEDIA_ADAPTER_STATUS[binding["platform"]],
                **adapter_value,
                "platform": binding["platform"],
                "status": "manual",
                "mode": "manual",
                "provider_calls": False,
            }
        else:
            if adapter_status not in {"provider", "automatable", "verified"} or adapter_value.get("provider_calls", False) is not True:
                raise ops.OperationsValidationError("provider adapter target is not executable")
            adapter_value = {
                **adapter_value,
                "platform": binding["platform"],
                "status": "provider",
                "mode": "provider",
                "provider_calls": True,
                "adapter_key": adapter_key,
                "adapter_version": adapter_version,
            }
        action_payload = self._media_action_payload(
            binding,
            action_type=action.action_type,
            payload=normalized_payload,
            artifact_hashes=artifact_values,
            qa=qa_value,
            rights=rights_value,
            schedule=schedule_value,
            adapter_target=adapter_value,
            execution_mode=prior_execution_mode,
            capability_snapshot_id=(
                provider_authority["capability_snapshot_id"]
                if provider_authority is not None
                else None
            ),
            capability_snapshot_hash=(
                provider_authority["capability_snapshot_hash"]
                if provider_authority is not None
                else None
            ),
            adapter_key=(provider_authority["adapter_key"] if provider_authority is not None else None),
            adapter_version=(
                provider_authority["adapter_version"]
                if provider_authority is not None
                else None
            ),
            credential_state_hash=(
                provider_authority["credential_state_hash"]
                if provider_authority is not None
                else None
            ),
            execution_key=(
                provider_authority["execution_key"]
                if provider_authority is not None
                else None
            ),
        )
        computed_hash = ops.sha256_json(action_payload)
        supplied_hash = _normalize_media_hash(payload_hash, "payload_hash")
        if supplied_hash is not None and supplied_hash != computed_hash:
            raise ops.OperationsConflictError("payload_hash does not match canonical MediaOps proposal")
        previous = {
            "action_version": int(action.action_version or 1),
            "payload_hash": action.payload_hash,
            "content_variant_revision_id": str(action.content_variant_revision_id),
        }
        if int(binding["revision"].version) <= int(raw.get("content_variant_revision_version") or 0):
            raise ops.OperationsConflictError("revision must reference a newer ContentVariantRevision version")
        prior_approvals = await self._scalars(
            session,
            select(ExternalActionApproval).where(
                ExternalActionApproval.action_id == action.id,
                ExternalActionApproval.action_version == previous["action_version"],
                ExternalActionApproval.decision == "approved",
            ),
        )
        for approval in prior_approvals:
            session.add(
                ExternalActionApproval(
                    action_id=action.id,
                    owner_user_id=action.owner_user_id,
                    action_version=approval.action_version,
                    payload_hash=approval.payload_hash,
                    artifact_hashes=list(approval.artifact_hashes or []),
                    decision="invalidated",
                    reason="MediaOps proposal revised",
                    decided_by=ops._actor_id(actor),
                )
            )
        action.content_variant_revision_id = binding["revision"].id
        action.persona_revision_id = binding["persona_revision"].id
        action.platform_account_id = binding["account"].id if binding["account"] is not None else None
        action.platform_account_revision_id = binding["account_revision"].id if binding["account_revision"] is not None else None
        action.execution_mode = prior_execution_mode
        action.capability_snapshot_id = (
            provider_authority["capability_snapshot_id"]
            if provider_authority is not None
            else None
        )
        action.capability_snapshot_hash = (
            provider_authority["capability_snapshot_hash"]
            if provider_authority is not None
            else None
        )
        action.adapter_key = provider_authority["adapter_key"] if provider_authority is not None else None
        action.adapter_version = (
            provider_authority["adapter_version"]
            if provider_authority is not None
            else None
        )
        action.credential_state_hash = (
            provider_authority["credential_state_hash"]
            if provider_authority is not None
            else None
        )
        action.execution_key = (
            provider_authority["execution_key"]
            if provider_authority is not None
            else None
        )
        action.payload_json = action_payload
        action.payload_hash = computed_hash
        action.artifact_hashes = artifact_values
        action.action_version = int(action.action_version or 1) + 1
        action.version = int(action.version or 1) + 1
        action.status = "proposed"
        await self._flush_only(session)
        await self._event(
            session,
            actor=actor,
            entity_type="action",
            entity_id=action.id,
            event_type="action.revised",
            owner_user_id=action.owner_user_id,
            project_id=action.project_id,
            payload={
                "action_type": action.action_type,
                "previous": previous,
                "action_version": action.action_version,
                "version": action.version,
                "payload_hash": computed_hash,
                "invalidated_approval_count": len(prior_approvals),
            },
        )
        await self._flush_commit(session)
        return await self.get_action(session, actor, action.id)

    revise_media_proposal = revise_media_action

    async def list_media_actions(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        project_id: UUID | str | None = None,
        action_type: str | None = None,
        platform: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        session = self._resolve_session(session)
        if actor is None:
            raise ops.OperationsValidationError("actor is required")
        action_type_value = _normalize_media_action_type(action_type) if action_type else None
        platform_value = _normalize_media_platform(platform) if platform else None
        page_limit, page_offset = ops._bounded_page(limit, offset)
        project_uuid = ops._as_uuid(project_id, "project_id", required=False)
        if project_uuid is not None:
            await self._assert_access(session, actor, project_id=project_uuid, permission="read")
            scope_condition = ExternalAction.project_id == project_uuid
        else:
            scope_condition = await self._scope_less_condition(session, actor, ExternalAction)
        conditions: list[Any] = [scope_condition, ExternalAction.action_type.in_(tuple(MEDIA_ACTION_TYPES))]
        if action_type_value:
            conditions.append(ExternalAction.action_type == action_type_value)
        if platform_value:
            conditions.append(ExternalAction.platform == platform_value)
        if status:
            conditions.append(ExternalAction.status == str(status))
        rows = await self._scalars(
            session,
            select(ExternalAction)
            .where(*conditions)
            .order_by(ExternalAction.created_at.desc(), ExternalAction.id.desc())
            .limit(page_limit)
            .offset(page_offset),
        )
        result: list[dict[str, Any]] = []
        for row in rows:
            item = row.to_safe_dict()
            item.pop("payload", None)
            item.pop("source_url", None)
            result.append(item)
        return result

    async def get_media_adapter_status(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        platform_account_id: UUID | str | None = None,
        device_id: str | None = None,
        tab_id: int | None = None,
    ) -> dict[str, Any]:
        """既存adapter契約と本人が明示した対象の読み取り専用準備可否を返す。"""

        if actor is None:
            raise ops.OperationsValidationError("actor is required")
        readiness = None
        if platform_account_id is not None:
            from ...services.media_browser_preparation import MediaBrowserPreparationService
            readiness = await MediaBrowserPreparationService(self).readiness(
                session, actor, platform_account_id=platform_account_id, device_id=device_id, tab_id=tab_id)
        platforms: dict[str, dict[str, Any]] = {}
        for key, value in MEDIA_ADAPTER_STATUS.items():
            item = dict(value)
            policy = get_provider_capability(key) if callable(get_provider_capability) else None
            if policy is not None:
                # Installed route metadata grants no per-account authority and
                # never exposes credentials. Readiness owns that binding.
                item["registry_version"] = getattr(policy, "registry_version", None)
                item["adapter_key"] = getattr(policy, "adapter_key", None) or getattr(
                    policy,
                    "adapter_ref",
                    None,
                )
                item["operations"] = {
                    operation: getattr(policy.status_for(operation), "value", str(policy.status_for(operation)))
                    for operation in ("text", "image", "video", "schedule", "edit", "delete", "revenue")
                }
                installed = self.provider_adapter is not None and key in {"x", "youtube"}
                item["provider_execution"] = "account_readiness_required" if installed else "unavailable"
                item["provider_calls"] = installed
                item["adapter_version"] = getattr(policy, "adapter_version", None)
                item["provider_route"] = "official_api" if installed else None
                item["status"] = "provider_available" if installed else "manual"
                item["mode"] = "provider" if installed else "manual"
                item["manual_fallback_available"] = True
                from ...services.media_publication_contract import browser_publication_status
                item["browser_publication"] = browser_publication_status(key, readiness)
            platforms[key] = item
        return {
            "schema_version": "media-operations-adapter-status-v1",
            "provider_calls": any(item.get("provider_calls") for item in platforms.values()),
            "platforms": platforms,
        }

    media_adapter_status = get_media_adapter_status
    list_media_adapter_status = get_media_adapter_status

    async def _lock_media_publication_budget(self, session, actor, action):
        if action.action_type not in ("media.publish_content", "media.release_product"):
            return None
        from ...services.media_publication_budget import lock_publication_program
        from ...memory.models.media_operations_research import EditorialProgram, EditorialProgramRevision
        item = await self._get_or_404(session, ContentItem, action.content_item_id, "content_item_id")
        program = await self._get_or_404(session, EditorialProgram, item.editorial_program_id, "editorial_program_id")
        await self._assert_entity_access(session, actor, program, permission="write")
        if program.owner_user_id != action.owner_user_id or program.project_id != action.project_id:
            raise ops.OperationsConflictError("publication program scope does not match action")
        await lock_publication_program(session, program.id)
        revision = await self._scalar(session, select(EditorialProgramRevision).where(
            EditorialProgramRevision.editorial_program_id == program.id,
        ).order_by(EditorialProgramRevision.version.desc()).limit(1))
        if revision is None:
            raise ops.OperationsConflictError("publication program revision is unavailable")
        limit = revision.max_publications
        if limit is not None and (type(limit) is not int or not 0 <= limit <= 10000):
            raise ops.OperationsConflictError("publication program ceiling is invalid")
        return program.id, revision.id, limit

    async def _claim_media_publication(self, session, action, budget):
        from ...services.media_publication_budget import occupied_action, publication_usage, publication_units
        program_id, _, limit = budget
        if limit is not None:
            held = await self._scalar(session, select(ExternalAction.id).where(
                ExternalAction.id == action.id, occupied_action(),
            ))
            if held is not None:
                raise ops.OperationsConflictError("publication intent is unresolved; reconcile before retry")
            if await publication_usage(session, program_id) + publication_units(action.payload_json) > limit:
                raise ops.OperationsConflictError("publication_count_limit_reached")
        # PostgreSQL row locks and SQLite writer admission share this CAS. A
        # second caller that read approved before waiting cannot create a job.
        claimed = await self._execute(session, update(ExternalAction).where(
            ExternalAction.id == action.id, ExternalAction.version == action.version,
            ExternalAction.status == "approved",
        ).values(status="attempting", version=ExternalAction.version + 1)
          .execution_options(synchronize_session=False))
        if claimed.rowcount != 1:
            raise ops.OperationsConflictError("publication action changed before admission")
        await session.refresh(action)

    async def _media_not_submitted_evidence(self, session, actor, action, *,
                                            provider_receipt_ref, remote_resource_id,
                                            remote_status, provider_observed_at,
                                            evidence_note):
        if action.action_type not in ("media.publish_content", "media.release_product"):
            return None
        if remote_status != "not_submitted":
            return None
        observed = ops._parse_datetime(provider_observed_at)
        lookup = ops._text(provider_receipt_ref or remote_resource_id, "provider_lookup_ref", max_bytes=255)
        if not observed or not lookup or not evidence_note:
            raise ops.OperationsValidationError("not_submitted requires lookup reference, observation time and evidence note")
        return {"provider_lookup_ref": lookup, "remote_status": "not_submitted",
                "observed_at": observed.isoformat(), "evidence_note": evidence_note}

    async def _record_media_not_submitted(self, session, actor, action, attempt, evidence):
        from ...services.media_publication_budget import NOT_SUBMITTED_EVENT
        await self._event(session, actor=actor, entity_type="action", entity_id=action.id,
                          event_type=NOT_SUBMITTED_EVENT, owner_user_id=action.owner_user_id,
                          project_id=action.project_id,
                          payload={**evidence, "attempt_key": attempt.id.hex,
                                   "attempt_id": str(attempt.id), "action_version": attempt.action_version})

    async def _assert_no_unknown_media_provider_replay(self, session, action):
        if action.action_type not in MEDIA_ACTION_TYPES or action.execution_mode != "provider":
            return
        # Append-only uncertainty/reconciliation events survive a historical
        # manual failed transition. Quota settings must not permit replay.
        unknown = await self._scalar(session, select(OperationEvent.id).where(
            OperationEvent.entity_type == "action", OperationEvent.entity_id == action.id,
            OperationEvent.event_type.in_(("action.attempt.uncertain", "action.reconciled.failed")),
        ).limit(1))
        if unknown is not None:
            raise ops.OperationsInvalidTransitionError(
                "provider outcome has been uncertain; reconcile with positive receipt evidence; an unknown publication cannot be approved or replayed"
            )

    async def prepare_media_browser_action(self, session, actor, action_id, **kwargs):
        from ...services.media_browser_preparation import MediaBrowserPreparationService
        return await MediaBrowserPreparationService(self).prepare(session, actor, action_id, **kwargs)

    async def preview_media_bridge_connection(self, session, actor, account_id, **kwargs):
        from ...services.media_bridge_connection import MediaBridgeConnectionService
        return await MediaBridgeConnectionService(self).preview(session, actor, account_id, **kwargs)

    async def save_media_bridge_connection(self, session, actor, account_id, **kwargs):
        from ...services.media_bridge_connection import MediaBridgeConnectionService
        return await MediaBridgeConnectionService(self).save(session, actor, account_id, **kwargs)

    async def get_media_browser_preparation(self, session, actor, action_id):
        from ...services.media_browser_preparation import MediaBrowserPreparationService
        return await MediaBrowserPreparationService(self).get(session, actor, action_id)

    async def inspect_media_browser_preparation(self, session, actor, action_id, **kwargs):
        from ...services.media_browser_preparation import MediaBrowserPreparationService
        return await MediaBrowserPreparationService(self).inspect(session, actor, action_id, **kwargs)

    async def recover_provider_action(
        self, session: Any | None = None, actor: Any | None = None,
        action_id: UUID | str | None = None, *, expected_version: int | None,
        resume: bool = False,
    ) -> dict[str, Any]:
        """Observe/resume the exact fenced attempt; never mint a new intent.

        The compare-and-swap admission commits before provider I/O. Recovery
        remains uncertain on missing receipts, expired sessions or revocation.
        Only the trusted adapter may complete a recovered provider receipt.
        """
        session = self._resolve_session(session)
        if actor is None or action_id is None or type(resume) is not bool:
            raise ops.OperationsValidationError("actor, action_id and boolean resume are required")
        await self._assert_human(actor)
        action = await self._get_or_404(session, ExternalAction, action_id, "action_id", for_update=True)
        await self._assert_entity_access(session, actor, action, permission="write")
        await self._check_expected_version(action, expected_version)
        if action.action_type not in MEDIA_ACTION_TYPES or action.execution_mode != "provider" or action.status not in {"uncertain", "attempting"}:
            raise ops.OperationsInvalidTransitionError("only unresolved media provider actions can be recovered")
        if getattr(action, "legacy_evidence_incomplete", False):
            raise ops.OperationsConflictError("legacy_provider_evidence_incomplete")
        await self._assert_media_action_integrity(session, actor, action, require_readiness=resume)
        attempt = await self._scalar(session, select(ExternalActionAttempt).where(
            ExternalActionAttempt.action_id == action.id, ExternalActionAttempt.status.in_(["uncertain", "running"]),
        ).order_by(ExternalActionAttempt.started_at.desc()).limit(1).with_for_update())
        if attempt is None:
            raise ops.OperationsInvalidTransitionError("provider attempt is unavailable")
        if action.status == "attempting" and (attempt.status != "running"
            or attempt.provider_lease_expires_at is None or attempt.provider_lease_expires_at > datetime.utcnow()):
            raise ops.OperationsInvalidTransitionError("provider execution lease is still active")
        if (attempt.owner_user_id != action.owner_user_id or attempt.action_version != action.action_version
            or attempt.executor_type != "provider" or attempt.execution_mode != "provider"
            or attempt.provider_key != action.platform or attempt.provider_adapter_key != action.adapter_key
            or attempt.provider_adapter_version != action.adapter_version
            or attempt.credential_state_hash != action.credential_state_hash
            or attempt.execution_key != action.execution_key
            or attempt.capability_snapshot_id != action.capability_snapshot_id
            or attempt.capability_snapshot_hash != action.capability_snapshot_hash
            or getattr(attempt, "legacy_evidence_incomplete", False)):
            raise ops.OperationsConflictError("provider attempt authority changed before recovery")
        if resume:
            approval = await self._current_valid_approval(session, action)
            if approval is None or ops.canonicalize_payload(approval.artifact_hashes or []) != ops.canonicalize_payload(action.artifact_hashes or []):
                raise ops.OperationsInvalidTransitionError("exact human approval is required to resume provider writes")
        method = getattr(self.provider_adapter, "recover_internal", None)
        if not callable(method):
            raise ops.OperationsInvalidTransitionError("provider recovery adapter is unavailable")
        claimed = await self._execute(session, update(ExternalAction).where(
            ExternalAction.id == action.id, ExternalAction.version == action.version,
            ExternalAction.status == action.status,
        ).values(status="attempting", version=ExternalAction.version + 1).execution_options(synchronize_session=False))
        if claimed.rowcount != 1:
            raise ops.OperationsConflictError("publication action changed before recovery admission")
        await session.refresh(action)
        attempt.status = "running"
        attempt.finished_at = None
        attempt.provider_lease_expires_at = datetime.utcnow() + timedelta(minutes=15)
        await self._event(session, actor=actor, entity_type="action", entity_id=action.id,
            event_type="action.provider.recovery.started", owner_user_id=action.owner_user_id,
            project_id=action.project_id, payload={"attempt_id": str(attempt.id), "resume": resume})
        await self._flush_commit(session)
        recovery_fence_version = int(action.version)
        if not getattr(attempt, "provider_state_ciphertext", None):
            await self._mark_provider_attempt_uncertain(session, actor, action, attempt,
                expected_version=recovery_fence_version,
                note="expired execution recovered without a checkpoint; manual reconciliation is required")
            return await self.get_action(session, actor, action.id)
        try:
            # Revalidate after the durable fence, immediately before I/O.
            await self._assert_media_action_integrity(session, actor, action, require_readiness=resume)
            value = method(session=session, action=action, attempt=attempt, resume=resume)
            result = self._provider_result_projection(await value if isawaitable(value) else value)
            if result["status"] == "succeeded":
                await self.complete_attempt(session, actor, action.id, attempt.id,
                    status="succeeded", expected_version=int(action.version),
                    evidence_artifact_ids=result.get("evidence_artifact_ids", []),
                    provider_receipt_ref=result.get("provider_receipt_ref"),
                    remote_resource_id=result.get("remote_resource_id"), remote_url=result.get("remote_url"),
                    remote_status=result.get("remote_status"), provider_observed_at=result.get("provider_observed_at"),
                    evidence_note=result.get("evidence_note"), result_summary=result.get("result_summary"),
                    confirmation_level="provider_confirmed",
                    _provider_confirmation_token=ops._PROVIDER_ADAPTER_CONFIRMATION_TOKEN)
            else:
                await self._mark_provider_attempt_uncertain(session, actor, action, attempt,
                    expected_version=recovery_fence_version,
                    note="provider recovery remains unresolved: " + str(result.get("remote_status") or "receipt_unknown"))
        except Exception:
            await self._mark_provider_attempt_uncertain(session, actor, action, attempt,
                expected_version=recovery_fence_version,
                note="provider recovery could not be confirmed")
        return await self.get_action(session, actor, action.id)

    # -- OperationsService の差し込み口

    def _assert_connection_editable(self, connection: Any, metadata: Any) -> None:
        from ...services.media_bridge_connection import manual_bridge

        super()._assert_connection_editable(connection, metadata)
        if manual_bridge(connection) or "binding_mode" in (metadata or {}):
            raise ops.OperationsAuthorizationError(
                "Bridge connections must be changed through the human Bridge binding flow")

    def _connection_delete_blockers(self) -> tuple:
        return (
            (PlatformAccount, "この接続を使うSNSアカウントがあるため削除できません。"),
            (MediaPlatformCredential, "この接続を使うSNSアカウントの認証があるため削除できません。"),
            *super()._connection_delete_blockers(),
        )

    def _is_media_action(self, action: Any) -> bool:
        return action.action_type in MEDIA_ACTION_TYPES

    async def _record_publication_reservation(self, session, actor, action, attempt, budget) -> None:
        from ...services.media_publication_budget import RESERVATION_EVENT, publication_units

        await self._event(session, actor=actor, entity_type="action", entity_id=action.id,
                          event_type=RESERVATION_EVENT, owner_user_id=action.owner_user_id,
                          project_id=action.project_id,
                          payload={"attempt_key": attempt.id.hex, "attempt_id": str(attempt.id),
                                   "action_version": attempt.action_version,
                                   "program_id": str(budget[0]),
                                   "program_revision_id": str(budget[1]),
                                   "max_publications": budget[2],
                                   "units": publication_units(action.payload_json)})

    async def _action_content_titles(self, session: Any, actions: list[Any]) -> dict[Any, str]:
        titles = await super()._action_content_titles(session, actions)
        ids = {row.content_item_id for row in actions if row.content_item_id}
        if ids:
            rows = await self._scalars(session, select(ContentItem).where(ContentItem.id.in_(ids)))
            titles.update({row.id: row.title for row in rows})
        return titles
