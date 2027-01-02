"""正面の台詞の在庫、その音声、部屋を開いた時の話題。すべてログインした本人の分だけを扱う。"""

from __future__ import annotations

import asyncio
from inspect import isawaitable
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

from ..features import Features
from ..memory.database import get_db_session
from ..services.character_engine import companion_lines as lines, companion_moment, companion_voice as voice, companion_words as words
from ..services.character_engine.companion_maker import Maker
from ..services.character_engine.companion_words import Face, Motion
from ..services.character_engine.models import utc_now
from ..services.character_engine.store import EngineError
from ..services.mobile_voice_service import MobileVoiceError
from .operations import Application, Depends, Query
from .router_helpers import cookie_auth_dependency

_PRIVATE = {"Cache-Control": "private, no-store"}


class CompanionScene(BaseModel):
    key: str
    group: str
    label: str
    fixed: bool
    active: int
    fresh: int


class CompanionLineOut(BaseModel):
    id: UUID
    scene: str
    text: str
    face: Face
    motion: Motion
    origin: Literal["seed", "generated", "user"]
    state: Literal["active", "off"]
    used_count: int
    used_at: str | None
    voiced: bool


class CompanionLines(BaseModel):
    generate: bool
    #: 最後に台詞を作ったモデル。
    model: str | None
    #: 今作っている場面。
    making: str | None
    #: 最後に作れなかった理由。
    note: str | None
    scenes: list[CompanionScene]
    lines: list[CompanionLineOut]


class CompanionWeather(BaseModel):
    kind: Literal["clear", "cloudy", "rain", "snow"]
    temp: float | None


class CompanionNext(BaseModel):
    title: str
    minutes: int


class CompanionSchedule(BaseModel):
    next: CompanionNext | None
    left_today: int


class CompanionFinished(BaseModel):
    id: UUID
    title: str
    ok: bool
    at: str


class CompanionWork(BaseModel):
    finished: list[CompanionFinished]
    running: int


class CompanionLastTalk(BaseModel):
    at: str
    mood: float | None


class CompanionMoment(BaseModel):
    weather: CompanionWeather | None
    schedule: CompanionSchedule
    work: CompanionWork
    away_seconds: int | None
    last_talk: CompanionLastTalk | None


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompanionName(_Body):
    character: str = Field(min_length=1, max_length=100)


class CompanionLineIn(CompanionName):
    scene: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=80)
    face: Face | None = None
    motion: Motion | None = None


class CompanionLinePatch(_Body):
    text: str | None = Field(default=None, min_length=1, max_length=80)
    face: Face | None = None
    motion: Motion | None = None
    state: Literal["active", "off"] | None = None

    @model_validator(mode="after")
    def something(self):
        if not self.model_dump(exclude_none=True):
            raise ValueError("変える項目を入れてください")
        return self


class CompanionUsed(CompanionName):
    ids: list[UUID] = Field(min_length=1, max_length=50)


class CompanionMake(CompanionName):
    scene: str | None = Field(default=None, max_length=64)


class CompanionLineSettings(CompanionName):
    generate: bool = Field(strict=True)


def register_companion_routes(app: Application, server: Any) -> None:
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)
    maker = Maker(server)
    server._shutdown_background_tasks.append(maker.close)

    async def actor(request: Request, _: None = Depends(require_auth)) -> str:
        if Features.is_enterprise():
            raise HTTPException(404, "Not Found")
        identity = server._get_user_info_from_request(request)
        if isawaitable(identity):
            identity = await identity
        if not identity or not identity.get("id"):
            raise HTTPException(401, "認証が必要です。")
        return str(identity["id"])

    async def run(operation: Any) -> Any:
        try:
            return await operation
        except EngineError as exc:
            raise HTTPException(exc.status, str(exc)) from None

    async def person(slug: str) -> lines.Person:
        async def find() -> lines.Person:
            async with await get_db_session() as db:
                return await lines.person(db, slug=slug)
        return await run(find())

    def private(model: BaseModel, status: int = 200) -> JSONResponse:
        return JSONResponse(model.model_dump(mode="json"), status_code=status, headers=_PRIVATE)

    def nothing(status: int = 204) -> Response:
        return Response(status_code=status, headers=_PRIVATE)

    def unspoken(exc: MobileVoiceError) -> JSONResponse:
        # 本人に見せる文だけが入る。5xx の共通処理は文を伏せるので、ここで返す。
        return JSONResponse({"detail": str(exc)}, status_code=exc.status_code, headers=_PRIVATE)

    async def shown(row: lines.CompanionLine, slug: str) -> CompanionLineOut:
        mark = await voice.settings_mark(server.config, slug)
        path = voice.place(row.character_id, mark, row.text)
        return CompanionLineOut(**lines.view(row, await asyncio.to_thread(path.is_file)))

    async def slug_of(row: lines.CompanionLine) -> str:
        async with await get_db_session() as db:
            return (await lines.person(db, ident=row.character_id)).slug

    @app.get("/api/companion/lines", operation_id="list_companion_lines", response_model=CompanionLines)
    async def listed(character: str = Query(min_length=1, max_length=100), user: str = Depends(actor)):
        who = await person(character)
        rows, catalogue = await lines.stocked(user, who), words.scenes()
        async with await get_db_session() as db:
            settings = await lines.settings_of(db, user, who.id)
        mark = await voice.settings_mark(server.config, who.slug)
        there, have = await asyncio.to_thread(voice.made, who.id), lines.counts(rows, utc_now())
        maker.wake(user, who.id)
        return private(CompanionLines(
            generate=settings.generate, making=maker.making.get((user, who.id)), note=maker.notes.get((user, who.id)),
            model=next((row.model for row in reversed(rows) if row.origin == "generated"), None),
            scenes=[CompanionScene(key=scene.key, group=scene.group, label=scene.label, fixed=scene.fixed,
                                   active=have.get(scene.key, (0, 0))[0], fresh=have.get(scene.key, (0, 0))[1])
                    for scene in catalogue.values()],
            lines=[CompanionLineOut(**lines.view(row, voice.place(who.id, mark, row.text).name in there))
                   for row in rows if row.state != lines.DELETED and row.scene in catalogue],
        ))

    @app.post("/api/companion/lines", operation_id="add_companion_line", response_model=CompanionLineOut)
    async def add(payload: CompanionLineIn, user: str = Depends(actor)):
        who = await person(payload.character)
        row = await run(lines.add(user, who, payload.scene, payload.text, payload.face, payload.motion))
        maker.wake(user, who.id)
        return private(await shown(row, who.slug))

    @app.post("/api/companion/lines/used", operation_id="use_companion_lines", status_code=204)
    async def used(payload: CompanionUsed, user: str = Depends(actor)):
        who = await person(payload.character)
        await lines.used(user, who, payload.ids)
        maker.wake(user, who.id)
        return nothing()

    @app.post("/api/companion/lines/make", operation_id="make_companion_lines", status_code=202)
    async def make(payload: CompanionMake, user: str = Depends(actor)):
        who, catalogue = await person(payload.character), words.scenes()
        async with await get_db_session() as db:
            if not (await lines.settings_of(db, user, who.id)).generate:
                raise HTTPException(409, "台詞の自動追加が切ってあります。")
        if payload.scene is None:
            asked = [scene.key for scene in lines.low(await lines.stocked(user, who), catalogue, utc_now())]
        elif (scene := catalogue.get(payload.scene)) is None:
            raise HTTPException(404, "場面が見つかりません。")
        elif scene.fixed:
            raise HTTPException(409, "この場面の台詞は決まっていて、増やしません。")
        else:
            asked = [scene.key]
        maker.wake(user, who.id, asked)
        return nothing(202)

    @app.put("/api/companion/lines/settings", operation_id="configure_companion_lines", status_code=204)
    async def configure(payload: CompanionLineSettings, user: str = Depends(actor)):
        who = await person(payload.character)
        await lines.configure(user, who, generate=payload.generate)
        maker.wake(user, who.id)
        return nothing()

    @app.patch("/api/companion/lines/{line_id}", operation_id="change_companion_line", response_model=CompanionLineOut)
    async def change(line_id: UUID, payload: CompanionLinePatch, user: str = Depends(actor)):
        row = await run(lines.change(user, line_id, said=payload.text, face=payload.face, motion=payload.motion, state=payload.state))
        maker.wake(user, row.character_id)
        return private(await shown(row, await run(slug_of(row))))

    @app.delete("/api/companion/lines/{line_id}", operation_id="delete_companion_line", status_code=204)
    async def remove(line_id: UUID, user: str = Depends(actor)):
        await run(lines.remove(user, line_id))
        return nothing()

    @app.get("/api/companion/lines/{line_id}/voice", operation_id="get_companion_line_voice", response_class=FileResponse)
    async def spoken(line_id: UUID, user: str = Depends(actor)):
        async def find() -> tuple[lines.CompanionLine, str]:
            async with await get_db_session() as db:
                row = await lines.owned(db, user, line_id)
            return row, await slug_of(row)
        row, slug = await run(find())
        try:
            path = await voice.audio(server, row.character_id, slug, row.text)
        except MobileVoiceError as exc:
            return unspoken(exc)
        return Response(await asyncio.to_thread(path.read_bytes), media_type="audio/ogg", headers=_PRIVATE)

    @app.post("/api/companion/voice/warm", operation_id="warm_companion_voice", status_code=202)
    async def warm(payload: CompanionName, user: str = Depends(actor)):
        who = await person(payload.character)
        if (runtime := getattr(server, "_mobile_voice_service", None)) is not None:
            runtime.warm(who.slug)
        return nothing(202)

    @app.get("/api/companion/moment", operation_id="get_companion_moment", response_model=CompanionMoment)
    async def now(character: str = Query(min_length=1, max_length=100), lat: float | None = Query(default=None, ge=-90, le=90),
                  lon: float | None = Query(default=None, ge=-180, le=180), user: str = Depends(actor)):
        who = await person(character)
        place = (lat, lon) if lat is not None and lon is not None else None
        return private(CompanionMoment(**await companion_moment.moment(server.config, user, who, place)))

    @app.post("/api/companion/seen", operation_id="see_companion", status_code=204)
    async def seen(payload: CompanionName, user: str = Depends(actor)):
        who = await person(payload.character)
        await lines.seen(user, who)
        maker.wake(user, who.id)
        return nothing()
