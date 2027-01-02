"""MediaOps WS2 service.

Adds:
- fixed nine-slot Persona draft import/review/correction/atomic apply
- PlatformAccount stable identity + immutable state revisions

No provider calls, credentials, secret references, or filesystem paths are
accepted by this service.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError

from ..memory.models import (
    ExternalConnection,
    PLATFORM_CAPABILITY_STATUS_VALUES,
    PLATFORM_CREDENTIAL_STATUS_VALUES,
    MediaPlatformCredential,
    OperationEvent,
    PlatformAccount,
    PlatformAccountRevision,
)
from .media_operations_service import (
    MediaOperationsAuthorizationError,
    MediaOperationsConflictError,
    MediaOperationsService,
    MediaOperationsValidationError,
    _actor_id,
    _actor_field,
    _as_uuid,
    _bounded_page,
    _idempotency_key,
    _normalize_platforms,
    _optional_text,
    _required_text,
    _validated_resource_url,
    sha256_json,
)


_PLATFORM_ATTRIBUTES: tuple[tuple[str, str], ...] = (
    ("x", "platform_x"),
    ("pixiv", "platform_pixiv"),
    ("dlsite", "platform_dlsite"),
    ("patreon", "platform_patreon"),
    ("youtube", "platform_youtube"),
    ("instagram", "platform_instagram"),
    ("fanza", "platform_fanza"),
    ("tiktok", "platform_tiktok"),
)

_YOUTUBE_CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}\Z")


def _capability_status(
    value: Any,
    label: str,
) -> str:
    rendered = str(
        getattr(value, "value", value)
    ).strip().lower()
    if rendered not in (
        PLATFORM_CAPABILITY_STATUS_VALUES
    ):
        raise MediaOperationsValidationError(
            f"{label} must be unknown, available, or unsupported"
        )
    return rendered


def _credential_status(
    value: Any,
) -> str:
    rendered = str(
        getattr(value, "value", value)
    ).strip().lower()
    if rendered not in (
        PLATFORM_CREDENTIAL_STATUS_VALUES
    ):
        raise MediaOperationsValidationError(
            "credential_status must be unknown, "
            "not_configured, configured, or invalid"
        )
    return rendered


def _normalize_account_revision(
    *,
    display_name: Any,
    publish_capability: Any,
    media_capability: Any,
    analytics_capability: Any,
    credential_status: Any,
    remote_url: Any = None,
    adapter_ref: Any = None,
) -> dict[str, Any]:
    remote_url_value = None
    if remote_url not in (None, ""):
        remote_url_value = _validated_resource_url(remote_url)
    return {
        "display_name": _required_text(
            display_name,
            "display_name",
            255,
        ),
        "publish_capability": (
            _capability_status(
                publish_capability,
                "publish_capability",
            )
        ),
        "media_capability": (
            _capability_status(
                media_capability,
                "media_capability",
            )
        ),
        "analytics_capability": (
            _capability_status(
                analytics_capability,
                "analytics_capability",
            )
        ),
        "credential_status": (
            _credential_status(
                credential_status
            )
        ),
        "remote_url": remote_url_value,
        "adapter_ref": _optional_text(adapter_ref, "adapter_ref", 164),
    }


class MediaOperationsSetupService(
    MediaOperationsService
):
    """WS2 setup service built on WS1 ACL/session primitives."""

    async def _scope_condition(
        self,
        session: Any,
        actor: Any,
        model: Any,
        *,
        project_id: UUID | None,
    ) -> Any:
        if project_id is not None:
            await self._assert_access(
                session,
                actor,
                project_id=project_id,
                permission="read",
            )
            return (
                model.project_id
                == project_id
            )

        actor_id = _actor_id(actor)
        project_ids = (
            await self._authorized_project_ids(
                session,
                actor,
            )
        )
        role = str(_actor_field(actor, "role", "") or "").strip().lower()

        autonomous_discovery = bool(
            _actor_field(actor, "_autonomous_discovery", False)
        ) and role == "admin"
        personal = (
            model.project_id.is_(None)
            if autonomous_discovery
            else and_(
                model.project_id.is_(None),
                model.owner_user_id == actor_id,
            )
        )
        if not project_ids:
            return personal

        return or_(
            personal,
            model.project_id.in_(
                project_ids
            ),
        )

    async def _get_platform_account_row(
        self,
        session: Any,
        account_id: UUID | str,
        *,
        for_update: bool = False,
    ) -> PlatformAccount:
        from .media_operations_service import (
            MediaOperationsNotFoundError,
        )

        parsed = _as_uuid(
            account_id,
            "platform_account_id",
        )
        assert parsed is not None

        statement = (
            select(PlatformAccount)
            .where(
                PlatformAccount.id
                == parsed
            )
            .limit(1)
        )
        if for_update:
            statement = (
                statement.with_for_update()
            )

        account = await self._scalar(
            session,
            statement,
        )
        if account is None:
            raise MediaOperationsNotFoundError(
                "PlatformAccount not found"
            )
        return account

    async def _find_platform_account_by_idempotency(
        self,
        session: Any,
        *,
        owner_user_id: UUID,
        project_id: UUID | None,
        idempotency_key: str,
    ) -> PlatformAccount | None:
        conditions = [
            PlatformAccount.idempotency_key
            == idempotency_key
        ]

        if project_id is None:
            conditions.extend(
                [
                    PlatformAccount.project_id.is_(
                        None
                    ),
                    PlatformAccount.owner_user_id
                    == owner_user_id,
                ]
            )
        else:
            conditions.append(
                PlatformAccount.project_id
                == project_id
            )

        return await self._scalar(
            session,
            select(PlatformAccount)
            .where(*conditions)
            .limit(1),
        )

    async def _find_platform_account_identity(
        self,
        session: Any,
        *,
        owner_user_id: UUID,
        project_id: UUID | None,
        platform: str,
        account_ref: str,
    ) -> PlatformAccount | None:
        account_ref_condition = (
            func.lower(PlatformAccount.account_ref)
            == account_ref.casefold()
            if platform == "x"
            else PlatformAccount.account_ref == account_ref
        )
        conditions = [
            PlatformAccount.platform
            == platform,
            account_ref_condition,
        ]

        if project_id is None:
            conditions.extend(
                [
                    PlatformAccount.project_id.is_(
                        None
                    ),
                    PlatformAccount.owner_user_id
                    == owner_user_id,
                ]
            )
        else:
            conditions.append(
                PlatformAccount.project_id
                == project_id
            )

        return await self._scalar(
            session,
            select(PlatformAccount)
            .where(*conditions)
            .limit(1),
        )

    async def _find_platform_revision_by_idempotency(
        self,
        session: Any,
        *,
        account_id: UUID,
        idempotency_key: str,
    ) -> PlatformAccountRevision | None:
        return await self._scalar(
            session,
            select(
                PlatformAccountRevision
            )
            .where(
                PlatformAccountRevision.platform_account_id
                == account_id,
                PlatformAccountRevision.idempotency_key
                == idempotency_key,
            )
            .limit(1),
        )

    async def _find_platform_account_ref_event(
        self,
        session: Any,
        *,
        account_id: UUID,
        idempotency_key: str,
    ) -> OperationEvent | None:
        events = await self._scalars(
            session,
            select(OperationEvent)
            .where(
                OperationEvent.entity_type == "platform_account",
                OperationEvent.entity_id == account_id,
                OperationEvent.event_type
                == "media.platform_account.account_ref_updated",
            )
            .order_by(
                OperationEvent.created_at.desc(),
                OperationEvent.id.desc(),
            ),
        )
        for event in events:
            payload = event.payload_json
            if (
                isinstance(payload, dict)
                and payload.get("idempotency_key") == idempotency_key
            ):
                return event
        return None

    def _build_platform_revision(
        self,
        *,
        account: PlatformAccount,
        version: int,
        content: Mapping[str, Any],
        created_by: UUID,
        idempotency_key: str | None,
    ) -> PlatformAccountRevision:
        return PlatformAccountRevision(
            id=uuid4(),
            platform_account_id=account.id,
            owner_user_id=account.owner_user_id,
            project_id=account.project_id,
            version=version,
            display_name=content[
                "display_name"
            ],
            publish_capability=content[
                "publish_capability"
            ],
            media_capability=content[
                "media_capability"
            ],
            analytics_capability=content[
                "analytics_capability"
            ],
            credential_status=content[
                "credential_status"
            ],
            remote_url=content.get("remote_url"),
            adapter_ref=content.get("adapter_ref"),
            content_hash=sha256_json(
                content
            ),
            idempotency_key=idempotency_key,
            created_by=created_by,
        )

    async def _platform_summary_map(
        self,
        session: Any,
        accounts: Sequence[
            PlatformAccount
        ],
    ) -> dict[UUID, dict[str, Any]]:
        if not accounts:
            return {}

        account_ids = [
            account.id
            for account in accounts
        ]
        revisions = await self._scalars(
            session,
            select(
                PlatformAccountRevision
            )
            .where(
                PlatformAccountRevision.platform_account_id.in_(
                    account_ids
                )
            )
            .order_by(
                PlatformAccountRevision.platform_account_id.asc(),
                PlatformAccountRevision.version.desc(),
            ),
        )

        latest: dict[
            UUID,
            PlatformAccountRevision,
        ] = {}
        for revision in revisions:
            latest.setdefault(
                revision.platform_account_id,
                revision,
            )

        result: dict[
            UUID,
            dict[str, Any],
        ] = {}

        for account in accounts:
            revision = latest.get(
                account.id
            )
            if revision is None:
                raise MediaOperationsConflictError(
                    "PlatformAccount revision history is incomplete"
                )

            result[account.id] = {
                **account.to_safe_dict(),
                "current_revision": (
                    revision.to_safe_dict()
                ),
            }

        return result

    async def _platform_detail(
        self,
        session: Any,
        account: PlatformAccount,
    ) -> dict[str, Any]:
        revisions = await self._scalars(
            session,
            select(
                PlatformAccountRevision
            )
            .where(
                PlatformAccountRevision.platform_account_id
                == account.id
            )
            .order_by(
                PlatformAccountRevision.version.desc(),
                PlatformAccountRevision.id.desc(),
            )
            .limit(101),
        )

        if not revisions:
            raise MediaOperationsConflictError(
                "PlatformAccount revision history is incomplete"
            )

        visible = revisions[:100]

        return {
            **account.to_safe_dict(),
            "current_revision": (
                visible[0].to_safe_dict()
            ),
            "revisions": [
                revision.to_safe_dict()
                for revision in visible
            ],
            "revision_history_truncated": (
                len(revisions) > 100
            ),
        }

    async def list_platform_accounts(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        project_id: UUID | str | None = None,
        persona_id: UUID | str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        session = self._resolve_session(
            session
        )
        if actor is None:
            raise MediaOperationsValidationError(
                "actor is required"
            )

        project_uuid = _as_uuid(
            project_id,
            "project_id",
            required=False,
        )
        persona_uuid = _as_uuid(persona_id, "persona_id", required=False)
        if persona_uuid is not None:
            persona = await self._get_persona_row(session, persona_uuid)
            await self._assert_entity_access(session, actor, persona, permission="read")
            if project_uuid is not None and persona.project_id != project_uuid:
                raise MediaOperationsValidationError(
                    "persona and platform account query must share project scope"
                )
            project_uuid = persona.project_id

        page_limit, page_offset = (
            _bounded_page(
                limit,
                offset,
            )
        )

        condition = await self._scope_condition(
            session,
            actor,
            PlatformAccount,
            project_id=project_uuid,
        )
        if persona_uuid is not None:
            condition = and_(condition, PlatformAccount.persona_id == persona_uuid)

        accounts = await self._scalars(
            session,
            select(PlatformAccount)
            .where(condition)
            .order_by(
                PlatformAccount.created_at.desc(),
                PlatformAccount.id.desc(),
            )
            .limit(page_limit)
            .offset(page_offset),
        )

        summaries = (
            await self._platform_summary_map(
                session,
                accounts,
            )
        )

        return [
            summaries[
                account.id
            ]
            for account in accounts
        ]

    async def get_platform_account(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        account_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        session = self._resolve_session(
            session
        )
        if (
            actor is None
            or account_id is None
        ):
            raise MediaOperationsValidationError(
                "actor and platform_account_id are required"
            )

        account = await self._get_platform_account_row(
            session,
            account_id,
        )
        await self._assert_entity_access(
            session,
            actor,
            account,
            permission="read",
        )
        return await self._platform_detail(
            session,
            account,
        )

    async def update_youtube_channel_slot(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        account_id: UUID | str | None = None,
        *,
        expected_version: Any,
        channel_id: Any,
        activate: Any = False,
        idempotency_key: Any,
    ) -> dict[str, Any]:
        """Register a YouTube channel id, then optionally activate its slot.

        This changes only the account's local identity and lifecycle state.
        It does not verify a Google identity, create OAuth credentials, or
        authorize publication. The channel id must be registered in a prior
        call before a paused slot can be activated.
        """
        session = self._resolve_session(session)
        if actor is None or account_id is None:
            raise MediaOperationsValidationError(
                "actor and platform_account_id are required"
            )
        if type(activate) is not bool:
            raise MediaOperationsValidationError("activate must be a boolean")

        channel_id_value = _required_text(channel_id, "channel_id", 24)
        if not _YOUTUBE_CHANNEL_ID.fullmatch(channel_id_value):
            raise MediaOperationsValidationError(
                "channel_id must be a 24-character YouTube channel id starting with UC"
            )
        key = _idempotency_key(idempotency_key)
        if len(key) > 220:
            raise MediaOperationsValidationError(
                "idempotency_key exceeds maximum length"
            )
        revision_key = f"youtube-slot:{key}"

        # This operation changes a canonical publishing identity and is
        # reserved for a signed-in human, even if an agent has project access.
        from .operations_service import OperationsService

        operations = OperationsService()
        actor_id = await operations._assert_human(actor)
        account = await self._get_platform_account_row(
            session,
            account_id,
            for_update=True,
        )
        await self._assert_entity_access(
            session,
            actor,
            account,
            permission="write",
        )
        if (
            account.platform != "youtube"
            or account.project_id is None
            or account.persona_id is None
            or account.account_type != "profile"
        ):
            raise MediaOperationsValidationError(
                "YouTube channel setup requires a project-scoped Persona profile slot"
            )
        persona = await self._get_persona_row(session, account.persona_id)
        await self._assert_entity_access(
            session,
            actor,
            persona,
            permission="write",
        )
        if (
            persona.project_id != account.project_id
            or persona.owner_user_id != account.owner_user_id
        ):
            raise MediaOperationsConflictError(
                "YouTube slot Persona scope does not match its account"
            )
        placeholder_ref = (
            f"{persona.parent_brand_ref}:youtube"
            if isinstance(persona.parent_brand_ref, str)
            and persona.parent_brand_ref.startswith("sns-v6:")
            else None
        )
        if placeholder_ref is None:
            raise MediaOperationsValidationError(
                "YouTube channel setup requires a canonical SNS v6 Persona"
            )

        existing_revision = await self._find_platform_revision_by_idempotency(
            session,
            account_id=account.id,
            idempotency_key=revision_key,
        )
        if existing_revision is not None:
            if (
                account.account_ref == channel_id_value
                and (not activate or account.status == "active")
            ):
                return await self._platform_detail(session, account)
            raise MediaOperationsConflictError(
                "idempotency key was already used for a different YouTube slot update"
            )

        latest_revision = await self._scalar(
            session,
            select(PlatformAccountRevision)
            .where(PlatformAccountRevision.platform_account_id == account.id)
            .order_by(PlatformAccountRevision.version.desc())
            .limit(1)
            .with_for_update(),
        )
        if latest_revision is None:
            raise MediaOperationsConflictError(
                "PlatformAccount revision history is incomplete"
            )
        if isinstance(expected_version, bool) or not isinstance(expected_version, (int, str)):
            raise MediaOperationsValidationError(
                "expected_version must be an integer"
            )
        if isinstance(expected_version, str) and not re.fullmatch(
            r"[0-9]+",
            expected_version.strip(),
        ):
            raise MediaOperationsValidationError(
                "expected_version must be an integer"
            )
        try:
            expected = int(expected_version)
        except (TypeError, ValueError) as exc:
            raise MediaOperationsValidationError(
                "expected_version must be an integer"
            ) from exc
        if expected != latest_revision.version:
            raise MediaOperationsConflictError("stale PlatformAccount version")

        if activate and account.account_ref != channel_id_value:
            raise MediaOperationsValidationError(
                "register the matching YouTube channel id before activating the slot"
            )
        if account.connection_id is not None or await self._scalar(
            session,
            select(MediaPlatformCredential.id)
            .where(MediaPlatformCredential.platform_account_id == account.id)
            .limit(1),
        ):
            raise MediaOperationsConflictError(
                "a bound YouTube slot cannot be changed by channel setup"
            )
        if account.account_ref not in {placeholder_ref, channel_id_value}:
            raise MediaOperationsConflictError(
                "an already registered YouTube channel id cannot be replaced here"
            )

        identity = await self._find_platform_account_identity(
            session,
            owner_user_id=account.owner_user_id,
            project_id=account.project_id,
            platform="youtube",
            account_ref=channel_id_value,
        )
        if identity is not None and identity.id != account.id:
            raise MediaOperationsConflictError(
                "YouTube channel id is already registered to another slot in this Project"
            )

        old_account_ref = account.account_ref
        old_status = account.status
        next_status = "active" if activate else old_status
        if old_account_ref == channel_id_value and old_status == next_status:
            return await self._platform_detail(session, account)

        account.account_ref = channel_id_value
        account.status = next_status
        revision_content = latest_revision.to_safe_dict()
        content = {
            "display_name": revision_content["display_name"],
            "publish_capability": revision_content["publish_capability"],
            "media_capability": revision_content["media_capability"],
            "analytics_capability": revision_content["analytics_capability"],
            "credential_status": revision_content["credential_status"],
            "remote_url": revision_content["remote_url"],
            "adapter_ref": revision_content["adapter_ref"],
        }
        revision = self._build_platform_revision(
            account=account,
            version=latest_revision.version + 1,
            content=content,
            created_by=actor_id,
            idempotency_key=revision_key,
        )
        session.add(revision)
        await operations._event(
            session,
            actor=actor,
            entity_type="platform_account",
            entity_id=account.id,
            event_type="media.platform_account.youtube_channel_updated",
            owner_user_id=account.owner_user_id,
            project_id=account.project_id,
            payload={
                "action": "youtube_slot_activated" if activate else "youtube_channel_registered",
                "platform": "youtube",
                "persona_id": str(persona.id),
                "account_ref_before": old_account_ref,
                "account_ref_after": channel_id_value,
                "status_before": old_status,
                "status_after": next_status,
                "account_revision_version": revision.version,
            },
        )
        try:
            await self._flush_commit(session)
        except IntegrityError as exc:
            await self._rollback(session)
            raise MediaOperationsConflictError(
                "YouTube channel setup conflicted with a concurrent slot update"
            ) from exc
        return await self._platform_detail(session, account)

    async def update_platform_account_ref(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        account_id: UUID | str | None = None,
        *,
        account_ref: Any,
        expected_version: Any,
        idempotency_key: Any,
    ) -> dict[str, Any]:
        """Rebind an X account ref and any non-OAuth credential atomically."""
        session = self._resolve_session(session)
        if actor is None or account_id is None:
            raise MediaOperationsValidationError(
                "actor and platform_account_id are required"
            )

        raw_account_ref = _required_text(account_ref, "account_ref", 255)
        handle = raw_account_ref[1:] if raw_account_ref.startswith("@") else raw_account_ref
        if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle):
            raise MediaOperationsValidationError(
                "account_ref must be a valid X handle"
            )
        account_ref_value = f"@{handle}"
        key = _idempotency_key(idempotency_key)
        if len(key) > 220:
            raise MediaOperationsValidationError(
                "idempotency_key exceeds maximum length"
            )
        if isinstance(expected_version, bool) or not isinstance(
            expected_version,
            (int, str),
        ):
            raise MediaOperationsValidationError(
                "expected_version must be an integer"
            )
        if isinstance(expected_version, str) and not re.fullmatch(
            r"[0-9]+",
            expected_version.strip(),
        ):
            raise MediaOperationsValidationError(
                "expected_version must be an integer"
            )
        try:
            expected = int(expected_version)
        except (TypeError, ValueError) as exc:
            raise MediaOperationsValidationError(
                "expected_version must be an integer"
            ) from exc
        if expected < 1:
            raise MediaOperationsValidationError(
                "expected_version must be at least 1"
            )

        from .operations_service import OperationsService

        operations = OperationsService()
        actor_id = await operations._assert_human(actor)
        account = await self._get_platform_account_row(
            session,
            account_id,
            for_update=True,
        )
        await self._assert_entity_access(
            session,
            actor,
            account,
            permission="write",
        )
        if account.platform != "x":
            raise MediaOperationsValidationError(
                "account-ref updates are available only for X accounts"
            )

        previous_event = await self._find_platform_account_ref_event(
            session,
            account_id=account.id,
            idempotency_key=key,
        )
        if previous_event is not None:
            payload = previous_event.payload_json or {}
            if (
                payload.get("expected_account_revision") != expected
                or payload.get("account_ref_after") != account_ref_value
            ):
                raise MediaOperationsConflictError(
                    "idempotency key was already used for a different X account-ref update"
                )
            if account.account_ref != account_ref_value:
                raise MediaOperationsConflictError(
                    "X account identity changed after the account-ref update"
                )
            return await self._platform_detail(session, account)

        latest_revision = await self._scalar(
            session,
            select(PlatformAccountRevision)
            .where(PlatformAccountRevision.platform_account_id == account.id)
            .order_by(
                PlatformAccountRevision.version.desc(),
                PlatformAccountRevision.id.desc(),
            )
            .limit(1)
            .with_for_update(),
        )
        if latest_revision is None:
            raise MediaOperationsConflictError(
                "PlatformAccount revision history is incomplete"
            )
        if expected != latest_revision.version:
            raise MediaOperationsConflictError(
                "stale PlatformAccount version"
            )
        if account.account_ref == account_ref_value:
            return await self._platform_detail(session, account)

        identity = await self._find_platform_account_identity(
            session,
            owner_user_id=account.owner_user_id,
            project_id=account.project_id,
            platform="x",
            account_ref=account_ref_value,
        )
        if identity is not None and identity.id != account.id:
            raise MediaOperationsConflictError(
                "X account handle is already registered in this owner/project scope"
            )

        from .media_credential_vault_service import MediaCredentialVaultService

        vault = MediaCredentialVaultService()
        credential = await vault._credential(
            session,
            account.id,
            lock=True,
        )
        if credential is not None:
            await vault._assert_credential_binding(session, account, credential)
            if (
                credential.connection_type == "oauth"
                and credential.verification_code == "identity_match"
            ):
                raise MediaOperationsConflictError(
                    "a verified OAuth X identity cannot be changed"
                )

        old_account_ref = account.account_ref
        connection = None
        if account.connection_id is not None:
            connection = await self._scalar(
                session,
                select(ExternalConnection)
                .where(ExternalConnection.id == account.connection_id)
                .limit(1)
                .with_for_update()
                .execution_options(populate_existing=True),
            )
            if connection is None:
                raise MediaOperationsConflictError(
                    "X account connection binding is missing"
                )
            await self._assert_entity_access(
                session,
                actor,
                connection,
                permission="write",
            )
            if (
                connection.owner_user_id != account.owner_user_id
                or connection.project_id != account.project_id
                or str(connection.provider_key or "").strip().lower() != "x"
                or str(connection.remote_account_ref or "") != old_account_ref
            ):
                raise MediaOperationsConflictError(
                    "X account connection binding is invalid"
                )
            duplicate_connection = await self._scalar(
                session,
                select(ExternalConnection.id)
                .where(
                    ExternalConnection.owner_user_id == account.owner_user_id,
                    ExternalConnection.project_id == account.project_id,
                    ExternalConnection.provider_key == "x",
                    ExternalConnection.remote_account_ref == account_ref_value,
                    ExternalConnection.id != connection.id,
                )
                .limit(1),
            )
            if duplicate_connection is not None:
                raise MediaOperationsConflictError(
                    "X account handle is already registered to another connection"
                )

        credential_disabled = False
        if (
            credential is not None
            and credential.connection_type != "oauth"
            and credential.status != "disabled"
        ):
            await vault.disable_credential(
                session,
                actor,
                account.id,
                expected_revision=credential.revision,
                idempotency_key=f"account-ref-disable:{key}",
                commit=False,
            )
            credential_disabled = True

        latest_revision = await self._scalar(
            session,
            select(PlatformAccountRevision)
            .where(PlatformAccountRevision.platform_account_id == account.id)
            .order_by(
                PlatformAccountRevision.version.desc(),
                PlatformAccountRevision.id.desc(),
            )
            .limit(1)
            .with_for_update(),
        )
        if latest_revision is None:
            raise MediaOperationsConflictError(
                "PlatformAccount revision history is incomplete"
            )
        if connection is not None:
            connection.remote_account_ref = account_ref_value
            connection.version = int(connection.version or 1) + 1
            connection.updated_at = datetime.utcnow()
        account.account_ref = account_ref_value
        revision_content = latest_revision.to_safe_dict()
        revision = self._build_platform_revision(
            account=account,
            version=latest_revision.version + 1,
            content={
                "display_name": revision_content["display_name"],
                "publish_capability": revision_content["publish_capability"],
                "media_capability": revision_content["media_capability"],
                "analytics_capability": revision_content["analytics_capability"],
                "credential_status": revision_content["credential_status"],
                "remote_url": revision_content["remote_url"],
                "adapter_ref": revision_content["adapter_ref"],
            },
            created_by=actor_id,
            idempotency_key=f"platform-account-ref:{key}",
        )
        session.add(revision)
        await operations._event(
            session,
            actor=actor,
            entity_type="platform_account",
            entity_id=account.id,
            event_type="media.platform_account.account_ref_updated",
            owner_user_id=account.owner_user_id,
            project_id=account.project_id,
            payload={
                "action": "platform_account_ref_updated",
                "platform": "x",
                "persona_id": str(account.persona_id) if account.persona_id else None,
                "account_ref_before": old_account_ref,
                "account_ref_after": account_ref_value,
                "credential_disabled": credential_disabled,
                "account_revision_version": revision.version,
                "expected_account_revision": expected,
                "idempotency_key": key,
            },
        )
        try:
            await self._flush_commit(session)
        except IntegrityError as exc:
            await self._rollback(session)
            recovered = await self._get_platform_account_row(
                session,
                account_id,
            )
            await self._assert_entity_access(
                session,
                actor,
                recovered,
                permission="write",
            )
            recovered_event = await self._find_platform_account_ref_event(
                session,
                account_id=recovered.id,
                idempotency_key=key,
            )
            if (
                recovered.account_ref == account_ref_value
                and recovered_event is not None
                and (recovered_event.payload_json or {}).get(
                    "expected_account_revision"
                )
                == expected
            ):
                return await self._platform_detail(session, recovered)
            raise MediaOperationsConflictError(
                "X account-ref update conflicted with an existing account or connection"
            ) from exc

        return await self._platform_detail(session, account)

    async def create_platform_account(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        platform: Any,
        account_ref: Any,
        display_name: Any,
        publish_capability: Any = "unknown",
        media_capability: Any = "unknown",
        analytics_capability: Any = "unknown",
        credential_status: Any = "unknown",
        account_type: Any = "profile",
        remote_url: Any = None,
        adapter_ref: Any = None,
        connection_id: UUID | str | None = None,
        status: Any = "active",
        project_id: UUID | str | None = None,
        persona_id: UUID | str | None = None,
        idempotency_key: Any,
    ) -> dict[str, Any]:
        session = self._resolve_session(
            session
        )
        if actor is None:
            raise MediaOperationsValidationError(
                "actor is required"
            )

        project_uuid = _as_uuid(
            project_id,
            "project_id",
            required=False,
        )
        persona_uuid = _as_uuid(persona_id, "persona_id", required=False)
        connection_uuid = _as_uuid(connection_id, "connection_id", required=False)
        platform_value = _normalize_platforms([platform])[0]
        persona = None
        if persona_uuid is not None:
            persona = await self._get_persona_row(session, persona_uuid)
            await self._assert_entity_access(
                session, actor, persona, permission="write"
            )
            if project_uuid is not None and persona.project_id != project_uuid:
                raise MediaOperationsValidationError(
                    "persona and platform account must share project scope"
                )
            project_uuid = persona.project_id
        connection = None
        if connection_uuid is not None:
            connection = await self._scalar(
                session,
                select(ExternalConnection)
                .where(ExternalConnection.id == connection_uuid)
                .limit(1),
            )
            if connection is None:
                raise MediaOperationsValidationError("connection_id not found")
            await self._assert_entity_access(
                session,
                actor,
                connection,
                permission="write",
            )
            if connection.project_id != project_uuid:
                raise MediaOperationsValidationError(
                    "connection and platform account must share project scope"
                )
            if str(connection.provider_key or "").strip().lower() != platform_value:
                raise MediaOperationsValidationError(
                    "connection provider does not match platform"
                )
        actor_id = await self._assert_create_scope(
            session,
            actor,
            project_uuid,
        )
        # A personal Character remains owned by the Character owner even when
        # an administrator performs the setup action. Otherwise the account
        # would disappear from the owner's personal ACL after creation.
        account_owner_id = (
            persona.owner_user_id
            if persona is not None and project_uuid is None
            else actor_id
        )
        # Keep the stable account owner aligned with a supplied connection in
        # every scope.  Publication/content and vault ACLs both use the
        # account owner as an execution boundary; silently attaching another
        # member's connection would create an account that can never publish
        # or accept a credential safely.
        if (
            connection is not None
            and connection.owner_user_id != account_owner_id
        ):
            raise MediaOperationsAuthorizationError(
                "platform account connection owner does not match"
            )
        key = _idempotency_key(
            idempotency_key
        )
        account_ref_value = (
            _required_text(
                account_ref,
                "account_ref",
                255,
            )
        )
        content = (
            _normalize_account_revision(
                display_name=display_name,
                # Capability and credential state are server-owned.  The
                # legacy arguments remain accepted for source compatibility,
                # but caller-provided "available/configured" values must not
                # manufacture provider readiness.
                publish_capability="unknown",
                media_capability="unknown",
                analytics_capability="unknown",
                credential_status="unknown",
                remote_url=remote_url,
                adapter_ref=adapter_ref,
            )
        )
        account_type_value = _required_text(account_type or "profile", "account_type", 32).lower()
        if any(character.isspace() for character in account_type_value):
            raise MediaOperationsValidationError("account_type must not contain whitespace")
        status_value = _required_text(status or "active", "status", 16).lower()
        if status_value not in {"active", "paused"}:
            raise MediaOperationsValidationError("status must be active or paused")

        create_hash = sha256_json(
            {
                "project_id": (
                    str(project_uuid)
                    if project_uuid
                    is not None
                    else None
                ),
                "persona_id": str(persona_uuid) if persona_uuid is not None else None,
                "connection_id": str(connection_uuid) if connection_uuid is not None else None,
                "account_type": account_type_value,
                "status": status_value,
                "platform": (
                    platform_value
                ),
                "account_ref": (
                    account_ref_value
                ),
                "revision": content,
            }
        )

        existing = (
            await self._find_platform_account_by_idempotency(
                session,
                owner_user_id=account_owner_id,
                project_id=project_uuid,
                idempotency_key=key,
            )
        )
        if existing is not None:
            if (
                existing.create_hash
                != create_hash
            ):
                raise MediaOperationsConflictError(
                    "idempotency key was already used "
                    "with a different PlatformAccount payload"
                )
            return await self._platform_detail(
                session,
                existing,
            )

        identity = (
            await self._find_platform_account_identity(
                session,
                owner_user_id=account_owner_id,
                project_id=project_uuid,
                platform=platform_value,
                account_ref=account_ref_value,
            )
        )
        if identity is not None:
            raise MediaOperationsConflictError(
                "PlatformAccount identity already exists"
            )

        account = PlatformAccount(
            id=uuid4(),
            owner_user_id=account_owner_id,
            project_id=project_uuid,
            persona_id=persona_uuid,
            connection_id=connection_uuid,
            account_type=account_type_value,
            remote_url=content["remote_url"],
            status=status_value,
            platform=platform_value,
            account_ref=account_ref_value,
            create_hash=create_hash,
            idempotency_key=key,
            created_by=actor_id,
        )
        revision = (
            self._build_platform_revision(
                account=account,
                version=1,
                content=content,
                created_by=actor_id,
                idempotency_key=None,
            )
        )

        session.add(account)
        session.add(revision)

        try:
            await self._flush_commit(
                session
            )
        except IntegrityError as exc:
            await self._rollback(
                session
            )

            recovered = (
                await self._find_platform_account_by_idempotency(
                    session,
                    owner_user_id=account_owner_id,
                    project_id=project_uuid,
                    idempotency_key=key,
                )
            )
            if (
                recovered is not None
                and recovered.create_hash
                == create_hash
            ):
                return await self._platform_detail(
                    session,
                    recovered,
                )

            raise MediaOperationsConflictError(
                "PlatformAccount conflicts with an existing record"
            ) from exc

        return await self._platform_detail(
            session,
            account,
        )

    async def append_platform_account_revision(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        account_id: UUID | str | None = None,
        *,
        expected_version: Any,
        display_name: Any,
        remote_url: Any = None,
        idempotency_key: Any,
    ) -> dict[str, Any]:
        session = self._resolve_session(
            session
        )
        if (
            actor is None
            or account_id is None
        ):
            raise MediaOperationsValidationError(
                "actor and platform_account_id are required"
            )

        account = (
            await self._get_platform_account_row(
                session,
                account_id,
                for_update=True,
            )
        )
        actor_id = (
            await self._assert_entity_access(
                session,
                actor,
                account,
                permission="write",
            )
        )
        key = _idempotency_key(
            idempotency_key
        )
        latest_revision = await self._scalar(
            session,
            select(PlatformAccountRevision)
            .where(
                PlatformAccountRevision.platform_account_id == account.id,
            )
            .order_by(
                PlatformAccountRevision.version.desc(),
                PlatformAccountRevision.id.desc(),
            )
            .limit(1),
        )
        if latest_revision is None:
            raise MediaOperationsConflictError("PlatformAccount revision history is incomplete")
        if remote_url is None:
            remote_url = latest_revision.remote_url
        content = (
            _normalize_account_revision(
                display_name=display_name,
                # Preserve the latest server-observed capability state.  A
                # revision command is not a provider verification boundary.
                publish_capability=latest_revision.publish_capability,
                media_capability=latest_revision.media_capability,
                analytics_capability=latest_revision.analytics_capability,
                credential_status=latest_revision.credential_status,
                remote_url=remote_url,
                adapter_ref=latest_revision.adapter_ref,
            )
        )
        content_hash = sha256_json(
            content
        )

        existing = (
            await self._find_platform_revision_by_idempotency(
                session,
                account_id=account.id,
                idempotency_key=key,
            )
        )
        if existing is not None:
            if (
                existing.content_hash
                != content_hash
            ):
                raise MediaOperationsConflictError(
                    "idempotency key was already used "
                    "with different PlatformAccount revision content"
                )
            return existing.to_safe_dict()

        current_version = await self._scalar(
            session,
            select(
                func.max(
                    PlatformAccountRevision.version
                )
            ).where(
                PlatformAccountRevision.platform_account_id
                == account.id
            ),
        )
        current = int(
            current_version or 0
        )

        try:
            expected = int(
                expected_version
            )
        except (TypeError, ValueError) as exc:
            raise MediaOperationsValidationError(
                "expected_version must be an integer"
            ) from exc

        if expected != current:
            raise MediaOperationsConflictError(
                "stale PlatformAccount version"
            )

        revision = (
            self._build_platform_revision(
                account=account,
                version=current + 1,
                content=content,
                created_by=actor_id,
                idempotency_key=key,
            )
        )
        session.add(revision)

        try:
            await self._flush_commit(
                session
            )
        except IntegrityError as exc:
            await self._rollback(
                session
            )

            recovered_account = (
                await self._get_platform_account_row(
                    session,
                    account_id,
                )
            )
            await self._assert_entity_access(
                session,
                actor,
                recovered_account,
                permission="write",
            )

            recovered = (
                await self._find_platform_revision_by_idempotency(
                    session,
                    account_id=recovered_account.id,
                    idempotency_key=key,
                )
            )
            if (
                recovered is not None
                and recovered.content_hash
                == content_hash
            ):
                return recovered.to_safe_dict()

            raise MediaOperationsConflictError(
                "PlatformAccount revision changed concurrently"
            ) from exc

        return revision.to_safe_dict()
