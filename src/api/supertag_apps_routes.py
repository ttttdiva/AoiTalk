"""Fixed Supertag application catalogue and permitted record discovery."""
import os
import re
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pathlib import Path
from src.api.operations import Operations, Depends, Query
from .uploads import upload_source
from ..services.upload_staging import workspace_upload_directory, album_upload_directory
from ..services.docs_media_storage import is_docs_media
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import and_, or_, select
from starlette.concurrency import run_in_threadpool

from ..features import Features
# edition:personal begin media
from ..llm.runtime_tool_registry import _spotify_integration_enabled
# edition:personal end media
from ..memory.models import (
    DocsLibrary, KnowledgeField, KnowledgeFieldValue, KnowledgeNode, KnowledgeNodeSupertag, KnowledgeSupertag,
)
from ..services.docs_acl import can_read_node, docs_node_renderable_predicate, docs_readable_node_predicate
from ..services.outbound_privacy_service import reset_privacy_policy_context, set_privacy_policy_context
# edition:personal begin personal
from ..services import docs_ledger_service as ledger_service
from ..services import docs_ledger_sources as ledger_sources
# edition:personal end personal


class SupertagAppSummary(BaseModel):
    id: Literal[
        "photo",
        # edition:personal begin media
        "music",
        # edition:personal end media
        "contact",
        # edition:personal begin personal
        "ledger",
        # edition:personal end personal
    ]
    name: str


class SupertagAppCatalog(BaseModel):
    apps: list[SupertagAppSummary]


class SupertagAppRecord(BaseModel):
    id: UUID
    title: str
    description: str
    project_id: UUID | None
    system_key: str


class SupertagAppRecordList(BaseModel):
    items: list[SupertagAppRecord]


# edition:personal begin media
class MusicSearchResult(BaseModel):
    id: str
    type: Literal["track", "playlist"]
    name: str
    artists: list[str]
    external_url: str


class MusicSearchResultList(BaseModel):
    items: list[MusicSearchResult]


class MusicLibraryItem(MusicSearchResult):
    node_id: UUID


class MusicLibrary(BaseModel):
    items: list[MusicLibraryItem]
# edition:personal end media


class ContactAppDetail(BaseModel):
    contact: SupertagAppRecord
    accounts: list[SupertagAppRecord]
    interactions: list[SupertagAppRecord]
    # edition:personal begin integrations
    media_url: str
    # edition:personal end integrations


# edition:personal begin media
class MusicStatus(BaseModel):
    available: bool
    reason: Literal["ready", "disabled", "unconfigured"]
# edition:personal end media

# edition:personal begin personal
class LedgerReceipt(BaseModel):
    id: str
    file_name: str
    mime_type: str
    url: str


class LedgerEntry(BaseModel):
    id: str
    title: str
    date: str
    amount: int
    kind: Literal["支出", "収入"]
    category: str
    merchant: str
    payment_method: str
    memo: str
    related_node_id: str | None = None
    related_node_title: str | None = None
    dedupe_key: str | None = None
    receipts: list[LedgerReceipt] = []
    created_at: str | None = None
    updated_at: str | None = None


class LedgerEntryList(BaseModel):
    items: list[LedgerEntry]


class LedgerPreferences(BaseModel):
    accent_color: str


class LedgerEntryCreateRequest(BaseModel):
    title: str
    amount: int
    date: str | None = None
    kind: Literal["支出", "収入"] = "支出"
    category: str = "食費"
    merchant: str = ""
    payment_method: str = ""
    memo: str = ""
    related_node_id: UUID | None = None
    dedupe_key: str | None = None


class LedgerEntryUpdateRequest(BaseModel):
    title: str | None = None
    amount: int | None = None
    date: str | None = None
    kind: Literal["支出", "収入"] | None = None
    category: str | None = None
    merchant: str | None = None
    payment_method: str | None = None
    memo: str | None = None
    related_node_id: UUID | None = None
    clear_related_node: bool = False


class LedgerEntryMutationResult(BaseModel):
    entry: LedgerEntry
    created: bool = True


class LedgerEntryDeleteResult(BaseModel):
    deleted: bool
    id: str


class LedgerBudget(BaseModel):
    id: str
    month: str
    category: str
    amount: int
    is_default: bool = False


class LedgerBudgetList(BaseModel):
    items: list[LedgerBudget]


class LedgerBudgetUpsertRequest(BaseModel):
    category: str
    amount: int
    month: str | None = None


class LedgerCategorySummary(BaseModel):
    category: str
    amount: int
    count: int
    share_pct: float
    budget: int | None = None
    remaining: int | None = None
    utilization_pct: float | None = None


class LedgerDailyPoint(BaseModel):
    date: str
    expense: int
    income: int
    count: int
    level: int


class LedgerMonthlyTrendPoint(BaseModel):
    month: str
    income: int
    expense: int
    balance: int


class LedgerSummary(BaseModel):
    month: str
    prev_month: str
    income: int
    expense: int
    balance: int
    count: int
    prev_income: int
    prev_expense: int
    prev_balance: int
    expense_diff: int
    expense_diff_pct: float | None = None
    overall_budget: int | None = None
    overall_remaining: int | None = None
    categories: list[LedgerCategorySummary]
    daily: list[LedgerDailyPoint]
    monthly_trend: list[LedgerMonthlyTrendPoint]
    budgets: list[LedgerBudget]
    accent_color: str
    supertag_id: str | None = None


class LedgerDashboardEntry(LedgerEntry):
    """統計と表が共有する明細。``ledger`` 以外の出どころは原本の種類を表す。"""

    origin: Literal["ledger", "purchase", "receipt", "statement"]
    date_precision: Literal["日", "月"] = "日"
    item_type: str = ""


class LedgerSourceRecord(BaseModel):
    id: str
    kind: Literal["purchase", "receipt"]
    state: Literal["linked", "new", "missing", "duplicate", "removed"]
    title: str
    amount: int | None = None
    raw_amount: str = ""
    date: str | None = None
    date_precision: Literal["日", "月"] = "日"
    group: str = ""
    item_type: str = ""
    quantity: int = 1
    merchant: str = ""
    category: str
    payment_method: str = ""
    missing: list[str] = []
    entry_id: str | None = None
    duplicate_of: str | None = None


class LedgerRecurringCost(BaseModel):
    id: str
    kind: Literal["recurring", "contract"]
    name: str
    group: str
    monthly: float | None = None
    contract: str = ""
    condition: str = ""
    next_on: str | None = None
    payment_method: str = ""
    status: Literal["利用中", "解約済み"]
    updated_at: str | None = None


class LedgerRecurringChange(BaseModel):
    name: str | None = None
    group: str | None = None
    monthly: float | None = None
    contract: str | None = None
    condition: str | None = None
    next_on: str | None = None
    payment_method: str | None = None
    status: Literal["利用中", "解約済み"] | None = None


class LedgerDashboardBudget(BaseModel):
    id: str
    month: str
    category: str
    amount: int


class LedgerDashboard(BaseModel):
    today: str
    entries: list[LedgerDashboardEntry]
    sources: list[LedgerSourceRecord]
    recurring: list[LedgerRecurringCost]
    budgets: list[LedgerDashboardBudget]


class LedgerSyncResult(BaseModel):
    created: int
    linked: int
    duplicate: int
    missing: int
    removed: int


class LedgerDailySummary(BaseModel):
    date: str
    expense: int
    income: int
    balance: int
    count: int
    entries: list[LedgerEntry]
# edition:personal end personal



_APPS = (
    {"id": "photo", "name": "Photo"},
    # edition:personal begin media
    {"id": "music", "name": "Music"},
    # edition:personal end media
    {"id": "contact", "name": "Contact"},
    # edition:personal begin personal
    {"id": "ledger", "name": "家計簿"},
    # edition:personal end personal
)


# edition:personal begin media
def _spotify_library_link(value: object) -> tuple[str, str] | None:
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value.strip())
    except ValueError:
        return None
    if url.scheme != "https" or url.netloc != "open.spotify.com" or url.fragment:
        return None
    match = re.fullmatch(r"/(track|playlist)/([A-Za-z0-9]{22})/?", url.path)
    return (match.group(1), match.group(2)) if match else None
# edition:personal end media


def _contact_record(node: KnowledgeNode, system_key: str) -> SupertagAppRecord:
    return SupertagAppRecord(
        id=node.id, title=node.title, description=node.description,
        project_id=node.project_id, system_key=system_key,
    )


def create_supertag_apps_router(
    get_db_manager, get_current_user, require_auth_dependency, docs_service,
    resolve_project_ref, resolve_read_workspace, config=None,
):
    router = Operations()

    @router.get("/supertag-apps", response_model=SupertagAppCatalog, operation_id="docs_supertag_apps_list")
    async def list_supertag_apps(_auth=Depends(require_auth_dependency)):
        return {"apps": _APPS}

    # edition:personal begin media
    @router.get("/supertag-apps/music/status", response_model=MusicStatus, operation_id="docs_supertag_music_status")
    async def music_status(request: Request, _auth=Depends(require_auth_dependency)):
        await get_current_user(request)
        if not Features.entertainment() or not _spotify_integration_enabled(config):
            return {"available": False, "reason": "disabled"}
        if not os.getenv("SPOTIFY_CLIENT_ID") or not os.getenv("SPOTIFY_CLIENT_SECRET"):
            return {"available": False, "reason": "unconfigured"}
        return {"available": True, "reason": "ready"}

    @router.get("/supertag-apps/music/library", response_model=MusicLibrary, operation_id="docs_supertag_music_library")
    async def music_library(
        request: Request, limit: int = Query(100, ge=1, le=500),
        _auth=Depends(require_auth_dependency),
    ):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            libraries = (await session.execute(select(DocsLibrary.id, DocsLibrary.owner_user_id))).all()
            items: dict[tuple[UUID, str, str], dict] = {}
            for library_id, owner_id in libraries:
                stmt = (select(KnowledgeNode.id, KnowledgeNode.title, KnowledgeFieldValue.value_text, KnowledgeField.id)
                    .outerjoin(KnowledgeFieldValue, KnowledgeFieldValue.node_id == KnowledgeNode.id)
                    .outerjoin(KnowledgeField, and_(
                        KnowledgeField.id == KnowledgeFieldValue.field_id,
                        KnowledgeField.docs_library_id == KnowledgeNode.docs_library_id,
                        KnowledgeField.field_type == "url",
                    ))
                    .where(KnowledgeNode.docs_library_id == library_id,
                        KnowledgeNode.archived_at.is_(None),
                        docs_node_renderable_predicate(KnowledgeNode),
                        docs_readable_node_predicate(KnowledgeNode, docs_library_id=library_id,
                            user_id=actor, library_owner_id=owner_id),
                        or_(KnowledgeNode.title.startswith("https://open.spotify.com/", autoescape=True),
                            and_(KnowledgeField.id.is_not(None), KnowledgeFieldValue.value_text.startswith(
                                "https://open.spotify.com/", autoescape=True))))
                    .order_by(KnowledgeNode.title.collate("C"), KnowledgeNode.id, KnowledgeFieldValue.field_id))
                for node_id, title, field_value, field_id in (await session.execute(stmt)).all():
                    for candidate in (title, field_value if field_id is not None else None):
                        link = _spotify_library_link(candidate)
                        if link is None:
                            continue
                        kind, spotify_id = link
                        key = (node_id, kind, spotify_id)
                        items[key] = {"node_id": node_id, "id": spotify_id, "type": kind,
                            "name": title, "artists": [],
                            "external_url": f"https://open.spotify.com/{kind}/{spotify_id}"}
            ordered = sorted(items.values(), key=lambda item: (item["name"], item["node_id"], item["type"], item["id"]))
            return {"items": ordered[:limit]}
        finally:
            await session.close()

    @router.get("/supertag-apps/music/search", response_model=MusicSearchResultList, operation_id="docs_supertag_music_search")
    async def search_music(
        request: Request, q: str = Query(min_length=1, max_length=200),
        type: Literal["track", "playlist"] = "track",
        limit: int = Query(10, ge=1, le=10), _auth=Depends(require_auth_dependency),
    ):
        actor = await get_current_user(request)
        if not q.strip():
            raise HTTPException(422, "Search query must not be blank")
        if not Features.entertainment() or not _spotify_integration_enabled(config):
            raise HTTPException(503, "Spotify integration is disabled")

        def search_catalogue():
            import spotipy
            from spotipy.cache_handler import MemoryCacheHandler
            from spotipy.oauth2 import SpotifyClientCredentials
            from ..tools.entertainment.spotify.auth import SpotifyManager
            client_id, secret = os.getenv("SPOTIFY_CLIENT_ID"), os.getenv("SPOTIFY_CLIENT_SECRET")
            if not client_id or not secret:
                raise RuntimeError("Spotify credentials are unavailable")
            token = set_privacy_policy_context(session_context={"user_id": str(actor)})
            try:
                # Each client has its own request-bound privacy gateway; the global
                # cached client would retain another caller's gateway context.
                manager = SpotifyManager(client_id, secret, "", config=config)
                auth = SpotifyClientCredentials(client_id=client_id, client_secret=secret,
                                                cache_handler=MemoryCacheHandler())
                client = manager._wrap_spotify_client(spotipy.Spotify(
                    auth_manager=auth, requests_timeout=10, retries=0))
                return client.search(q=q.strip(), type=type, limit=limit)
            finally:
                reset_privacy_policy_context(token)

        try:
            data = await run_in_threadpool(search_catalogue)
        except Exception as exc:
            raise HTTPException(503, "Spotify search is unavailable") from exc
        items = []
        for item in (data.get(f"{type}s") or {}).get("items", []):
            if not isinstance(item, dict):
                continue
            item_id = item.get("id")
            name = item.get("name")
            if not isinstance(item_id, str) or not re.fullmatch(r"[A-Za-z0-9]{22}", item_id) or not isinstance(name, str):
                continue
            artists = [a["name"] for a in (item.get("artists") or []) if isinstance(a, dict) and isinstance(a.get("name"), str)]
            items.append({"id": item_id, "type": type, "name": name, "artists": artists,
                          "external_url": f"https://open.spotify.com/{type}/{item_id}"})
        return {"items": items}
    # edition:personal end media

    @router.get("/supertag-apps/contact/records/{node_id}", response_model=ContactAppDetail, operation_id="docs_supertag_contact_get")
    async def get_contact(node_id: UUID, request: Request, _auth=Depends(require_auth_dependency)):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            node = await session.get(KnowledgeNode, node_id)
            library = await session.get(DocsLibrary, node.docs_library_id) if node else None
            if not node or not library or node.archived_at is not None or not await can_read_node(session, node, actor, library=library):
                raise HTTPException(404, "Contact not found")
            tag = await session.scalar(select(KnowledgeNodeSupertag.node_id)
                .join(KnowledgeSupertag, KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id)
                .where(KnowledgeNodeSupertag.node_id == node_id,
                       KnowledgeSupertag.docs_library_id == library.id,
                       KnowledgeSupertag.system_key == "contact", KnowledgeSupertag.definition_role == "app_record"))
            if tag is None:
                raise HTTPException(404, "Contact not found")
            visibility = and_(docs_readable_node_predicate(KnowledgeNode,
                docs_library_id=library.id, user_id=actor,
                library_owner_id=getattr(library, "owner_user_id", None)),
                docs_node_renderable_predicate(KnowledgeNode))
            stmt = (select(KnowledgeNode, KnowledgeSupertag.system_key)
                .join(KnowledgeNodeSupertag, KnowledgeNodeSupertag.node_id == KnowledgeNode.id)
                .join(KnowledgeSupertag, KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id)
                .join(KnowledgeFieldValue, KnowledgeFieldValue.node_id == KnowledgeNode.id)
                .join(KnowledgeField, KnowledgeField.id == KnowledgeFieldValue.field_id)
                .where(KnowledgeNode.docs_library_id == library.id,
                       KnowledgeSupertag.docs_library_id == library.id,
                       KnowledgeSupertag.definition_role == "app_record",
                       KnowledgeField.docs_library_id == library.id,
                       KnowledgeField.supertag_id == KnowledgeSupertag.id,
                       KnowledgeFieldValue.target_node_id == node_id,
                       ((KnowledgeSupertag.system_key == "contact_account") & (KnowledgeField.system_key == "contact_account_person")) |
                       ((KnowledgeSupertag.system_key == "contact_interaction") & (KnowledgeField.system_key == "contact_interaction_person")),
                       KnowledgeNode.archived_at.is_(None), visibility)
                .order_by(KnowledgeNode.title, KnowledgeNode.id))
            rows = (await session.execute(stmt)).all()
            detail = {"contact": _contact_record(node, "contact"),
                      "accounts": [_contact_record(n, k) for n, k in rows if k == "contact_account"],
                      "interactions": [_contact_record(n, k) for n, k in rows if k == "contact_interaction"]}
            # edition:personal begin integrations
            detail["media_url"] = f"/api/docs/nodes/{node_id}/contact-media"
            # edition:personal end integrations
            return detail
        finally:
            await session.close()

    @router.get("/supertag-apps/contact/records", response_model=SupertagAppRecordList, operation_id="docs_supertag_contacts_list")
    async def list_supertag_app_records(
        request: Request, q: str = "", project: str | None = None,
        limit: int = Query(100, ge=1, le=500), _auth=Depends(require_auth_dependency),
    ):
        user_id = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            service = docs_service(session)
            project_obj = await resolve_project_ref(service, project)
            libraries = select(DocsLibrary.id, DocsLibrary.owner_user_id).join(
                KnowledgeSupertag, KnowledgeSupertag.docs_library_id == DocsLibrary.id,
            ).where(KnowledgeSupertag.system_key == "contact", KnowledgeSupertag.definition_role == "app_record")
            if project_obj is not None:
                library = await resolve_read_workspace(session, service, user_id=user_id, project_id=project_obj.id)
                libraries = libraries.where(DocsLibrary.id == library.id)
            stmt = (select(KnowledgeNode)
                .join(KnowledgeNodeSupertag, KnowledgeNodeSupertag.node_id == KnowledgeNode.id)
                .join(KnowledgeSupertag, KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id)
                .where(KnowledgeSupertag.docs_library_id == KnowledgeNode.docs_library_id,
                       KnowledgeSupertag.system_key == "contact", KnowledgeSupertag.definition_role == "app_record",
                       KnowledgeNode.archived_at.is_(None), docs_node_renderable_predicate(KnowledgeNode))
                .order_by(KnowledgeNode.title.collate("C"), KnowledgeNode.id).limit(limit))
            if project_obj is not None:
                stmt = stmt.where(KnowledgeNode.project_id == project_obj.id)
            if q.strip():
                stmt = stmt.where(KnowledgeNode.title.icontains(q.strip(), autoescape=True))
            rows: list[KnowledgeNode] = []
            for library_id, owner_id in (await session.execute(libraries)).all():
                visible = stmt.where(docs_readable_node_predicate(
                    KnowledgeNode, docs_library_id=library_id, user_id=user_id, library_owner_id=owner_id,
                ))
                rows.extend((await session.scalars(visible)).all())
                rows.sort(key=lambda node: (node.title, node.id))
                del rows[limit:]
            return {"items": [_contact_record(node, "contact") for node in rows]}
        finally:
            await session.close()


    # edition:personal begin personal
    def _workspace_root() -> Path:
        raw = os.environ.get("AOITALK_WORKSPACES_DIR") or os.environ.get("WORKSPACES_DIR") or "workspaces"
        return Path(raw).resolve()

    @router.get("/supertag-apps/ledger/summary", response_model=LedgerSummary, operation_id="docs_supertag_ledger_summary")
    async def ledger_summary(
        request: Request,
        month: str | None = Query(default=None),
        related_node_id: UUID | None = Query(default=None),
        _auth=Depends(require_auth_dependency),
    ):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            return await ledger_service.get_ledger_summary(
                session, actor, month=month, related_node_id=related_node_id,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        finally:
            await session.close()

    @router.get("/supertag-apps/ledger/dashboard", response_model=LedgerDashboard, operation_id="docs_supertag_ledger_dashboard")
    async def ledger_dashboard(request: Request, _auth=Depends(require_auth_dependency)):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            return await ledger_sources.get_ledger_dashboard(session, actor)
        finally:
            await session.close()

    @router.post("/supertag-apps/ledger/sync", response_model=LedgerSyncResult, operation_id="docs_supertag_ledger_sync")
    async def ledger_sync(request: Request, _auth=Depends(require_auth_dependency)):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            counts = await ledger_sources.sync_ledger_sources(session, actor)
            await session.commit()
            return counts
        except BaseException:
            await session.rollback()
            raise
        finally:
            await session.close()

    async def _save_recurring(node_id: UUID | None, body: LedgerRecurringChange, request: Request):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            item = await ledger_sources.save_recurring_cost(
                session, actor, node_id, body.model_dump(exclude_unset=True),
            )
            await session.commit()
            return item
        except LookupError as exc:
            await session.rollback()
            raise HTTPException(404, str(exc)) from exc
        except PermissionError as exc:
            await session.rollback()
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            await session.rollback()
            raise HTTPException(422, str(exc)) from exc
        finally:
            await session.close()

    @router.post("/supertag-apps/ledger/recurring", response_model=LedgerRecurringCost, operation_id="docs_supertag_ledger_recurring_create")
    async def ledger_recurring_create(
        body: LedgerRecurringChange, request: Request, _auth=Depends(require_auth_dependency),
    ):
        return await _save_recurring(None, body, request)

    @router.patch("/supertag-apps/ledger/recurring/{node_id}", response_model=LedgerRecurringCost, operation_id="docs_supertag_ledger_recurring_update")
    async def ledger_recurring_update(
        node_id: UUID, body: LedgerRecurringChange, request: Request, _auth=Depends(require_auth_dependency),
    ):
        return await _save_recurring(node_id, body, request)

    @router.put("/supertag-apps/ledger/preferences", response_model=LedgerPreferences, operation_id="docs_supertag_ledger_preferences_update")
    async def ledger_preferences_update(
        body: LedgerPreferences,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        actor = await get_current_user(request)
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", body.accent_color):
            raise HTTPException(422, "アクセントカラーは #RRGGBB 形式で指定してください")
        session = await get_db_manager().get_session()
        try:
            await ledger_service.set_ledger_accent(session, actor, body.accent_color)
            await session.commit()
            return {"accent_color": body.accent_color}
        except ValueError as exc:
            await session.rollback()
            raise HTTPException(422, str(exc)) from exc
        finally:
            await session.close()

    @router.get("/supertag-apps/ledger/entries", response_model=LedgerEntryList, operation_id="docs_supertag_ledger_entries_list")
    async def ledger_entries_list(
        request: Request,
        month: str | None = Query(default=None),
        day: str | None = Query(default=None),
        date_from: str | None = Query(default=None),
        date_to: str | None = Query(default=None),
        kind: Literal["支出", "収入"] | None = Query(default=None),
        category: str | None = Query(default=None),
        payment_method: str | None = Query(default=None),
        related_node_id: UUID | None = Query(default=None),
        q: str | None = Query(default=None),
        limit: int = Query(200, ge=1, le=1000),
        _auth=Depends(require_auth_dependency),
    ):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            items = await ledger_service.list_ledger_entries(
                session,
                actor,
                month=month,
                day=day,
                date_from=date_from,
                date_to=date_to,
                kind=kind,
                category=category,
                payment_method=payment_method,
                related_node_id=related_node_id,
                q=q,
                limit=limit,
            )
            return {"items": items}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        finally:
            await session.close()

    @router.post("/supertag-apps/ledger/entries", response_model=LedgerEntryMutationResult, operation_id="docs_supertag_ledger_entry_create")
    async def ledger_entry_create(
        body: LedgerEntryCreateRequest,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            entry, created = await ledger_service.create_ledger_entry(
                session,
                actor,
                title=body.title,
                amount=body.amount,
                entry_date=body.date,
                kind=body.kind,
                category=body.category,
                merchant=body.merchant,
                payment_method=body.payment_method,
                memo=body.memo,
                related_node_id=body.related_node_id,
                dedupe_key=body.dedupe_key,
            )
            await session.commit()
            return {"entry": entry, "created": created}
        except ValueError as exc:
            await session.rollback()
            raise HTTPException(422, str(exc)) from exc
        except PermissionError as exc:
            await session.rollback()
            raise HTTPException(403, str(exc)) from exc
        finally:
            await session.close()

    @router.patch("/supertag-apps/ledger/entries/{node_id}", response_model=LedgerEntryMutationResult, operation_id="docs_supertag_ledger_entry_update")
    async def ledger_entry_update(
        node_id: UUID,
        body: LedgerEntryUpdateRequest,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            entry = await ledger_service.update_ledger_entry(
                session,
                actor,
                node_id,
                title=body.title,
                amount=body.amount,
                entry_date=body.date,
                kind=body.kind,
                category=body.category,
                merchant=body.merchant,
                payment_method=body.payment_method,
                memo=body.memo,
                related_node_id=body.related_node_id,
                clear_related_node=body.clear_related_node,
            )
            await session.commit()
            return {"entry": entry, "created": False}
        except LookupError as exc:
            await session.rollback()
            raise HTTPException(404, str(exc)) from exc
        except PermissionError as exc:
            await session.rollback()
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            await session.rollback()
            raise HTTPException(422, str(exc)) from exc
        finally:
            await session.close()

    @router.delete("/supertag-apps/ledger/entries/{node_id}", response_model=LedgerEntryDeleteResult, operation_id="docs_supertag_ledger_entry_delete")
    async def ledger_entry_delete(
        node_id: UUID,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            await ledger_service.delete_ledger_entry(session, actor, node_id)
            await session.commit()
            return {"deleted": True, "id": str(node_id)}
        except LookupError as exc:
            await session.rollback()
            raise HTTPException(404, str(exc)) from exc
        except PermissionError as exc:
            await session.rollback()
            raise HTTPException(403, str(exc)) from exc
        finally:
            await session.close()

    @router.get("/supertag-apps/ledger/budgets", response_model=LedgerBudgetList, operation_id="docs_supertag_ledger_budgets_list")
    async def ledger_budgets_list(
        request: Request,
        month: str | None = Query(default=None),
        _auth=Depends(require_auth_dependency),
    ):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            items = await ledger_service.list_ledger_budgets(session, actor, month=month)
            return {"items": items}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        finally:
            await session.close()

    @router.put("/supertag-apps/ledger/budgets", response_model=LedgerBudget, operation_id="docs_supertag_ledger_budget_upsert")
    async def ledger_budget_upsert(
        body: LedgerBudgetUpsertRequest,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            result = await ledger_service.upsert_ledger_budget(
                session,
                actor,
                category=body.category,
                amount=body.amount,
                month=body.month,
            )
            await session.commit()
            return result
        except ValueError as exc:
            await session.rollback()
            raise HTTPException(422, str(exc)) from exc
        finally:
            await session.close()

    @router.get("/supertag-apps/ledger/daily/{day_date}", response_model=LedgerDailySummary, operation_id="docs_supertag_ledger_daily_get")
    async def ledger_daily_get(
        day_date: str,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            return await ledger_service.get_daily_ledger_summary(session, actor, day_date)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        finally:
            await session.close()

    @router.post("/supertag-apps/ledger/entries/{node_id}/receipts", response_model=LedgerReceipt, operation_id="docs_supertag_ledger_receipt_upload")
    async def ledger_receipt_upload(
        node_id: UUID,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        actor = await get_current_user(request)
        root = _workspace_root()
        form = await request.form()
        mime = getattr(form.get("file"), "content_type", None) or form.get("content_type")
        directory = (album_upload_directory if is_docs_media(str(mime)) else workspace_upload_directory)(root)
        session = await get_db_manager().get_session()
        try:
            async with upload_source(request, actor, directory=directory) as source:
                receipt = await ledger_service.attach_receipt(
                    session,
                    actor,
                    node_id=node_id,
                    file_name=source.name,
                    source=source.path,
                    move=True,
                    mime_type=source.content_type,
                    workspace_root=root,
                )
                await session.commit()
                return receipt
        except LookupError as exc:
            await session.rollback()
            raise HTTPException(404, str(exc)) from exc
        except PermissionError as exc:
            await session.rollback()
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            await session.rollback()
            raise HTTPException(422, str(exc)) from exc
        finally:
            await session.close()

    @router.get("/supertag-apps/ledger/attachments/{attachment_id}", operation_id="docs_supertag_ledger_attachment_get")
    async def ledger_attachment_get(
        attachment_id: UUID,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        actor = await get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            att, file_path = await ledger_service.resolve_readable_attachment(
                session, actor, attachment_id, _workspace_root(),
            )
            return FileResponse(
                path=str(file_path),
                media_type=att.mime_type or "application/octet-stream",
                filename=att.file_name,
            )
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        finally:
            await session.close()
    # edition:personal end personal

    return router
