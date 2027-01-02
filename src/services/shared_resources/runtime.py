"""Runtime facade for the durable resource ledger.

Probes must return True only when the actual use represented by a need ended.
Missing or failing probes leave the request in confirming state.
"""

import asyncio
import contextvars
import inspect
import logging
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from datetime import datetime

from sqlalchemy import select
from src.memory.models.shared_resources import Resource, ResourceRequest, ResourceEvent
from .proofs import process_status, owned_tree_status
from . import SharedResourceService, confirming_reclaim_reason, expiration_reason, now

log = logging.getLogger(__name__)
_owner = contextvars.ContextVar("shared_resource_owner", default=None)


@contextmanager
def bind_owner(owner):
    token = _owner.set(owner)
    try:
        yield
    finally:
        _owner.reset(token)


class SharedResourceRuntime:
    def __init__(
        self,
        session_factory,
        *,
        probes=None,
        resolvers=None,
        poll_interval=1,
        heartbeat_timeout=120,
        probe_timeout=None,
        config=None,
        confirming_timeout_seconds=None,
    ):
        self._factory = session_factory
        self.config = config
        self.confirming_timeout_seconds = confirming_timeout_seconds
        # edition:personal begin media
        from .comfyui import resolve_operation as resolve_comfyui
        # edition:personal end media
        # edition:personal begin personal-ai
        from .muse import resolve_muse_operation
        # edition:personal end personal-ai
        # edition:personal begin personal-ai
        from .remote_turn import resolve_remote_turn
        # edition:personal end personal-ai
        self.resolvers = {
            # edition:personal begin personal-ai
            ("vm", "pickle"): lambda entry, need: resolve_remote_turn(self, entry, need),
            ("vm", "cue"): lambda entry, need: resolve_remote_turn(self, entry, need),
            ("vm", "claude_duet"): lambda entry, need: resolve_remote_turn(self, entry, need),
            # edition:personal end personal-ai
            # edition:personal begin media
            ("gpu", "comfyui"): resolve_comfyui,
            # edition:personal end media
            # edition:personal begin personal-ai
            ("vm", "muse"): lambda entry, need: resolve_muse_operation(self, entry, need),
            # edition:personal end personal-ai
        }
        # edition:personal begin personal-ai
        for adapter in ("pickle", "cue", "claude_duet", "muse"):
            self.resolvers["conversation", adapter] = self.resolvers["vm", adapter]
        # edition:personal end personal-ai
        self.resolvers.update(resolvers or {})
        self.probes = {
            "cpu": self._process_probe, "ram": self._process_probe,
            "desktop": self._process_probe, "browser": self._process_probe,
            "conversation": self._evidence_probe, "workspace": self._evidence_probe,
            "device": self._evidence_probe, "vm": self._evidence_probe, "gpu": self._evidence_probe,
        }
        self.probes.update(probes or {})
        self.poll_interval = poll_interval
        self.heartbeat_timeout = heartbeat_timeout
        self.probe_timeout = probe_timeout
        self.service = SharedResourceService(self._session, config=config)
        self._retry = {}
        self._task = None

    @asynccontextmanager
    async def _session(self):
        session = self._factory()
        if inspect.isawaitable(session):
            session = await session
        async with session:
            yield session

    async def record_process(self, request_id, resource_id, pid, create_time):
        """Record an executor-observed process identity, never caller metadata."""
        if (
            isinstance(pid, bool)
            or not isinstance(pid, int)
            or pid <= 0
            or isinstance(create_time, bool)
            or not isinstance(create_time, (int, float))
            or create_time <= 0
        ):
            raise ValueError("invalid process identity")
        async with self._session() as session:
            await self.service._lock(session)
            row = await session.get(ResourceRequest, request_id)
            if row is None:
                raise KeyError(request_id)
            if row.state not in ("held", "confirming") or resource_id not in [
                n["resource_id"] for n in row.needs
            ]:
                raise ValueError("resource is not held")
            evidence = dict(row.evidence or {})
            resources = dict(evidence.get("resources", {}))
            entry = dict(resources.get(resource_id, {}))
            processes = list(entry.get("processes", []))
            identity = {"pid": pid, "create_time": create_time}
            if identity not in processes:
                processes.append(identity)
            entry["processes"] = processes
            resources[resource_id] = entry
            evidence["resources"] = resources
            row.evidence = evidence
            session.add(
                ResourceEvent(
                    request_id=request_id,
                    event="execution_observed",
                    data={"resource_id": resource_id, "process": identity},
                )
            )
            await session.commit()

    async def spawn_owned_process(self, request_id, resource_id, argv, **kwargs):
        """Start an OS-owned tree and persist its identity before it can run."""
        from .process_tree import spawn_owned

        async def record(identity, private_key=None):
            from .process_tree import observe_job

            if observe_job(identity) is not False:
                raise ValueError("owned tree could not be verified while active")
            async with self._session() as session:
                await self.service._lock(session)
                row = await session.get(ResourceRequest, request_id)
                if (row is None or row.state != "held" or resource_id not in
                        [need["resource_id"] for need in row.needs]):
                    raise ValueError("resource is not held")
                evidence = dict(row.evidence or {})
                resources = dict(evidence.get("resources", {}))
                entry = dict(resources.get(resource_id, {}))
                entry["owned_jobs"] = [*entry.get("owned_jobs", []), identity]
                resources[resource_id] = entry
                evidence["resources"] = resources
                row.evidence = evidence
                session.add(ResourceEvent(request_id=request_id, event="owned_tree_started",
                                          data={"resource_id": resource_id, "identity": identity}))
                if private_key is not None:
                    session.add(ResourceEvent(request_id=request_id, event="owned_tree_private",
                                              data={"identity": identity, "key": private_key}))
                await session.commit()

        record._record_private = record
        return await spawn_owned(argv, record=record, **kwargs)

    async def record_command_not_started(self, request_id, owner, resource_id):
        """Record a completed dispatch which never attempted a process spawn."""
        async with self._session() as session:
            await self.service._lock(session)
            row = await session.get(ResourceRequest, request_id)
            if (row is None or row.owner != owner or row.state != "held"
                    or resource_id not in [need["resource_id"] for need in row.needs]):
                raise ValueError("resource is not held by actor")
            evidence = dict(row.evidence or {})
            resources = dict(evidence.get("resources", {}))
            entry = dict(resources.get(resource_id, {}))
            if entry.get("owned_jobs") or entry.get("processes"):
                raise ValueError("execution already recorded")
            entry["command_not_started"] = True
            resources[resource_id] = entry
            evidence["resources"] = resources
            row.evidence = evidence
            session.add(ResourceEvent(request_id=request_id, event="command_not_started",
                                      data={"resource_id": resource_id, "owner": owner}))
            await session.commit()

    async def _command_not_started(self, request, need, entry):
        if (entry.get("command_not_started") is not True
                or entry.get("owned_jobs") or entry.get("processes")
                or (request.get("evidence") or {}).get("operations", {}).get(need["resource_id"])):
            return False
        async with self._session() as session:
            events = (await session.scalars(select(ResourceEvent).where(
                ResourceEvent.request_id == request["id"],
                ResourceEvent.event == "command_not_started",
            ))).all()
        return any(e.data == {"resource_id": need["resource_id"],
                              "owner": request["owner"]} for e in events)

    async def _owned_tree_probe(self, request, need, tracked):
        """Require the server's acquisition record for this hold and resource."""
        identities = tracked.get("owned_jobs")
        if not isinstance(identities, list) or not identities:
            return None
        async with self._session() as session:
            events = (await session.scalars(select(ResourceEvent).where(
                ResourceEvent.request_id == request["id"],
                ResourceEvent.event == "owned_tree_started",
            ))).all()
            registered = [event.data.get("identity") for event in events
                          if isinstance(event.data, dict)
                          and event.data.get("resource_id") == need["resource_id"]]
        if any(identity not in registered for identity in identities):
            return None
        results = []
        for identity in identities:
            if identity.get('version') != 2 or identity.get('kind') != 'linux-subreaper':
                results.append(owned_tree_status({'owned_jobs': [identity]}))
                continue
            results.append(await self._linux_tree_result(identity, request['id']))
        if any(result is False for result in results):
            return False
        return True if all(result is True for result in results) else None

    async def _linux_tree_result(self, identity, request_id):
        """Read private evidence across IPCs and durably cache before cleanup."""
        from . import _linux_process_tree as linux_tree
        try:
            if identity.get('boot') != linux_tree._scope():
                return None
        except OSError:
            return None
        async with self._session() as session:
            events = (await session.scalars(select(ResourceEvent).where(
                ResourceEvent.request_id == request_id,
                ResourceEvent.event.in_(['owned_tree_private', 'owned_tree_completed']),
            ))).all()
            matching = [e for e in events if isinstance(e.data, dict)
                        and e.data.get('identity') == identity]
            if any(e.event == 'owned_tree_completed' for e in matching):
                return True
            private = [e for e in matching if e.event == 'owned_tree_private']
        if len(private) != 1:
            return None
        result = linux_tree.observe(identity, private[0].data.get('key'))
        if result is True:
            async with self._session() as session:
                await self.service._lock(session)
                session.add(ResourceEvent(request_id=private[0].request_id, event='owned_tree_completed',
                                          data={'identity': identity}))
                await session.commit()
            linux_tree.cleanup(identity)
        return result

    async def finish_process_tracking(self, request_id, resource_id):
        """Called by a trusted supervisor after it has reaped the whole process tree."""
        async with self._session() as session:
            await self.service._lock(session)
            row = await session.get(ResourceRequest, request_id)
            if row is None:
                raise KeyError(request_id)
            evidence = dict(row.evidence or {})
            resources = dict(evidence.get("resources", {}))
            entry = dict(resources.get(resource_id, {}))
            if row.state not in ("held", "confirming") or not entry.get("processes"):
                raise ValueError("no tracked execution")
            entry["tree_reaped"] = True
            resources[resource_id] = entry
            evidence["resources"] = resources
            row.evidence = evidence
            session.add(
                ResourceEvent(
                    request_id=request_id,
                    event="process_tree_reaped",
                    data={"resource_id": resource_id},
                )
            )
            await session.commit()

    async def _evidence_probe(self, request, need):
        evidence = request.get("evidence") or {}
        tracked = evidence.get("resources", {}).get(need["resource_id"], {})
        if await self._command_not_started(request, need, tracked):
            return True
        operation = evidence.get("operations", {}).get(need["resource_id"])
        if tracked.get("owned_jobs") and (not operation or operation.get("adapter") == "foreground_command"):
            return await self._owned_tree_probe(request, need, tracked)
        from .evidence import probe_operation
        resolver_need = ({**need, '_request_id': request['id']}
                         if operation and operation.get('adapter') in (
                             'embedding',
                             # edition:personal begin personal-ai
                             'muse',
                             # edition:personal end personal-ai
                             'pickle',
                             'cue',
                             # edition:personal begin personal-ai
                             'claude_duet',
                             'grok_bot',
                             # edition:personal end personal-ai
                         ) else need)
        return await probe_operation(self, request, resolver_need)

    async def _process_probe(self, request, need):
        if (request.get("evidence") or {}).get("operations", {}).get(need["resource_id"]):
            return await self._evidence_probe(request, need)
        entry = (
            (request.get("evidence") or {})
            .get("resources", {})
            .get(need["resource_id"], {})
        )
        if entry.get("owned_jobs"):
            return await self._owned_tree_probe(request, need, entry)
        if await self._command_not_started(request, need, entry):
            return True
        complete, processes = process_status(entry)
        for process in processes:
            if process not in entry.get("processes", []):
                await self.record_process(
                    request["id"],
                    need["resource_id"],
                    process["pid"],
                    process["create_time"],
                )
        return complete and entry.get("tree_reaped") is True

    async def _probe(self, request):
        challenge = (request.get("evidence") or {}).get("observer_challenge")
        if challenge and not challenge.get("identity"):
            # Fence attach in the database before performing OS checks without a lock.
            async with self._session() as session:
                await self.service._lock(session)
                row = await session.get(ResourceRequest, request["id"])
                evidence = dict(row.evidence or {})
                current = dict(evidence.get("observer_challenge") or {})
                if row.state != "confirming" or current != challenge or evidence.get("resources") or evidence.get("operations"):
                    return False
                try:
                    expired = datetime.fromisoformat(current["expires"]) <= datetime.utcnow()
                except (KeyError, TypeError, ValueError):
                    return False
                if not expired:
                    return False
                current["fenced"] = True
                evidence["observer_challenge"] = current
                row.evidence = evidence
                await session.commit()
            from .process_tree import abandoned_challenge
            if not await asyncio.to_thread(abandoned_challenge, current):
                return False
            async with self._session() as session:
                await self.service._lock(session)
                row = await session.get(ResourceRequest, request["id"])
                evidence = dict(row.evidence or {})
                if row.state != "confirming" or evidence.get("observer_challenge") != current or evidence.get("resources") or evidence.get("operations"):
                    return False
                await session.commit()
            return True
        async with self._session() as session:
            resources = {
                r.id: r for r in (await session.scalars(select(Resource))).all()
            }
        async with self._session() as session:
            row = await session.get(ResourceRequest, request["id"])
            policy = await self.service.policy_for(session, row)
        for need in request["needs"]:
            # Only the owning maintenance section may prove its own completion.
            if need.get("vm_maintenance") is True:
                return False
            resource = resources.get(need["resource_id"])
            probe = self.probes.get(resource.kind if resource else None)
            if probe is None:
                return False
            try:
                timeout = self.probe_timeout if self.probe_timeout is not None else policy["probe_timeout_seconds"].get(need["resource_id"], 5)
                async def invoke():
                    if inspect.iscoroutinefunction(probe):
                        return await probe(request, need)
                    result = await asyncio.to_thread(probe, request, need)
                    return await result if inspect.isawaitable(result) else result
                result = await asyncio.wait_for(invoke(), timeout)
                if result is not True:
                    return False
            except Exception:
                log.warning("Shared resource completion probe failed", exc_info=True)
                return False
        return True

    async def release(self, request_id, owner, *, reason="released", guard=None):
        return await self.service.release(
            request_id, owner, probe=self._probe, reason=reason,
            **({"guard": guard} if guard is not None else {}),
        )

    @asynccontextmanager
    async def section(
        self, request_id, owner, needs, *, metadata=None, ttl_seconds=None, release_guard=None,
    ):
        owner = owner or _owner.get()
        release_options = {"guard": release_guard} if release_guard is not None else {}

        async def drain_and_release(operation):
            async def cleanup():
                if operation is not None:
                    try:
                        await operation
                    except Exception:
                        log.exception("Shared resource operation failed during cancellation")
                await self.release(request_id, owner, reason="cancelled", **release_options)

            task = asyncio.create_task(cleanup())
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            try:
                task.result()
            except Exception:
                log.exception("Shared resource cancellation cleanup failed")

        acquisition = asyncio.create_task(self.service.acquire(
            request_id, owner, needs, metadata=metadata, ttl_seconds=ttl_seconds,
        ))
        try:
            request = await asyncio.shield(acquisition)
        except asyncio.CancelledError:
            await drain_and_release(acquisition)
            raise
        while request["state"] == "waiting":
            read = None
            try:
                await asyncio.sleep(self.poll_interval)
                # Let the read and its session close finish before a cancelled
                # waiter writes to the same ledger (notably on SQLite).
                read = asyncio.create_task(self.service.get(request_id))
                request = await asyncio.shield(read)
            except asyncio.CancelledError:
                await drain_and_release(read)
                raise
        if request["state"] != "held":
            if request["state"] == "cancelled" and request.get("end_reason") == "browser_lease_confirming":
                raise RuntimeError("browser_lease_confirming")
            raise RuntimeError(f"resource request is {request['state']}")
        async with self._session() as db:
            await self.service._lock(db)
            row = await db.get(ResourceRequest, request_id)
            if (row is None or row.owner != owner or row.state != "held"
                    or row.metadata_json != (metadata or {}) or row.needs != needs
                    or (row.expires_at is not None and row.expires_at <= datetime.utcnow())):
                raise RuntimeError("resource grant is no longer valid")
            evidence = dict(row.evidence or {})
            if evidence.get("body_claimed"):
                raise RuntimeError("resource operation already claimed")
            evidence["body_claimed"] = True
            row.evidence = evidence
            db.add(ResourceEvent(request_id=request_id, event="body_claimed"))
            await db.commit()

        async def pulse():
            while True:
                await asyncio.sleep(max(0.01, self.heartbeat_timeout / 3))
                try:
                    await self.service.heartbeat(request_id, owner)
                except (ValueError, KeyError):
                    return
                except Exception:
                    log.exception("Shared resource heartbeat failed")

        heartbeat = asyncio.create_task(pulse(), name="shared-resource-heartbeat")
        try:
            yield request
        finally:
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass
            await asyncio.shield(self.release(request_id, owner, **release_options))

    async def _has_active_job_attempt(self, session, row):
        import uuid
        from sqlalchemy.exc import SQLAlchemyError
        from src.memory.models import AgentRun

        meta = row.metadata_json if isinstance(row.metadata_json, dict) else {}
        attempt_uuid = None
        if meta.get("attempt_id"):
            try:
                attempt_uuid = uuid.UUID(str(meta["attempt_id"]))
            except (ValueError, TypeError):
                attempt_uuid = None
        if attempt_uuid is None:
            return False
        try:
            async with session.begin_nested():
                if attempt_uuid is not None:
                    active_run = await session.scalar(
                        select(AgentRun.id)
                        .where(
                            AgentRun.id == attempt_uuid,
                            AgentRun.status.in_(("queued", "running")),
                        )
                        .limit(1)
                    )
                    if active_run is not None:
                        return True
        except SQLAlchemyError:
            return False
        return False

    async def _attempt_has_ended(self, session, row):
        import uuid
        from sqlalchemy.exc import SQLAlchemyError
        from src.memory.models import AgentRun

        meta = row.metadata_json if isinstance(row.metadata_json, dict) else {}
        try:
            attempt_id = uuid.UUID(str(meta["attempt_id"]))
        except (KeyError, ValueError, TypeError):
            return False
        try:
            async with session.begin_nested():
                status = await session.scalar(select(AgentRun.status).where(AgentRun.id == attempt_id))
        except SQLAlchemyError:
            return False
        return status is not None and status not in ("queued", "running")

    async def _reclaim_stale_confirming(self, request_id, *, legacy_browser=None):
        from . import boundary
        if request_id in boundary._inflight:
            return None
        async with AsyncExitStack() as barrier, self._session() as session:
            await self.service._lock(session)
            row = await session.get(ResourceRequest, request_id, with_for_update=True)
            if row is None or row.state != "confirming":
                return None
            if request_id in boundary._inflight:
                return None
            if row.end_reason == "force_released" and (row.metadata_json or {}).get("job_id"):
                # A timeout cannot prove the underlying operation has ended.
                return None
            current_time = now()
            policy = await self.service.policy_for(session, row)
            reclaim_reason = confirming_reclaim_reason(
                row,
                policy,
                current_time,
                confirming_timeout_seconds=self.confirming_timeout_seconds,
            )
            if reclaim_reason is None:
                return None
            evidence = row.evidence or {}
            # Losing the observer or the worker heartbeat is not exit evidence.
            if row.id.startswith("ext:") or evidence.get("observer_challenge"):
                return None
            kinds = {need["resource_id"].partition(":")[0] for need in row.needs}
            if kinds & {"ram", "desktop"}:
                return None
            if legacy_browser is not None or "browser" in kinds:
                from .browser import confirm_stopped_browser
                if not await confirm_stopped_browser(session, row, legacy=legacy_browser, barrier=barrier):
                    return None
                if legacy_browser is None and request_id in boundary._inflight:
                    return None
                reclaim_reason = "browser_worker_stopped" if legacy_browser is None else "browser_profiles_quiescent"
            operations = evidence.get("operations", {})
            attempt_ended = None
            for entry in operations.values():
                if entry.get("kind") in {"vm", "device", "conversation"} and not entry.get("finished"):
                    # edition:personal begin personal-ai
                    if entry.get("kind") == "conversation" and entry.get("adapter") in {
                        "muse",
                        "cue",
                        "grok_bot",
                    }:
                        # A turn of an ended attempt has no consumer. Turns are
                        # correlated by their own marker, and Cue refuses a
                        # new send while its task is still running (check_ready).
                        # Keeping the hold would queue every later turn forever.
                        if attempt_ended is None:
                            attempt_ended = await self._attempt_has_ended(session, row)
                        if attempt_ended:
                            continue
                    # edition:personal end personal-ai
                    # A silent remote worker may still be executing after the local timeout.
                    return None
                if (entry.get("kind"), entry.get("adapter")) != ("gpu", "embedding"):
                    continue
                identity = entry.get("identity") or {}
                record = getattr(self, "_embedding_ipc_futures", {}).get(identity.get("generation"))
                if record is not None and record[0] is not None and not record[0].done():
                    return None
                # Expiring a reservation cannot stop an IPC. Explicit worker
                # or owner identities require the adapter's completion proof.
                # Requests made before owner identities were persisted still
                # use the existing expiry path if there is no worker binding.
                if entry.get("worker") or identity.get("owner_process"):
                    return None
            if "browser" not in kinds and await self._has_active_job_attempt(session, row):
                return None
            previous_reason = row.end_reason
            row.state = "released"
            row.released_at = current_time
            row.end_reason = reclaim_reason
            row.evidence = {
                **(row.evidence or {}),
                "reclaimed": reclaim_reason,
                **({"previous_end_reason": previous_reason} if previous_reason else {}),
            }
            session.add(
                ResourceEvent(
                    request_id=row.id,
                    event="released",
                    data={
                        "reason": reclaim_reason,
                        **({"previous_end_reason": previous_reason} if previous_reason else {}),
                    },
                )
            )
            await session.flush()
            await self.service._schedule(session)
            result = self.service._view(row)
            await session.commit()
        log.warning(
            "Reclaimed stale confirming resource request %s (%s; previous=%s)",
            request_id,
            reclaim_reason,
            previous_reason,
        )
        return result

    async def reconcile(self):
        from .boundary import _inflight

        async with self._session() as session:
            await self.service._lock(session)
            rows = (
                await session.scalars(
                    select(ResourceRequest).where(
                        ResourceRequest.state.in_(["waiting", "held", "confirming"])
                    )
                )
            ).all()
            await self.service._schedule(session)
            current = now()
            candidates = []
            for r in rows:
                reason = None
                policy = None
                if r.state == "confirming":
                    reason = r.end_reason or "reconciled"
                elif r.state == "held":
                    policy = await self.service.policy_for(session, r)
                    reason = expiration_reason(r, policy, current)
                    if not reason and len(r.needs) == 1:
                        entry = ((r.evidence or {}).get("operations") or {}).get(r.needs[0]["resource_id"]) or {}
                        if ((entry.get("kind"), entry.get("adapter")) == ("gpu", "embedding")
                                and entry.get("finished") is True):
                            # A stop between the durable acknowledgement and
                            # release should not have to wait for a lease timeout.
                            if r.id not in _inflight:
                                reason = "embedding_completion_recovered"
                if reason:
                    candidates.append((r.id, r.owner, reason))
            await session.commit()
        for request_id, owner, reason in candidates:
            request = await self.service.get(request_id)
            keys = [n["resource_id"] for n in request["needs"]]
            current = asyncio.get_running_loop().time()
            if request["state"] == "confirming" and any(
                self._retry.get((request_id, key), (0, 0))[0] > current for key in keys
            ):
                continue
            result = await self.release(request_id, owner, reason=reason)
            if result["state"] == "confirming":
                reclaimed = await self._reclaim_stale_confirming(request_id)
                if reclaimed is not None:
                    result = reclaimed
            if result["state"] == "confirming":
                for key in keys:
                    _, count = self._retry.get((request_id, key), (0, 0))
                    count += 1
                    self._retry[(request_id, key)] = (
                        current + min(60, 2 ** min(count, 6)),
                        count,
                    )
                    if count <= 3:
                        log.warning(
                            "Resource request %s remains unconfirmed for %s (attempt %s)",
                            request_id,
                            key,
                            count,
                        )
            else:
                for key in keys:
                    self._retry.pop((request_id, key), None)

    async def _run(self):
        while True:
            try:
                await self.reconcile()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Shared resource reconciliation failed")
            await asyncio.sleep(self.poll_interval)

    async def start(self):
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(
                self._run(), name="shared-resource-reconcile"
            )

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
