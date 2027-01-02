"""Muse conversation receipts and exclusive credential maintenance."""

import asyncio
import contextvars
import time
from contextlib import asynccontextmanager
from uuid import uuid4

from src.memory.models.shared_resources import ResourceRequest, ResourceEvent
from .runtime import SharedResourceRuntime
from .targets import conversation_target, held_target, resolve_vm_target

_AUTH_REFRESH_SUFFIX = ":after-auth-refresh"
_active = contextvars.ContextVar("muse_maintenance_active", default=())


class MusePreconditionError(RuntimeError):
    """The operation failed before changing the physical target."""


class MuseGrantTimeout(MusePreconditionError):
    """The maintenance grant was not received before the caller's deadline."""


class MuseSection:
    def __init__(self, request_id, owner, resource_id, runtime=None, adopted=False):
        self.request_id = request_id
        self.owner = owner
        self.resource_id = resource_id
        self.uncertain = False
        self.runtime = runtime
        self.adopted = adopted

    def mark_uncertain(self):
        self.uncertain = True

    async def checkpoint(self, correlation, *, allow_nonce_update: bool = False):
        if self.runtime is None:
            return
        async with self.runtime._session() as db:
            await self.runtime.service._lock(db)
            row = await db.get(ResourceRequest, self.request_id)
            if not row or row.owner != self.owner or row.state not in ("held", "confirming"):
                raise ValueError("inactive muse operation")
            evidence = dict(row.evidence or {})
            previous = evidence.get("muse_correlation")
            if previous:
                if previous.get("identity") != correlation.get("identity"):
                    raise ValueError("muse correlation changed")
                if previous.get("nonce") and correlation.get("nonce") != previous["nonce"]:
                    if not allow_nonce_update:
                        raise ValueError("muse nonce changed")
                    prior = [
                        item
                        for item in (previous.get("previous_nonces") or [])
                        if isinstance(item, str) and item
                    ]
                    if previous["nonce"] not in prior:
                        prior.append(previous["nonce"])
                    correlation = {**previous, **correlation, "previous_nonces": prior}
                else:
                    correlation = {**previous, **correlation}
            evidence["muse_correlation"] = correlation
            row.evidence = evidence
            db.add(ResourceEvent(request_id=row.id, event="muse_correlation", data=correlation))
            await db.commit()


@asynccontextmanager
async def muse_section(
    *,
    config=None,
    session_factory=None,
    runtime=None,
    operation_id=None,
    owner="system:muse-maintenance",
    maintenance=True,
    correlation=None,
    after_auth_refresh=False,
    grant_deadline=None,
):
    rid = conversation_target("muse", config)
    legacy = resolve_vm_target("muse", config)
    from .boundary import _context, resource_section
    context = _context.get()
    if not maintenance and context is not None and "job_id" in context[0]:
        runtime = context[1]
    task = asyncio.current_task()
    for active_task, active_rid, section in reversed(_active.get()):
        if active_task is task and active_rid == rid:
            try:
                yield section
            except BaseException as exc:
                from src.services.muse_reset_service import ResetConflict
                from starlette.exceptions import HTTPException

                if not (isinstance(exc, MusePreconditionError)
                        or (maintenance and (isinstance(exc, (PermissionError, ResetConflict))
                            or (isinstance(exc, HTTPException) and 400 <= exc.status_code < 500)))):
                    section.mark_uncertain()
                raise
            return
    if runtime is None:
        if session_factory is None:
            from src.memory.database import get_database_manager

            session_factory = get_database_manager().get_session
        runtime = SharedResourceRuntime(session_factory)
    # Park only actual conflicts on the binding or its authentication.
    if not maintenance and context is not None and "job_id" in context[0]:
        op = str(operation_id or uuid4().hex)
        # The first grant was released before the exclusive auth refresh.
        # Give re-entry one deterministic grant, keeping the original execution
        # identity for recovery, checkpointing and cancellation.
        refreshed_op = op + _AUTH_REFRESH_SUFFIX
        if correlation is not None:
            from sqlalchemy import select
            from . import boundary
            values = context[0]
            owner = "user:" + values["owner_user_id"]
            async with runtime._session() as db:
                rows = (await db.scalars(select(ResourceRequest).where(
                    ResourceRequest.owner == owner,
                    ResourceRequest.state.in_(("held", "confirming")),
                ))).all()
                matches = []
                for row in rows:
                    metadata = row.metadata_json or {}
                    original = held_target(row.needs, "muse", config)
                    operation = ((row.evidence or {}).get("operations") or {}).get(original, {})
                    if (all(str(metadata.get(k)) == str(values.get(k)) for k in
                            ("owner_user_id", "job_id", "step_id", "plan_generation"))
                            and metadata.get("operation_id") in (op, refreshed_op)
                            and original and row.needs == [{"resource_id": original, "slots": 1}]
                            and operation.get("adapter") == "muse"
                            and operation.get("identity") == {"execution": op}
                            and not operation.get("finished")
                            and ((row.evidence or {}).get("muse_correlation") or {}).get("identity") == correlation.get("identity")):
                        matches.append((row.id, original))
            if len(matches) > 1:
                raise ValueError("ambiguous muse hold")
            if matches:
                request_id, rid = matches[0]
                if request_id in boundary._inflight:
                    raise RuntimeError("muse operation is already executing")
                boundary._inflight[request_id] = task
                resource = boundary.ResourceSection(runtime, request_id, owner, rid)
                section = MuseSection(request_id, owner, rid, runtime, adopted=True)
                try:
                    try:
                        yield section
                    except BaseException:
                        section.mark_uncertain()
                        raise
                    finally:
                        if not section.uncertain:
                            await resource.finish_operation(adapter="muse", identity={"execution": op}, confirmed=True)
                        await asyncio.shield(runtime.release(request_id, owner))
                finally:
                    boundary._inflight.pop(request_id, None)
                return
        channel = (correlation or {}).get("channel")
        grant_op = refreshed_op if after_auth_refresh else op
        async with resource_section(rid, operation_id=grant_op, vm_channel=channel,
                                    legacy_muse_target=legacy) as resource:
            section = MuseSection(resource.request_id, resource.owner, rid, runtime)
            identity = {"execution": op}
            await resource.begin_operation(adapter="muse", identity=identity)
            if correlation is not None:
                await section.checkpoint(correlation)
            try:
                yield section
            except BaseException:
                section.mark_uncertain()
                raise
            finally:
                if not section.uncertain:
                    await resource.finish_operation(adapter="muse", identity=identity, confirmed=True)
        return
    request_id = "muse-maintenance:" + uuid4().hex
    section = MuseSection(request_id, owner, rid)
    need = {"resource_id": rid, "slots": 1}
    if maintenance:
        need["vm_maintenance"] = True
    request = await runtime.service.acquire(
        request_id,
        owner,
        [need],
        metadata={"operation_id": str(operation_id or request_id), "legacy_muse_target": legacy},
        _vm_maintenance=maintenance,
    )
    try:
        if grant_deadline is None:
            while request["state"] == "waiting":
                await asyncio.sleep(runtime.poll_interval)
                request = await runtime.service.get(request_id)
        else:
            if time.monotonic() >= grant_deadline:
                raise MuseGrantTimeout("Muse maintenance grant deadline expired")
            deadline = asyncio.timeout(max(0, grant_deadline - time.monotonic()))
            try:
                async with deadline:
                    while request["state"] == "waiting":
                        await asyncio.sleep(runtime.poll_interval)
                        request = await runtime.service.get(request_id)
            except TimeoutError as exc:
                if not deadline.expired():
                    raise
                raise MuseGrantTimeout("Muse maintenance grant deadline expired") from exc
            if time.monotonic() >= grant_deadline:
                raise MuseGrantTimeout("Muse maintenance grant deadline expired")
    except MuseGrantTimeout:
        # This request has not entered the section, even if grant raced expiry.
        # Release only its reservation; never touch the other active turn.
        await asyncio.shield(
            runtime.service.release(
                request_id,
                owner,
                probe=lambda row: row["id"] == request_id,
                reason="grant_deadline",
            )
        )
        raise
    except asyncio.CancelledError:
        await asyncio.shield(
            runtime.service.release(
                request_id,
                owner,
                probe=lambda row: row["id"] == request_id,
                reason="cancelled",
            )
        )
        raise
    if request["state"] != "held":
        raise RuntimeError(f"resource request is {request['state']}")
    token = _active.set((*_active.get(), (task, rid, section)))
    complete = False
    try:
        try:
            yield section
            complete = not section.uncertain
        except (PermissionError,):
            complete = maintenance
            raise
        except Exception as exc:
            from src.services.muse_reset_service import ResetConflict

            from starlette.exceptions import HTTPException

            if isinstance(exc, MusePreconditionError) or (maintenance and (isinstance(exc, ResetConflict) or (isinstance(exc, HTTPException) and 400 <= exc.status_code < 500))):
                complete = True
            raise
    finally:
        _active.reset(token)
        # This proof is private to this completed section and this request ID.
        await asyncio.shield(
            runtime.service.release(
                request_id,
                owner,
                probe=lambda row: complete and row["id"] == request_id,
            )
        )


async def pending_job_admission():
    """Find the one pending Muse operation for the current job step."""
    from sqlalchemy import select
    from .boundary import _context
    context = _context.get()
    if context is None or "job_id" not in context[0]:
        return None
    values, runtime = context
    owner = "user:" + values["owner_user_id"]
    async with runtime._session() as db:
        rows = (await db.scalars(select(ResourceRequest).where(
            ResourceRequest.owner == owner, ResourceRequest.state.in_(("held", "confirming"))
        ))).all()
        matches = []
        for row in rows:
            metadata = row.metadata_json or {}
            evidence = row.evidence or {}
            correlation = evidence.get("muse_correlation") or {}
            if (correlation.get("identity") and all(str(metadata.get(k)) == str(values.get(k))
                    for k in ("owner_user_id", "job_id", "step_id", "plan_generation"))
                    and str(metadata.get("operation_id", "")).startswith("muse:")):
                matches.append({
                    "operation_id": metadata["operation_id"].removesuffix(_AUTH_REFRESH_SUFFIX),
                    "correlation": {"identity": correlation["identity"]},
                })
        if len(matches) > 1:
            raise ValueError("ambiguous muse hold")
        return matches[0] if matches else None


@asynccontextmanager
async def _held_confirming_admission(**_):
    yield MuseSection("confirming-probe", "", "", adopted=True)


async def resolve_muse_operation(runtime, entry, need):
    """Read-only reconciliation for a confirming Muse turn.

    Confirms completion when the stored card, run and binding proves no remote
    turn is in flight, or when read-only Muse history reconciliation confirms
    the correlated turn finished.
    """
    import uuid
    from sqlalchemy import select
    from sqlalchemy.exc import SQLAlchemyError
    from src.jobs.models import AgentJobMuseBinding
    from src.memory.models import AgentRun, ConversationSession, KanbanCard

    request_id = need.get("_request_id")
    if not request_id:
        return False
    async with runtime._session() as db:
        row = await db.get(ResourceRequest, request_id)
        if row is None or row.state != "confirming":
            return False
        meta = row.metadata_json if isinstance(row.metadata_json, dict) else {}
        evidence = row.evidence if isinstance(row.evidence, dict) else {}
        correlation = evidence.get("muse_correlation") if isinstance(evidence.get("muse_correlation"), dict) else {}
        try:
            jid = uuid.UUID(str(meta["job_id"]))
            aid = uuid.UUID(str(meta["attempt_id"]))
        except (KeyError, ValueError, TypeError):
            return False
        try:
            async with db.begin_nested():
                card = await db.get(KanbanCard, jid)
                run = await db.get(AgentRun, aid)
        except SQLAlchemyError:
            return False
        if (
            card is None
            or run is None
            or run.job_id != card.id
            or row.owner != "user:" + str(card.owner_id)
            or str(meta.get("owner_user_id")) != str(card.owner_id)
        ):
            return False
        if run.status in ("queued", "running"):
            return False
        if run.status == "succeeded":
            return True
        if run.status in ("failed", "cancelled") and run.side_effects == "none":
            return True
        binding = None
        session_id = None
        try:
            async with db.begin_nested():
                # Older runs used their own id. Never inspect another member's thread.
                card_binding = await db.scalar(select(AgentJobMuseBinding).where(
                    AgentJobMuseBinding.job_id == card.id,
                    AgentJobMuseBinding.binding_key.in_((run.chat_member_id, run.id))))
        except SQLAlchemyError:
            return False
        if card_binding is not None:
            if not isinstance(card_binding.binding, dict):
                return False
            session_id = str(card_binding.binding_key)
            raw = card_binding.binding
            binding = dict(raw.get("binding")) if isinstance(raw.get("binding"), dict) else dict(raw)
        elif card.conversation_id:
            try:
                conv_id = uuid.UUID(str(card.conversation_id))
                async with db.begin_nested():
                    conv = await db.get(ConversationSession, conv_id)
            except (ValueError, TypeError, SQLAlchemyError):
                conv = None
            if conv is not None and str(conv.user_id) == str(card.owner_id):
                session_id = str(conv.id)
                context = conv.context if isinstance(conv.context, dict) else {}
                remote = context.get("muse_remote") if isinstance(context.get("muse_remote"), dict) else {}
                raw_binding = remote.get("binding")
                if isinstance(raw_binding, dict):
                    binding = dict(raw_binding)
        if isinstance(binding, dict):
            if str(binding.get("last_acknowledged_run_id") or "") == str(run.id):
                return True
            corr_nonce = correlation.get("nonce")
            if corr_nonce and binding.get("last_acknowledged_nonce_hash") == corr_nonce:
                return True
            if (
                binding.get("state") == "bound"
                and binding.get("safe_to_send") is True
                and not binding.get("current_turn_nonce")
                and not binding.get("current_run_id")
            ):
                return True
            if (
                binding.get("state") == "thread_create_pending"
                and str(binding.get("thread_id") or "").startswith("pending-thread:")
                and not binding.get("current_turn_nonce")
            ):
                return True
        reconcile_info = None
        if (
            isinstance(binding, dict)
            and session_id
            and binding.get("thread_id")
            and not str(binding.get("thread_id")).startswith("pending-thread:")
            and binding.get("current_turn_nonce")
            and str(binding.get("current_run_id") or "") == str(run.id)
            and getattr(runtime, "config", None) is not None
        ):
            reconcile_info = {
                "owner_id": str(card.owner_id),
                "agent_id": str(run.agent_id or ""),
                "agent_revision_id": str(run.agent_revision_id or ""),
                "attempt_id": str(run.id),
                "session_id": session_id,
            }
    if reconcile_info is None:
        return False
    from src.jobs.executors.context import ExecutorContext, build_muse_adapter

    ctx = ExecutorContext(config=runtime.config, session_factory=runtime._factory)
    adapter = build_muse_adapter(ctx)
    if adapter is None:
        return False
    authority = await ctx.resolve_muse_authority(
        reconcile_info["owner_id"],
        reconcile_info["agent_id"],
        reconcile_info["agent_revision_id"],
    )
    if not isinstance(authority, dict):
        return False
    authority = {**authority, "capabilities": ["remote_agent_delegate"]}
    # This confirming ResourceRequest already protects the binding; probe history
    # read-only under the existing hold without re-entering acquire().
    adapter.admission = _held_confirming_admission
    claim = {
        "work_item_id": reconcile_info["attempt_id"],
        "source_id": reconcile_info["attempt_id"],
        "execution_adapter": "remote_agent_turn",
        "required_capabilities": ["remote_agent_delegate"],
        "metadata": {
            "owner_id": reconcile_info["owner_id"],
            "agent_id": reconcile_info["agent_id"],
            "agent_revision_id": reconcile_info["agent_revision_id"],
            "execution_target": "remote_muse",
            "remote_target_key": reconcile_info["session_id"],
        },
    }
    outcome = await adapter.reconcile(claim, current_authority=authority, preserve_binding=True)
    outcome_meta = outcome.metadata if isinstance(getattr(outcome, "metadata", None), dict) else {}
    return outcome.classification == "succeeded" and outcome_meta.get("history_reconciled") is True
