"""モデルラボ（個人版・管理者限定）の API。共有 OpenAPI 契約には含めない。"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request

from src.api.http_errors import LLM_UNAVAILABLE_CATEGORY
from src.api.operations import Application, Depends
from src.features import Features
from src.llm.generation_error import GenerationErrorKind, user_message_for_generation_kind
from src.llm.text_records import bounded_lines, log_dropped, read_records
from src.persona_slot import current as persona

from ...services.ephemeral_llm import (
    EphemeralGenerationFailure,
    generate_ephemeral_text_with_llm_client,
    safe_ephemeral_exception_class,
    safe_ephemeral_exception_source,
    supports_ephemeral_text,
)
from ...services.model_lab import catalog, docs_record, prompting, records
from ...services.model_lab.analysis import LABELS, analyze
from ...services.model_lab.runner import LabRunner, RunnerBusy, prepare
from ...services.model_lab.runtime import LabRuntimeError
from ...services.model_lab.suites import registry
from ...services.session_llm_generation import cleanup_ephemeral_llm_client
from ..router_helpers import cookie_auth_dependency

if TYPE_CHECKING:
    from ..server import WebChatServer

logger = logging.getLogger(__name__)

_SUGGEST_SYSTEM_PROMPT = (
    "モデルラボの設定担当です。ツールは使わず、依頼に必要な差分を1行に1つ「項目名: 値」で書いてください。"
)
_SUGGEST_TIMEOUT_SECONDS = 45.0
_SUGGEST_MAX_OUTPUT_TOKENS = 512
_SUGGEST_FREE_TEAM_POOL = "light"
_SUGGEST_FIELDS = (
    "keys:model_id,character_slug,suite_id,prompt_engine(classic|vellium),"
    "turn_count(1-40),turns(customの発言を1行ずつ),temperature(0-2),top_p(0-1),"
    "top_k(0-1000),max_tokens(1-16384),thinking(default|on|off)"
)


def _suggest_max_requests(route_label: str) -> int:
    if route_label != "free_team" or Features.is_enterprise():
        return 1
    # edition:personal begin free-team
    from ...services.free_team_service import free_team_profile

    return max(1, int(free_team_profile().get("max_fallbacks", 6)) + 1)
    # edition:personal end free-team
    return 1


def _suggest_unavailable_kind(failure: BaseException | None) -> str:
    if isinstance(failure, EphemeralGenerationFailure):
        if failure.category == "timeout" or failure.code == "timeout":
            return GenerationErrorKind.TIMEOUT
        if failure.category == "empty_response" or failure.code == "empty_response":
            return GenerationErrorKind.EMPTY_RESPONSE
        if (
            failure.code in {"http_429", "rate_limited", "quota_exhausted", "http_402"}
            or failure.code.startswith("free_team_")
        ):
            return GenerationErrorKind.RATE_LIMIT
    return GenerationErrorKind.SERVER_ERROR


def _suggest_unavailable_detail(kind: str) -> dict[str, str]:
    return {
        "category": LLM_UNAVAILABLE_CATEGORY,
        "code": kind,
        "message": user_message_for_generation_kind(kind),
    }


def _build_suggest_free_team_client(config: Any) -> Any:
    """既存の無料枠振り分け（ツールなし・履歴なし・無料枠限定）のクライアントを作る。"""
    if Features.is_enterprise():
        return None
    # edition:personal begin free-team
    from ...llm.free_team_client import FreeTeamRoutingClient
    from ...llm.manager import TargetConfig
    from ...services.free_team_service import FREE_TEAM_POOL_KEY

    return FreeTeamRoutingClient(
        TargetConfig(
            config,
            {
                "llm_provider": "routing-profile",
                "llm_model": "free-team",
                FREE_TEAM_POOL_KEY: _SUGGEST_FREE_TEAM_POOL,
                "runtime.lightweight_ephemeral_client": True,
                "runtime.free_team_strict_complimentary_only": True,
                "free_team.propagate_errors": True,
                "runtime.free_team_job_allow_gemini_promo": False,
            },
        )
    )
    # edition:personal end free-team
    return None


def _is_paid_client(config: Any, client: Any) -> bool:
    provider = str(getattr(client, "provider_label", "") or "").strip().lower()
    if not provider or provider == "routing-profile":
        return False
    model = str(getattr(client, "model_name", "") or "").strip()
    if provider == "openai":
        from ...llm import openai_admission

        if openai_admission.billing_mode(config, model or None) == "paid":
            return True
    from ...services.model_roles_service import route_billing_class

    return route_billing_class(config, {"kind": "llm", "provider": provider, "model": model}) == "paid"


def _suggest_clients(server: Any) -> list[tuple[str, Any, bool]]:
    """設定提案に使う履歴非保存・ツールなしの候補経路を順に返す。"""
    candidates: list[tuple[str, Any, bool]] = []
    config = getattr(server, "config", None)
    if not Features.is_enterprise() and getattr(server, "_db_manager", None) is not None:
        try:
            free_client = _build_suggest_free_team_client(config)
        except Exception as exc:
            logger.warning(
                "model lab suggest free_team init failed exception_class=%s source=%s",
                safe_ephemeral_exception_class(exc),
                safe_ephemeral_exception_source(exc),
            )
            free_client = None
        if free_client is not None:
            candidates.append(("free_team", free_client, True))
    primary = getattr(server, "_llm_client", None)
    if primary is not None and supports_ephemeral_text(primary):
        already_free_team = (
            bool(candidates)
            and str(getattr(primary, "provider_label", "") or "").strip().lower() == "routing-profile"
        )
        if not already_free_team and (Features.is_enterprise() or not _is_paid_client(config, primary)):
            candidates.append(("configured_client", primary, False))
    return candidates


async def _generate_suggestion_text(server: Any, prompt: str) -> str:
    candidates = _suggest_clients(server)
    if not candidates:
        logger.warning("model lab suggest has no available ephemeral LLM routes")
        raise HTTPException(
            status_code=503,
            detail=_suggest_unavailable_detail(GenerationErrorKind.SERVER_ERROR),
        )
    last_failure: BaseException | None = None
    deadline = time.monotonic() + _SUGGEST_TIMEOUT_SECONDS
    for route_label, client, owns_client in candidates:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            last_failure = EphemeralGenerationFailure("timeout", "timeout")
            break
        try:
            raw = await generate_ephemeral_text_with_llm_client(
                client,
                prompt,
                system_prompt=_SUGGEST_SYSTEM_PROMPT,
                timeout_seconds=remaining,
                max_output_tokens=_SUGGEST_MAX_OUTPUT_TOKENS,
                max_requests=_suggest_max_requests(route_label),
                raise_on_error=True,
            )
            if raw and raw.strip():
                return raw
            last_failure = EphemeralGenerationFailure("empty_response", "empty_response")
            logger.warning(
                "model lab suggest route returned empty response route=%s",
                route_label,
            )
        except EphemeralGenerationFailure as exc:
            last_failure = exc
            logger.warning(
                "model lab suggest route failed route=%s category=%s code=%s exception_class=%s stage=%s source=%s",
                route_label,
                exc.category,
                exc.code,
                exc.exception_class,
                exc.stage,
                exc.exception_source,
            )
        except Exception as exc:
            last_failure = exc
            logger.warning(
                "model lab suggest route failed route=%s exception_class=%s source=%s",
                route_label,
                safe_ephemeral_exception_class(exc),
                safe_ephemeral_exception_source(exc),
            )
        finally:
            if owns_client:
                try:
                    await cleanup_ephemeral_llm_client(client)
                except Exception:
                    logger.debug("model lab suggest client cleanup failed", exc_info=True)
    kind = _suggest_unavailable_kind(last_failure)
    raise HTTPException(
        status_code=503,
        detail=_suggest_unavailable_detail(kind),
    ) from None


class Instruction(BaseModel):
    request: str = Field(min_length=1, max_length=2000)
    current: dict[str, str | int | float | list[str]]


class Suggestion(BaseModel):
    model_id: str | None = None
    character_slug: str | None = None
    suite_id: str | None = None
    prompt_engine: Literal["classic", "vellium"] | None = None
    turn_count: int | None = Field(None, ge=1, le=40)
    turns: list[str] | None = Field(None, min_length=1, max_length=40)
    temperature: float | None = Field(None, ge=0, le=2)
    top_p: float | None = Field(None, ge=0, le=1)
    top_k: int | None = Field(None, ge=0, le=1000)
    max_tokens: int | None = Field(None, ge=1, le=16384)
    thinking: Literal["default", "on", "off"] | None = None


def _suggestion(raw: str, choices: dict[str, dict], current: dict) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    turns = []
    dropped = 0
    for key, value in read_records(raw, Suggestion.model_fields.keys(), job="model_lab"):
        if key == "turns":
            if len(value) <= 4000 and len(turns) < 40:
                turns.append(value)
            else:
                dropped += 1
            continue
        if key == "character_slug" and value == "なし":
            value = ""
        elif key in choices and value not in choices[key]:
            dropped += 1
            continue
        try:
            patch[key] = getattr(Suggestion.model_validate({key: value}), key)
        except ValueError:
            dropped += 1
    if patch.get("suite_id", current.get("suite_id")) == "custom":
        if turns:
            patch["turns"] = turns
    else:
        dropped += len(turns)
        if patch.get("character_slug") == "":
            del patch["character_slug"]
            dropped += 1
    log_dropped("model_lab", dropped)
    if not patch:
        raise ValueError("No usable model lab settings")
    return patch


class Comparison(BaseModel):
    user: str = Field(min_length=1)


class Correction(BaseModel):
    index: int = Field(ge=1)
    label: str


class CustomModel(BaseModel):
    model_path: str = Field(max_length=1024)
    context_size: int | None = Field(default=None, ge=512, le=1_048_576)
    gpu_layers: int | None = Field(default=None, ge=0, le=999)
    runtime_profile_id: str | None = Field(default=None, max_length=200)


class HfModel(BaseModel):
    repo_id: str = Field(max_length=300)
    filename: str = Field(max_length=500)
    files: list[str] | None = Field(default=None, max_length=64)
    required_vram_gb: float | None = Field(default=None, ge=0, le=512)


class RemoteModel(BaseModel):
    provider: str = Field(max_length=120)
    model: str = Field(max_length=300)
    label: str | None = Field(default=None, max_length=300)
    tier: Literal["api", "free"] = "api"


class ModelChoice(BaseModel):
    id: str | None = Field(default=None, max_length=200)
    custom: CustomModel | None = None
    hf: HfModel | None = None
    remote: RemoteModel | None = None


class RunRequest(BaseModel):
    suite_id: str = Field(max_length=64)
    model: ModelChoice
    character_slug: str | None = Field(default=None, max_length=200)
    prompt_engine: str | None = Field(default=None, max_length=32)
    system_prompt: str | None = None
    turns: list[str] | None = Field(default=None, max_length=200)
    generation: dict[str, Any] | None = None
    required_vram_gb: float | None = Field(default=None, ge=0, le=512)


def register_model_lab_routes(app: Application, server: "WebChatServer") -> None:
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)

    async def require_admin(request: Request, _: None = Depends(require_auth)) -> None:
        if not await server._is_admin_user(request):
            raise HTTPException(status_code=403, detail="Admin only")

    async def write_docs(record: dict[str, Any]) -> dict[str, Any]:
        manager = getattr(server, "_db_manager", None)
        if manager is None:
            raise docs_record.DocsRecordError("データベースに接続していません")
        return await docs_record.write_record(
            manager.SessionLocal,
            run_id=record["run_id"],
            title=docs_record.record_title(record),
            values=docs_record.field_values(record),
            entries=docs_record.record_entries(record),
            saved_node_id=(record.get("docs") or {}).get("node_id"),
        )

    def runner() -> LabRunner:
        found = getattr(server, "_model_lab_runner", None)
        if found is None:
            found = server._model_lab_runner = LabRunner(lambda: server.config, write_docs)
        return found

    def load_record(run_id: str) -> dict[str, Any]:
        record = records.load(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail="実行記録がありません")
        direction = persona().scene_direction()
        record["scene_direction"] = bool(direction) and direction in (record.get("system_prompt") or "")
        return analyze(record)

    @app.get("/api/model-lab/options", include_in_schema=False)
    async def options(_: None = Depends(require_admin)):
        models = await asyncio.to_thread(catalog.model_options, server.config)
        suites = sorted(registry().values(), key=lambda suite: suite.order)
        return {
            **models,
            "characters": await prompting.character_options(),
            "prompt_engines": [
                {"id": engine, "label": prompting.ENGINE_LABELS[engine]}
                for engine in prompting.PROMPT_ENGINES
            ],
            "suites": [suite.public() for suite in suites],
        }

    @app.post("/api/model-lab/suggest", include_in_schema=False)
    async def suggest(body: Instruction, _: None = Depends(require_admin)):
        opts = await options(_)
        choices = {
            "model_id": {row["id"]: row["label"] for row in opts["models"] if not row.get("disabled_by")},
            "character_slug": {row["slug"]: [row["label"], row["recommended"]] for row in opts["characters"]},
            "suite_id": {row["id"]: [row["label"], len(row["default_turns"])] for row in opts["suites"]},
        }
        current = bounded_lines(
            (f"{key}: {item}" for key, value in body.current.items() if key in Suggestion.model_fields
             for item in (value if isinstance(value, list) else [value]) if item != ""), 4000)
        options_text = "\n".join(
            f"{key} 候補:\n" + bounded_lines((f"{ident}: {label}" for ident, label in values.items()), 5000)
            for key, values in choices.items())
        prompt = (
            "選択肢のキーを使用。キャラ版未指定は推奨(true)。生成条件やキャラ指定は会話試験を選ぶ。"
            "試験変更でターン列は既定に戻る。customのキャラ解除は「character_slug: なし」。\n"
            f"{_SUGGEST_FIELDS}\n{options_text}\n現在の設定:\n{current}\n依頼: {body.request}"
        )
        raw = await _generate_suggestion_text(server, prompt)
        try:
            return _suggestion(raw, choices, body.current)
        except ValueError as exc:
            logger.warning(
                "model lab suggest rejected response exception_class=%s",
                safe_ephemeral_exception_class(exc),
            )
            raise HTTPException(
                status_code=422,
                detail="設定候補を確認できません。条件を具体的に指定してください",
            ) from None

    @app.post("/api/model-lab/compare", include_in_schema=False)
    async def compare(body: Comparison, _: None = Depends(require_admin)):
        return await asyncio.to_thread(records.matching_replies, body.user)

    @app.get("/api/model-lab/runs", include_in_schema=False)
    async def history(_: None = Depends(require_admin)):
        return {"runs": await asyncio.to_thread(records.summaries)}

    @app.get("/api/model-lab/runs/{run_id}", include_in_schema=False)
    async def detail(run_id: str, _: None = Depends(require_admin)):
        return await asyncio.to_thread(load_record, run_id)

    @app.get("/api/model-lab/active", include_in_schema=False)
    async def active(_: None = Depends(require_admin)):
        return {"run": runner().state()}

    @app.get("/api/model-lab/hf/files", include_in_schema=False)
    async def hf_files(repo: str, _: None = Depends(require_admin)):
        from ...services.model_lab import huggingface
        from ...services.model_lab.runtime import query_free_vram_gb

        try:
            free = await asyncio.to_thread(query_free_vram_gb)
            return await asyncio.to_thread(
                huggingface.list_gguf_files,
                repo,
                free_vram_gb=free,
            )
        except LabRuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.post("/api/model-lab/runs", include_in_schema=False, status_code=202)
    async def start(body: RunRequest, _: None = Depends(require_admin)):
        from ...jobs.model_ledger import disabled_message, route_disabled_by

        if body.model.remote is not None:
            if reason := route_disabled_by(
                server.config, "chat", body.model.remote.provider, body.model.remote.model
            ):
                raise HTTPException(status_code=403, detail=disabled_message(reason))
        elif body.model.hf is None and body.model.custom is None:
            if reason := route_disabled_by(
                server.config, "local_llm", "openai_compatible_local", body.model.id
            ):
                raise HTTPException(status_code=403, detail=disabled_message(reason))
        lab = runner()
        if lab.busy():
            raise HTTPException(status_code=409, detail="別の試験を実行中です")
        try:
            plan = await prepare(body.model_dump())
            return {"run": lab.start(plan, asyncio.get_running_loop())}
        except RunnerBusy as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except (ValueError, LabRuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.post("/api/model-lab/active/cancel", include_in_schema=False)
    async def cancel(_: None = Depends(require_admin)):
        return {"cancelled": runner().cancel()}

    edit_lock = asyncio.Lock()

    @app.post("/api/model-lab/runs/{run_id}/judge", include_in_schema=False)
    async def judge(run_id: str, body: Correction, _: None = Depends(require_admin)):
        async with edit_lock:
            record = await editable(run_id)
            turn = next((item for item in record["turns"] if item["index"] == body.index), None)
            if body.label not in LABELS or not turn or turn.get("error") or not turn.get("label"):
                raise HTTPException(status_code=400, detail="この判定は変更できません")
            turn["manual_label"] = body.label
            analyze(record)
            record["docs_error"] = "判定の同期が必要です"
            await asyncio.to_thread(records.save, record)
            return await sync_record(record)

    @app.post("/api/model-lab/runs/{run_id}/record", include_in_schema=False)
    async def record_again(run_id: str, _: None = Depends(require_admin)):
        async with edit_lock:
            return await sync_record(await editable(run_id))

    async def editable(run_id: str):
        state = runner().state() or {}
        if state.get("run_id") == run_id and state.get("status") == "running":
            raise HTTPException(status_code=409, detail="記録中です")
        record = await asyncio.to_thread(load_record, run_id)
        if record["status"] != "completed":
            raise HTTPException(status_code=409, detail="完了した実行だけを記録できます")
        return record

    async def sync_record(record):
        try:
            record["docs"] = await write_docs(record)
            record["docs_error"] = None
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Docs記録に失敗しました: {exc}") from None
        await asyncio.to_thread(records.save, record)
        return record
