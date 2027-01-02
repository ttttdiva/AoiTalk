"""Authenticated external access to the shared resource ledger."""

import asyncio
import hashlib
import re
import time
from datetime import datetime
from uuid import UUID

from src.api.operations import Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal
from sqlalchemy import select

from src.api.router_helpers import cookie_auth_dependency
from src.memory.models.shared_resources import Resource, ResourceEvent, ResourceRequest
from src.services.shared_resources import can_confirm_external, now

MAX_TTL = 300
MAX_HOLD = 3600


class Need(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resource_id: str = Field(min_length=1, max_length=200)
    slots: float = Field(default=1, ge=0, allow_inf_nan=False)
    vram_mb: float = Field(default=0, ge=0, allow_inf_nan=False)


class Acquire(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: str = Field(min_length=1, max_length=128)
    resource_id: str | None = Field(default=None, min_length=1, max_length=200)
    needs: list[Need] | None = Field(default=None, min_length=1)
    span: Literal["session", "span"] = "session"
    slots: float = Field(default=1, ge=0, allow_inf_nan=False)
    vram_mb: float = Field(default=0, ge=0, allow_inf_nan=False)
    ttl_seconds: int = Field(gt=0, le=MAX_TTL, strict=True)
    wait_seconds: float = Field(default=0, ge=0, le=60, allow_inf_nan=False)
    client_label: str | None = Field(
        default=None, min_length=1, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$"
    )
    task_label: str | None = Field(
        default=None, min_length=1, max_length=160, pattern=r"^[^\x00-\x1f\x7f]+$"
    )

    @model_validator(mode="after")
    def validate_selection(self):
        if (self.resource_id is None) == (self.needs is None):
            raise ValueError("specify resource_id or needs")
        if self.needs is not None and (self.slots != 1 or self.vram_mb != 0):
            raise ValueError("use slots and vram_mb inside needs")
        if self.resource_id is not None and self.slots == 0 and self.vram_mb == 0:
            raise ValueError("empty need")
        if self.needs is not None and any(
            n.slots == 0 and n.vram_mb == 0 for n in self.needs
        ):
            raise ValueError("empty need")
        return self


class ExternalResourceNeed(BaseModel):
    resource_id: str
    slots: float = 0
    vram_mb: float = 0


class ExternalResourceRequest(BaseModel):
    id: str
    needs: list[ExternalResourceNeed]
    state: str
    requested_at: datetime
    acquired_at: datetime | None
    expires_at: datetime | None
    released_at: datetime | None


class Renew(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ttl_seconds: int = Field(gt=0, le=MAX_TTL, strict=True)


class ObserverAttach(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nonce: str = Field(min_length=1, max_length=128)
    pid: int = Field(gt=0, strict=True)
    create_time: float = Field(gt=0, allow_inf_nan=False, strict=True)


class Force(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=256)
    confirmed_finished: bool = Field(default=False, strict=True)


class LegacyBrowserReconcile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: UUID
    call_id: str = Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9_.:-]+$")


class LegacyBrowserReleased(ExternalResourceRequest):
    end_reason: Literal["browser_profiles_quiescent"]


class ResourcePause(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    paused: bool


class ResourcePriority(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    priority: int = Field(ge=-100, le=100)


class ResourceChange(BaseModel):
    ok: bool


def _id(owner, operation):
    return "ext:" + hashlib.sha256((owner + "\0" + operation).encode()).hexdigest()


def _public(row):
    return {
        k: row[k]
        for k in (
            "id",
            "needs",
            "state",
            "requested_at",
            "acquired_at",
            "expires_at",
            "released_at",
        )
    }


def register_shared_resource_mutation_routes(app, server):
    auth = cookie_auth_dependency(server._enforce_cookie_auth)

    async def owner(request: Request, _: None = Depends(auth)):
        user = await server._get_user_info_from_request(request)
        uid = str((user or {}).get("id") or "")
        if not uid:
            raise HTTPException(401, "Authentication required")
        return "user:" + uid

    def runtime():
        return server.get_shared_resource_runtime()

    async def change(resource_id, principal, request, *, request_id=None, update=None):
        admin = await server._is_admin_user(request)
        if update is not None and not admin:
            raise HTTPException(403, "Admin only")
        ledger = runtime()
        async with ledger._session() as session:
            await ledger.service._lock(session)
            resource = await session.get(Resource, resource_id, with_for_update=True)
            if not resource or resource.kind in ("conversation", "workspace"):
                raise HTTPException(404, "Resource not found")
            data = {"actor": principal, "resource_id": resource_id}
            if isinstance(update, ResourcePause):
                resource.details = {**(resource.details or {}), "paused": update.paused}
                event = "pause"
                data["paused"] = update.paused
            else:
                row = await session.get(ResourceRequest, request_id, with_for_update=True)
                if (not row or (not admin and row.owner != principal)
                        or not any(n["resource_id"] == resource_id for n in row.needs)):
                    raise HTTPException(404, "Request not found")
                # A stale click must never withdraw a concurrently granted hold.
                if row.state != "waiting":
                    raise HTTPException(409, "Request is no longer waiting")
                if isinstance(update, ResourcePriority):
                    event = "priority"
                    data["priority"] = update.priority
                else:
                    row.state, row.released_at, row.end_reason = "cancelled", now(), "cancelled"
                    event = "cancelled"
                    data["reason"] = "cancelled"
            session.add(ResourceEvent(request_id=request_id or resource_id, event=event, data=data))
            await session.flush()
            await ledger.service._schedule(session)
            await session.commit()
        return {"ok": True}

    @app.post("/api/resources/{resource_id}/pause", response_model=ResourceChange)
    async def pause_resource(resource_id: str, body: ResourcePause, request: Request,
                             principal: str = Depends(owner)):
        return await change(resource_id, principal, request, update=body)

    @app.post("/api/resources/{resource_id}/queue/{request_id}/priority", response_model=ResourceChange)
    async def prioritize_resource(resource_id: str, request_id: str, body: ResourcePriority,
                                  request: Request, principal: str = Depends(owner)):
        return await change(resource_id, principal, request, request_id=request_id, update=body)

    @app.post("/api/resources/{resource_id}/queue/{request_id}/cancel", response_model=ResourceChange)
    async def cancel_resource_wait(resource_id: str, request_id: str, request: Request,
                                   principal: str = Depends(owner)):
        return await change(resource_id, principal, request, request_id=request_id)

    async def own(hold_id, principal, resource_id=None):
        try:
            row = await runtime().service.get(hold_id)
        except KeyError:
            raise HTTPException(404, "Request not found")
        if row["owner"] != principal or (
            resource_id
            and not any(n["resource_id"] == resource_id for n in row["needs"])
        ):
            raise HTTPException(404, "Request not found")
        return row

    @app.get("/api/resources/external")
    async def list_resources(principal: str = Depends(owner)):
        async with runtime()._session() as session:
            rows = (await session.scalars(select(Resource).where(Resource.kind.notin_(("conversation", "workspace"))).order_by(Resource.id))).all()
            return [
                {"id": r.id, "name": r.name, "kind": r.kind, "mode": r.mode}
                for r in rows
            ]

    @app.post(
        "/api/resources/external/acquire",
        response_model=ExternalResourceRequest,
        response_model_exclude_unset=True,
    )
    async def acquire(
        body: Acquire, response: Response, principal: str = Depends(owner)
    ):
        rid = _id(principal, body.operation_id)
        try:
            row = await runtime().service.acquire(
                rid,
                principal,
                (
                    [need.model_dump() for need in body.needs]
                    if body.needs is not None
                    else [
                        {
                            "resource_id": body.resource_id,
                            "slots": body.slots,
                            "vram_mb": body.vram_mb,
                        }
                    ]
                ),
                metadata={
                    "span": body.span,
                    "max_hold_seconds": MAX_HOLD,
                    **(
                        {"client_label": body.client_label} if body.client_label else {}
                    ),
                    **({"task_label": body.task_label} if body.task_label else {}),
                },
                ttl_seconds=body.ttl_seconds,
            )
        except KeyError:
            raise HTTPException(404, "Resource not found")
        except ValueError:
            raise HTTPException(409, "Invalid request or operation ID conflict")
        deadline = time.monotonic() + body.wait_seconds
        while row["state"] == "waiting" and time.monotonic() < deadline:
            await asyncio.sleep(min(0.2, max(0, deadline - time.monotonic())))
            row = await runtime().service.get(rid)
        if row["state"] == "waiting":
            response.status_code = 202
        return _public(row)

    @app.get(
        "/api/resources/external/holds/{hold_id}",
        response_model=ExternalResourceRequest,
        response_model_exclude_unset=True,
    )
    async def status(hold_id: str, principal: str = Depends(owner)):
        return _public(await own(hold_id, principal))

    @app.post("/api/resources/external/holds/{hold_id}/observer-challenge")
    async def observer_challenge(
        hold_id: str, request: Request, principal: str = Depends(owner)
    ):
        from src.services.shared_resources import observer
        import psutil

        try:
            return await observer.challenge(runtime(), hold_id, principal, request)
        except KeyError:
            raise HTTPException(404, "Request not found")
        except (ValueError, OSError, psutil.Error):
            raise HTTPException(409, "Observer challenge unavailable")

    @app.post("/api/resources/external/holds/{hold_id}/observer-attach")
    async def observer_attach(
        hold_id: str,
        body: ObserverAttach,
        request: Request,
        principal: str = Depends(owner),
    ):
        from src.services.shared_resources import observer
        import psutil

        try:
            return await observer.attach(
                runtime(),
                hold_id,
                principal,
                request,
                body.nonce,
                body.pid,
                body.create_time,
            )
        except KeyError:
            raise HTTPException(404, "Request not found")
        except (ValueError, OSError, psutil.Error):
            raise HTTPException(409, "Observer attachment rejected")

    @app.post(
        "/api/resources/external/holds/{hold_id}/renew",
        response_model=ExternalResourceRequest,
        response_model_exclude_unset=True,
    )
    async def renew(hold_id: str, body: Renew, principal: str = Depends(owner)):

        existing = await own(hold_id, principal)
        if existing["expires_at"] is None:
            raise HTTPException(409, "Request cannot be renewed")
        try:
            result = await runtime().service.heartbeat(hold_id, principal, ttl_seconds=body.ttl_seconds)
        except (ValueError, KeyError):
            raise HTTPException(409, "Request cannot be renewed")
        return _public(result)

    @app.post(
        "/api/resources/external/holds/{hold_id}/release",
        response_model=ExternalResourceRequest,
        response_model_exclude_unset=True,
    )
    async def release(
        hold_id: str, response: Response, principal: str = Depends(owner)
    ):
        await own(hold_id, principal)
        row = await runtime().release(hold_id, principal)
        if row["state"] == "confirming":
            response.status_code = 202
        return _public(row)

    @app.post(
        "/api/resources/browser:local/holds/{hold_id}/reconcile-legacy-browser",
        response_model=LegacyBrowserReleased,
    )
    async def reconcile_legacy_browser(
        hold_id: str,
        body: LegacyBrowserReconcile,
        request: Request,
        principal: str = Depends(owner),
    ):
        # Only the authenticated owning administrator may ask. The live
        # runtime itself verifies the prior call, exact terminal run, profile
        # barrier and browser process quiescence; the client supplies no proof.
        if not await server._is_admin_user(request):
            raise HTTPException(403, "Admin only")
        if not re.fullmatch(r"internal:[0-9a-f]{64}", hold_id) or not body.run_id.int:
            raise HTTPException(422, "Invalid legacy browser identity")
        try:
            principal_id = UUID(principal.removeprefix("user:"))
            if principal != f"user:{principal_id}" or not principal_id.int:
                raise ValueError("invalid owner")
        except ValueError:
            raise HTTPException(403, "Valid owning administrator required") from None
        from src.services.shared_resources.browser import LegacyBrowserRequest

        result = await LegacyBrowserRequest(hold_id, principal_id, body.run_id, body.call_id).reconcile(runtime())
        if (not result or result.get("id") != hold_id or result.get("state") != "released"
                or result.get("end_reason") != "browser_profiles_quiescent"):
            raise HTTPException(409, "Legacy browser termination could not be established")
        return {**_public(result), "end_reason": result["end_reason"]}

    @app.post(
        "/api/resources/{resource_id}/holds/{hold_id}/force-release",
        response_model=ExternalResourceRequest,
        response_model_exclude_unset=True,
    )
    async def force_release(
        resource_id: str,
        hold_id: str,
        body: Force,
        request: Request,
        response: Response,
        principal: str = Depends(owner),
    ):
        if not await server._is_admin_user(request):
            raise HTTPException(403, "Admin only")

        if not body.operation_id.strip() or not body.reason.strip():
            raise HTTPException(422, "Operation ID and reason are required")
        service = runtime().service
        op = _id(principal, "force:" + body.operation_id)
        async with runtime()._session() as session:
            from src.memory.models.shared_resources import ResourceRequest

            await service._lock(session)
            row = await session.get(ResourceRequest, hold_id, with_for_update=True, populate_existing=True)
            if row is None or not any(
                n["resource_id"] == resource_id for n in row.needs
            ):
                raise HTTPException(404, "Request not found")
            event = await session.scalar(
                select(ResourceEvent).where(
                    ResourceEvent.request_id == op, ResourceEvent.event == "admin_force"
                )
            )
            data = {
                "hold_id": hold_id,
                "resource_id": resource_id,
                "reason": body.reason,
            }
            if body.confirmed_finished:
                data.update(confirmed_finished=True, actor=principal)
            if event and event.data != data:
                raise HTTPException(409, "Operation ID conflict")
            if body.confirmed_finished:
                if not event:
                    if not can_confirm_external(row):
                        raise HTTPException(409, "Manual confirmation not available")
                    # The operator verified the entire atomic request. Persist
                    # the signed-in actor, reason and release in the same lock
                    # as the evidence check so an observer cannot race it.
                    session.add(ResourceEvent(request_id=op, event="admin_force", data=data))
                    row.evidence = {"confirmed": True, "manual_confirmation": op}
                    row.state, row.released_at, row.end_reason = "released", now(), "force_released"
                    session.add(ResourceEvent(
                        request_id=hold_id, event="released",
                        data={"reason": row.end_reason, "manual_confirmation": op},
                    ))
                    await session.flush()
                    await service._schedule(session)
                status = _public(service._view(row))
                await session.commit()
                return status
            if not event:
                session.add(
                    ResourceEvent(request_id=op, event="admin_force", data=data)
                )
            target_owner = row.owner
            await session.commit()
        result = await runtime().release(hold_id, target_owner, reason="force_released")
        if result["state"] == "confirming":
            response.status_code = 202
        return _public(result)
