"""用途ごとの最初のモデルが答えられないとき、次の無料モデルへ回す共通の窓口。

最初のモデルは用途の設定が決める。その先の順位、停止、利用枠は AoiDots と同じで、
``automation_platform.direct.generate_text`` がまとめて判定する。
"""
from __future__ import annotations

import asyncio
import copy
from collections.abc import Awaitable, Callable
import inspect
import logging
from time import monotonic
from typing import Any

logger = logging.getLogger(__name__)

# 答えられなかったモデルを後回しにする秒数。その間は次のモデルから始める。
# ローカルは設定で入れた直後から使えるよう、後回しにしない。
REST_SECONDS = 600
LOCAL_PROVIDERS = {"openai_compatible_local", "ollama", "sglang", "local"}
_resting: dict[tuple[str, str], float] = {}

MODEL_ATTEMPT_SECONDS = 90.0
FREE_TIMEOUT_SECONDS = 150.0
MAX_OUTPUT_TOKENS = 8000
SYSTEM_PROMPT = "指示されたことだけを行い、求められた文章だけを返してください。"

_REASONS = {
    "timeout": "時間切れ", "timed_out": "時間切れ", "invalid_output": "返答に利用できる項目がない",
    "empty_response": "空の返答", "quota_exhausted": "無料枠切れ",
    # edition:personal begin free-team
    "free_team_budget_insufficient": "無料枠切れ", "free_team_unavailable": "無料枠切れ",
    # edition:personal end free-team
    "http_402": "無料枠切れ", "http_429": "混雑", "rate_limited": "混雑",
    "http_401": "認証エラー", "http_403": "権限エラー", "http_404": "モデルが見つからない",
}


class NoModelAnswered(RuntimeError):
    """どの無料モデルも答えなかった。``reasons`` は「モデル: 理由」。"""

    def __init__(self, reasons: list[str], *, retryable: bool = False) -> None:
        self.reasons = reasons
        self.retryable = retryable
        super().__init__()

    def __str__(self) -> str:
        return "、".join(self.reasons) or "使える無料モデルがありません"


def model_of(client: Any) -> tuple[str, str]:
    from .session_llm_runtime import _client_provider_model

    return _client_provider_model(client)


def main_model(config: Any) -> tuple[str, str]:
    from .runtime_policy_utils import config_get

    return str(config_get(config, "llm_provider", "") or ""), str(config_get(config, "llm_model", "") or "")


def running_board() -> Any:
    board = None
    # edition:personal begin free-team
    from .aoidots_kanban import find_kanban

    board = find_kanban()
    # edition:personal end free-team
    return board


def running_config() -> Any:
    """動いているサーバーの設定。設定を渡されずに作られた部品が、画面で選んだモデルを使うため。"""
    return getattr(running_board(), "config", None)


def role_routes(config: Any, role: str) -> list[dict[str, Any]]:
    """設定画面の「用途別モデル」で、その用途に選ばれている経路。"""
    from .model_roles_service import _config_get

    found = ((_config_get(config, "model_roles.roles", {}) or {}).get(role) or {}).get("routes") or []
    return [dict(route) for route in found if isinstance(route, dict)]


def rest(model: tuple[str, str]) -> None:
    if model[0] not in LOCAL_PROVIDERS:
        _resting[model] = monotonic() + REST_SECONDS


def resting(model: tuple[str, str]) -> bool:
    return _resting.get(model, 0.0) > monotonic()


def answered(model: tuple[str, str]) -> None:
    _resting.pop(model, None)


async def _board_owner(board: Any) -> str | None:
    """依頼した人が分からない裏の処理は、カンバンの持ち主の順位で選ぶ。"""
    from sqlalchemy import select

    from ..memory.models import KanbanCard

    async with board.session() as session:
        found = (await session.scalars(select(KanbanCard.owner_id).order_by(KanbanCard.created_at.desc()).limit(1))).first()
    return str(found) if found else None


async def ask_free_models(prompt: str, *, system: str | None = None, owner: Any = None, project_id: Any = None,
                          check: Callable[[str], Any] | None = None, timeout: float | None = None,
                          max_tokens: int = MAX_OUTPUT_TOKENS, difficulty: str = "light",
                          failed: dict[tuple[str, str], str] | None = None,
                          image: Any = None) -> tuple[str, tuple[str, str]]:
    """最初に使えた無料モデルの答えと、そのモデル。``check`` が例外を出した答えは使わない。

    ``failed`` はもう駄目だったモデルと理由。ここにあるモデルは飛ばし、今回駄目だったモデルを足す。
    """
    board = running_board()
    if board is None:
        raise NoModelAnswered([])
    from .automation_platform.direct import DirectExecutionError, generate_text
    from .outbound_privacy_service import current_effective_privacy_mode
    from .turn_context import get_turn_context

    owner = str(owner or get_turn_context().user_id or await _board_owner(board) or "")
    if not owner:
        raise NoModelAnswered([])

    def valid(text: str) -> None:
        try:
            if check:
                check(text)
        except Exception as error:
            raise ValueError("unusable answer") from error

    agent, _revision = await board._assignees.agent(board.config, owner)
    attempts: dict[str, dict[str, int]] = {}
    failed = {} if failed is None else failed
    reasons: list[str] = []
    try:
        result = await generate_text(
            board, owner, agent, str(project_id) if project_id else None, system or SYSTEM_PROMPT, prompt,
            local_only=current_effective_privacy_mode(board.config) == "local_only",
            difficulty=difficulty, max_characters=1_000_000, max_input=1_000_000, validate_output=valid if check else None,
            timeout_seconds=timeout, max_output_tokens=max_tokens, skip_models=set(failed), image=image,
            route_attempts=attempts)
    except DirectExecutionError as error:
        raise NoModelAnswered(reasons, retryable=error.code in {
            "automation_free_model_unavailable", "generation_timeout",
        }) from error
    finally:
        for key, outcomes in attempts.items():
            if "completed" not in outcomes:
                name, reason = key.rsplit("/", 1)[0], _REASONS.get(next(iter(outcomes)), "提供元のエラー")
                reasons.append(f"{name}: {reason}")
                provider, _, model_id = name.partition("/")
                failed[provider, model_id] = reason
    model = (str(result["model"]["provider"]), str(result["model"]["model"]))
    logger.info("次の無料モデルが応答しました model=%s/%s", *model)
    return result["text"], model


def client_for_route(config: Any, route: dict[str, Any]) -> Any:
    """1つの経路のモデルだけで動く、使い捨てのクライアント。"""
    from ..assistant.conversation_title_events import _provider_model_config_keys
    from ..llm.manager import create_llm_client
    from ..llm.response_model_effort import apply_response_model_effort
    from ..llm.route_billing import apply_route_billing

    provider = str(route.get("provider") or "").strip()
    model = str(route.get("model") or "").strip()
    # edition:personal begin free-team
    if route.get("kind") == "pool":
        provider, model = "routing-profile", "free-team"
    # edition:personal end free-team
    effort = str(route.get("effort") or "").strip()
    cloned = copy.copy(config)
    cloned.config = copy.deepcopy(config.config)
    cloned.set("llm_provider", provider)
    cloned.set("llm_model", model)
    cloned.set("response_model_selection_active", True)
    # edition:personal begin free-team
    if route.get("kind") == "pool":
        cloned.set("free_team.pool_id", route["pool_id"])
    # edition:personal end free-team
    for key in _provider_model_config_keys(provider):
        cloned.set(key, model)
    if effort:
        apply_response_model_effort(cloned, provider, model, effort)
    return create_llm_client(apply_route_billing(cloned, route))


async def ask_client(client: Any, prompt: str, *, system: str | None = None, max_tokens: int | None = None) -> str:
    """履歴も道具も使わずに、そのクライアントへ一度だけ頼む。"""
    plain = getattr(client, "generate_plain_text_async", None)
    if callable(plain):
        accepted = inspect.signature(plain).parameters
        options: dict[str, Any] = {}
        if system is not None and "system_prompt" in accepted:
            options["system_prompt"] = system
        if max_tokens is not None and "max_tokens" in accepted:
            options["max_tokens"] = max_tokens
        return str(await plain(prompt, **options) or "")
    respond = getattr(client, "generate_response_async", None)
    if callable(respond):
        return str(await respond(prompt) or "")
    return str(await asyncio.to_thread(client.generate_response, prompt, stream=False) or "")


async def answer(prompt: str, *, first: Callable[[str], Awaitable[Any]] | None, model: tuple[str, str] = ("", ""),
                 check: Callable[[str], Any] | None = None, first_timeout: float | None = None,
                 **free: Any) -> tuple[str, tuple[str, str]]:
    """``first``（用途の最初のモデル）に頼み、駄目なら次の無料モデルへ回す。答えと、答えたモデルを返す。

    ``free`` は ``ask_free_models`` の引数。どれも答えなければ、最初のモデルの失敗をそのまま伝える。
    """
    from ..jobs.executors.api_llm import client_failure_class
    from ..llm.generation_cancellation import GenerationCancelled
    from .outbound_privacy_service import PrivacyError

    async def ask_first() -> str:
        assert first is not None
        text = str(await asyncio.wait_for(first(prompt), first_timeout) or "")
        if client_failure_class(text) is not None:
            raise RuntimeError("the selected model returned no answer")
        return text

    failure: Exception | None = None
    waits = first is not None and resting(model)
    if first is not None and not waits:
        try:
            text = await ask_first()
        except (GenerationCancelled, PrivacyError):
            raise
        except Exception as error:
            logger.warning("最初のモデルが応答できないため、次の無料モデルへ回します model=%s/%s error=%s",
                           *model, type(error).__name__)
            rest(model)
            failure = error
        else:
            answered(model)
            try:
                if check:
                    check(text)
                return text, model
            except Exception as error:
                failure = error
    try:
        return await ask_free_models(prompt, check=check, failed={model: ""}, **free)
    except (GenerationCancelled, PrivacyError):
        raise
    except Exception as error:
        logger.warning("無料モデルでも応答できませんでした: %s", error if isinstance(error, NoModelAnswered) else type(error).__name__)
        if failure is not None:
            raise failure
        if not waits or (free.get("timeout") is None and isinstance(error, NoModelAnswered) and error.retryable):
            raise
    text = await ask_first()
    if check:
        check(text)
    answered(model)
    return text, model


class FallbackClient:
    """クライアントを受け取る用途へ渡す包み。文章生成だけを ``answer`` に通し、ほかは元のクライアントのまま。"""

    def __init__(self, client: Any, *, check: Callable[[str], Any] | None = None,
                 first_timeout: float | None = None, **free: Any) -> None:
        self.__dict__.update(_first=client, _check=check, _first_timeout=first_timeout, _free=free)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.__dict__["_first"], name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self.__dict__["_first"], name, value)

    async def generate_plain_text_async(self, prompt: str, *, system_prompt: str | None = None,
                                        max_tokens: int | None = None) -> str:
        client = self.__dict__["_first"]
        free = dict(self.__dict__["_free"])
        free.setdefault("timeout", FREE_TIMEOUT_SECONDS)
        free.setdefault("owner", getattr(client, "session_user_id", None))
        free.setdefault("project_id", getattr(client, "current_project_id", None))
        text, _model = await answer(
            prompt, model=model_of(client), check=self.__dict__["_check"], system=system_prompt,
            first=lambda text: ask_client(client, text, system=system_prompt, max_tokens=max_tokens),
            first_timeout=self.__dict__["_first_timeout"], **free)
        return text
