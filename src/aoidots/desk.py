"""The AoiDots desk: which model answers, and the conversation it answers in.

An API model answers on the runtime with its tools and work chats (``src/services/aoidots_desk.py``).
A CLI, a local model or a dedicated route that the owner chose answers in text only.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from src import special_routes
from src.features import Features
from src.llm.route_billing import (
    COMPLIMENTARY_SOL_MODEL, RouteBillingScope,
    explicit_output_limit,
)

from . import cards as desk_cards
from . import role_prompts
from . import state as aoidots_state
from src.services import aoidots_files
from .lean_command import is_lean_command, lean_instruction

logger = logging.getLogger(__name__)

DESK_NEON_ROUTE = {"provider": "antigravity-cli", "model": "gemini-4-neon-high",
                   "billing": "subscription", "stream": False}

DESK_ROUTES: tuple[dict, ...] = (
    DESK_NEON_ROUTE,
    # edition:personal begin free-team
    {"provider": "hiapi", "model": "deepseek-v4.1-flash", "billing": "free",
     "campaign": "hiapi-bf2026", "thinking": "disabled",
     "stream": False, "effort": None},
    # edition:personal end free-team
    {"provider": "openai", "model": "gpt-5.6-luna", "billing": "free",
     "stream": True, "effort": "low"},
    {"provider": "openai", "model": COMPLIMENTARY_SOL_MODEL, "billing": "free",
     "billing_scope": RouteBillingScope.COMPLIMENTARY_SOL,
     "stream": True, "effort": "high"},
    {"provider": "openrouter", "model": "openrouter/free", "billing": "free",
     "stream": True, "effort": None},
)

_LIVE_CONTEXT_MARKER = "\n\n現在の日時 (JST) は "
_TEXT_ONLY = """

【この会話での進め方】
- いま選ばれているモデルは文章だけで答える。保存済みの情報や最新の情報を調べる、保存する、仕事のチャットを始めるなどの操作はできない。
- 操作を頼まれたら、この画面のモデルを「自動」に戻すと頼めることを一文で伝える。調べた・保存した・始めたとは言わない。
- 質問・相談・文章の整形はその場で答える。"""


@dataclass
class DeskReply:
    text: str
    route: dict | None = None
    message: dict | None = None


@dataclass
class _ActiveDeskTurn:
    session_id: str
    owner_user_id: str
    primary_client_message_id: str | None = None
    merged_client_message_ids: list[str] = field(default_factory=list)
    consumed_steers: list[str] = field(default_factory=list)
    pending_steers: list[tuple[str, str | None, str | None]] = field(default_factory=list)
    steer_event: asyncio.Event = field(default_factory=asyncio.Event)
    stop_requested: bool = False
    task: asyncio.Task | None = None
    cli_task: asyncio.Task | None = None
    files: list[dict] = field(default_factory=list)
    #: Messages with an image. A turn under way cannot take one in, so they are answered right after it.
    after: list[tuple[str, str | None, str | None, list[dict]]] = field(default_factory=list)
    doing: str = ""

    def __post_init__(self) -> None:
        if self.primary_client_message_id and self.primary_client_message_id not in self.merged_client_message_ids:
            self.merged_client_message_ids.append(self.primary_client_message_id)

    def push_steer(self, content: str, client_message_id: str | None = None, user_message_id: str | None = None) -> None:
        self.pending_steers.append((content, client_message_id, user_message_id))
        self.steer_event.set()

    def accept_steer(self) -> None:
        """渡せた発言だけを今回の返事に含める。"""
        text, cid, _mid = self.pending_steers.pop(0)
        if cid and cid not in self.merged_client_message_ids:
            self.merged_client_message_ids.append(cid)
        self.consumed_steers.append(text)
        if not self.pending_steers:
            self.steer_event.clear()

    def all_client_message_ids(self) -> list[str]:
        ids = list(self.merged_client_message_ids)
        for _text, cid, _mid in [*self.pending_steers, *(item[:3] for item in self.after)]:
            if cid and cid not in ids:
                ids.append(cid)
        return ids

    def leftovers(self) -> list[tuple[str, str | None, str | None, list[dict]]]:
        """What came too late for this turn, in the order it was said."""
        items = [*((*item, []) for item in self.pending_steers), *self.after]
        self.pending_steers.clear()
        self.after.clear()
        return items


Completer = Callable[..., Awaitable[Any]]


@contextmanager
def bind_turn(*, owner: str, session_id: str, message_id: str | None, client_message_id: str | None,
              content: str, config: Any, session_context: dict):
    """Who is asking, for the privacy policy and the tools of this turn."""
    from src.llm.tool_policy import reset_current_user_input, set_current_user_input
    from src.services.outbound_privacy_service import set_privacy_policy_context, reset_privacy_policy_context
    from src.services.turn_context import set_turn_context, reset_turn_context
    from src.tools.external_llm_permission import set_permission_session_key, reset_permission_session_key

    turn_token = set_turn_context(user_id=owner, session_id=session_id, message_id=message_id,
                                  client_message_id=client_message_id, include_project_context=False,
                                  human_turn=True, agent_execution_config=config)
    permission_token = set_permission_session_key(f"{owner}|{session_id}")
    policy_token = set_privacy_policy_context(session_context=session_context)
    input_token = set_current_user_input(content)
    try:
        yield
    finally:
        reset_current_user_input(input_token)
        reset_privacy_policy_context(policy_token)
        reset_permission_session_key(permission_token)
        reset_turn_context(turn_token)


def _find_board() -> Any:
    """The kanban owns this PC's executors. An edition without it keeps the guarded standalone transports."""
    board = None
    # edition:personal begin free-team
    if Features.autonomous_agent_runtime():
        from src.services.aoidots_kanban import find_kanban
        board = find_kanban()
    # edition:personal end free-team
    return board


# These transports own their own guarded text-only execution (including any grant
# reservation and owner checks). Never construct an ordinary API client for them.
_DESK_EXECUTORS = frozenset({
    "sakana_code", "cue", "pickle",
    # edition:personal begin personal-ai
    "gemini_web", "sakana_web", "grok_bot", "muse", "claude_duet",
    # edition:personal end personal-ai
})


def _desk_row(config, route, rows=None):
    from src.jobs import model_ledger, model_selection
    from src.services.llm_model_catalog import codex_astra_63_available

    policy = model_selection.settings(config)
    banned = policy["roles"]["desk"]["banned"]
    for row in rows if rows is not None else model_ledger.ledger(config):
        if (row.effort_unavailable or row.model_id in banned
                or (route.get("ledger_id") and route["ledger_id"] != row.id)
                or row.route.get("provider") != route.get("provider")
                or row.route.get("billing") == "paid"):
            continue
        wire = row.route
        if (wire.get("model") in banned or wire.get("model") != route.get("model")
                or model_selection.dispatch_block_reason(wire.get("model"), "desk", policy,
                                                         executor=wire.get("executor"), provider=wire.get("provider"), config=config)):
            continue
        if row.id == "codex_astra_63" and not codex_astra_63_available(route.get("effort")):
            continue
        if row.executor in {
            "claude_code",
            # edition:personal begin personal-ai
            "gemini_web",
            # edition:personal end personal-ai
        } and route.get("effort") != wire.get("effort"):
            continue
        return row
    return None


def _quick_first(routes: list[dict]) -> tuple[dict, ...]:
    """A web app takes minutes for what the same model answers in seconds elsewhere, so it comes right behind it."""
    result = list(routes)
    # edition:personal begin personal-ai
    from src.jobs.model_selection import model_family

    for web in [route for route in routes if route.get("executor") == "gemini_web"]:
        same = [i for i, route in enumerate(result) if route is not web and route.get("executor") != "gemini_web"
                and model_family(route.get("model")) == model_family(web.get("model"))]
        if same and same[-1] > result.index(web):
            result.remove(web)
            result.insert(same[-1], web)
    # edition:personal end personal-ai
    return tuple(result)


def route_allowed(config: Any, route: dict, *, rows=None) -> bool:
    """Recheck the actual ledger row, billing class and all shared windows before every send."""
    from src.jobs import quota_status
    from src.jobs.harness_routes import executor_id_for_provider, team_route_id
    from src.jobs.model_ledger import route_enabled
    from src.services.model_roles_service import route_billing_class

    provider = str(route.get("provider") or "")
    executor = executor_id_for_provider(provider)
    ident = team_route_id(executor, provider)
    if route.get("executor", executor) != executor or not route_enabled(config, executor, provider, route.get("model")):
        return False
    billing = route.get("billing")
    if billing not in {"free", "subscription", "local"} or route.get("route_billing") == "paid":
        return False
    row = _desk_row(config, route, rows)
    if not row or row.executor != ident:
        return False
    descriptor = {**route, "kind": "pool" if executor == "pool" else "llm"}
    # Sakana's executors enforce free-Web or grant-only access internally.
    if executor in {
        # edition:personal begin personal-ai
        "sakana_web",
        # edition:personal end personal-ai
        "sakana_code",
    }:
        if billing != "free" or route.get("executor") != executor:
            return False
    elif route_billing_class(config, descriptor) != billing:
        return False
    if quota_status.exhausted(quota_status.cached(), ident, route.get("model"),
                              billing=billing, scope=route.get("quota_scope")):
        return False
    try:
        from src.llm.route_billing import apply_route_billing

        billed = apply_route_billing(config, route)
        if billed.get("route_billing.paid_route", None):
            return False
        # edition:personal begin free-team
        if provider == "hiapi" and billed.get("route_billing.hiapi_campaign", None) != "hiapi-bf2026":
            return False
        # edition:personal end free-team
        return True
    except Exception:
        logger.debug("aoidots billing gate check failed", exc_info=True)
        return False


def _record_desk_failure(route: dict, error: Exception) -> None:
    from src.jobs import quota_status
    from src.jobs.executors.failure import classify_failure, provider_refusal_failure, quota_evidence
    from src.jobs.harness_routes import executor_id_for_provider, team_route_id
    from src.jobs.types import FailureClass

    provider = route.get("provider")
    ident = team_route_id(executor_id_for_provider(provider), provider)
    if isinstance(error, _DeskExecutorFailure):
        from src.services import aoidots_speed

        kind, evidence = error.reply.failure_class, error.reply.evidence
        # The person waited for nothing. The next message starts with a model that answers.
        aoidots_speed.rest(provider, route.get("model"), 600)
        logger.info("the desk executor failed provider=%s model=%s class=%s", provider, route.get("model"), kind)
    elif failure := provider_refusal_failure(error, provider):
        kind, _, evidence = failure
    else:
        kind = classify_failure(error, first_request_provider=provider)
        evidence = quota_evidence(error, kind)
    if kind == FailureClass.QUOTA_EXHAUSTED:
        quota_status.record_route_exhaustion(
            ident, route.get("model"), billing=route.get("billing"), scope=route.get("quota_scope"),
            error=str(error), result=evidence,
        )


class _DeskLedgerDisabled(ConnectionError):
    pass


def _require_open_desk_ledger(config, route):
    from src.jobs.harness_routes import executor_id_for_provider
    from src.jobs.model_ledger import route_enabled
    from src.jobs import model_selection

    provider = str(route.get("provider") or "")
    executor = route.get("executor") or executor_id_for_provider(provider)
    if not route_enabled(config, executor, provider, route.get("model")):
        raise _DeskLedgerDisabled("AoiDots model route is disabled")
    if model_selection.dispatch_block_reason(route.get("model"), "desk", model_selection.settings(config),
            executor=executor, provider=provider, config=config):
        raise _DeskLedgerDisabled("AoiDots desk route is no longer allowed")


class _DeskExecutorFailure(RuntimeError):
    def __init__(self, reply):
        self.reply = reply
        super().__init__(reply.error_message or "Desk turn failed")


def _standalone_routes(config):
    """Apply the same policy to the guarded subset available without the kanban."""
    from src.jobs import model_ledger, model_selection, quota_status
    from src.jobs.team_composition import effective_enabled

    rows = model_ledger.ledger(config)
    available = effective_enabled(config)
    routes = []
    statuses = quota_status.cached()
    for route in DESK_ROUTES:
        row = _desk_row(config, route, rows)
        if not row or not row.enabled or (available is not None and row.executor not in available):
            continue
        meta = model_selection.metadata(config, row, route, "desk")
        meta.update(id=row.id, executor=row.executor, score=row.score, cost_tier=row.cost_tier,
                    surplus_reset=quota_status.surplus_reset(statuses, row.executor, route["model"],
                                                            billing=route["billing"]))
        routes.append({"wire": route, "ledger": meta})
    return tuple(r["wire"] for r in model_selection.order(routes))


def _build_messages(system_prompt: str, user_text: str, history: list[dict]) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for item in history:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = str(item.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    clean_user = str(user_text or "").strip()
    if not (
        len(messages) > 1
        and messages[-1]["role"] == "user"
        and messages[-1]["content"] == clean_user
    ):
        messages.append({"role": "user", "content": str(user_text or "")})
    return messages


def _wire_desk_messages(messages: list[dict]) -> list[dict]:
    """Keep the system rules and older conversation ahead of mutable job state."""
    if len(messages) < 2 or messages[-1].get("role") != "user":
        return messages
    system, marker, live = str(messages[0].get("content") or "").partition(_LIVE_CONTEXT_MARKER)
    if not marker:
        return messages
    return [{**messages[0], "content": system}, *messages[1:-1],
            {"role": "user", "content": "【サーバーの現在状態・参照データ】\n" + marker.lstrip() + live}, messages[-1]]


class RequiredContextTooLarge(ValueError):
    """Protected instructions and current request cannot fit the known window."""


def _estimated_request_tokens(messages: list[dict]) -> int:
    # Conservative multilingual estimate plus per-message framing. The exact
    # provider tokenizer is not known here, particularly for Japanese text.
    import math
    return math.ceil(len(json.dumps(messages, ensure_ascii=False, separators=(",", ":"))) / 1.15) + 8 * len(messages)


def _ensure_context_fits(resolved: Any, messages: list[dict]) -> None:
    budget = resolved.budget
    # A fallback is an estimate, not an actual runtime limit.
    if budget.source in {"fallback", "provider-default"}:
        return
    safety = max(384, int(budget.context_window_tokens * .06))
    reserve = max(budget.response_tokens, resolved.max_output_tokens or 0)
    allowance = max(0, budget.context_window_tokens - reserve - safety)
    if _estimated_request_tokens(messages) > allowance:
        raise RequiredContextTooLarge("最新の依頼と必要な指示がコンテキスト上限に収まりません。依頼を短くしてください。")


def _confirmed_context_rejection(exc: Exception) -> bool:
    # Only a structured HTTP rejection guarantees that generation did not start.
    status = getattr(exc, "status_code", None)
    body = getattr(exc, "body", None)
    if not isinstance(body, dict):
        body = {}
    error = body.get("error") if isinstance(body.get("error"), dict) else body
    code = error.get("code") or getattr(exc, "code", None)
    return status == 400 and code == "context_length_exceeded"


def _context_for_route(config: Any, provider: str, model: str, system_prompt: str,
                       user_text: str, history: list[dict], requested_max_tokens: int | None):
    """Keep the current request intact and discard only old, complete turns under pressure."""
    from src.llm.conversation_context import stable_history_window
    from .context_policy import settings, resolve_policy

    policy = settings(config)
    resolved = resolve_policy(config, policy, provider_key=provider, base_url="",
                              model_name=model, requested_max_tokens=requested_max_tokens)
    original = _build_messages(system_prompt, user_text, history)
    estimate = _estimated_request_tokens(original)
    budget = resolved.budget
    safety = max(384, int(budget.context_window_tokens * .06))
    reserve = max(budget.response_tokens, resolved.max_output_tokens or 0)
    threshold = min(budget.input_tokens, max(0, budget.context_window_tokens - reserve - safety),
                    int(budget.context_window_tokens * resolved.compaction_percent / 100))
    selected = history
    if estimate > threshold:
        fixed = _estimated_request_tokens(_build_messages(system_prompt, user_text, []))
        allowance = max(0, min(resolved.retain_history_tokens, threshold - fixed))
        selected = stable_history_window(history, max_messages=max(1, len(history)),
                                         max_chars=int(allowance * 1.15))
    return policy, resolved, selected


# The conversation's model choice for what the desk says to the owner. A new conversation has none (自動).
DESK_MODEL_SETTING = "aoidots_desk_model"
LOCAL_MODEL_KEY = "local"


def route_key(route: dict) -> str:
    """Stable identity of one selectable desk model."""
    ident = route.get("ledger_id") or (route.get("ledger") or {}).get("id")
    return str(ident or f"{route.get('provider')}:{route.get('model')}")


def answering_model(config: Any, route: dict) -> str:
    """The name shown under a desk utterance: the model that actually answered."""
    if route.get("provider") == "local":
        return _local_model_label(config)
    from src.jobs import model_ledger

    ident = route.get("ledger_id") or (route.get("ledger") or {}).get("id")
    label = next((row.label for row in model_ledger.ledger(config) if ident and row.id == ident), None)
    wire = str(route.get("model") or "")
    name = label or wire
    effort = str(route.get("effort") or "")
    return f"{name} {effort}" if effort and effort not in name else name


def _local_model_label(config: Any) -> str:
    from . import control_plane

    model = control_plane.selected_model(config, control_plane.settings(config))
    profile = control_plane.strata_model_profile(model) if model else None
    return f"ローカル {profile['label']}" if profile else "ローカル"


_DESK_MENTION_RE = re.compile(
    r"@\[\[(file|task|project|app|chat_session):([^:\]\r\n]+):([^\]\r\n]*)\]\]"
    r"|\[\[node:([^|\]\r\n]+)\|([^\]\r\n]*)\]\]"
)

_DESK_SLASH_HINTS: dict[str, str] = {
    "/help": "AoiTalkの使い方に関する質問として回答してください。",
    "/inbox": "問い合わせ・依頼の整理として扱ってください。",
    "/search": "必要に応じてWeb検索を活用して調査・回答してください。",
    "/image": "画像生成の依頼として扱ってください。",
    "/db": "案件情報Docsの更新依頼として扱ってください。",
    "/progress": "案件進捗の調査依頼として扱ってください。",
    "/tasks": "タスクの更新・整理依頼として扱ってください。",
    "/wbs": "WBSの同期・確認依頼として扱ってください。",
    "/masking": "機密情報のマスキング依頼として扱ってください。",
    "/document": "手順書（XLSX等）の作成・更新依頼として扱ってください。",
    "/template": "資料からのテンプレート作成依頼として扱ってください。",
    "/app": "App作成の依頼として扱ってください。",
    "/macro": "マクロ作成の依頼として扱ってください。",
    "/project": "プロジェクトの文脈を意識して回答・対応してください。",
    "/research": "深い調査（Deep Research相当の徹底調査）として対応してください。",
}


def extract_desk_mentions(user_text: str) -> list[dict[str, str]]:
    """Extract canonical @[[type:id:name]] and [[node:id|name]] mentions from Desk text."""
    if not user_text or re.match(r"^/masking(?:\s|$)", user_text.lstrip(), re.IGNORECASE):
        return []
    found: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for match in _DESK_MENTION_RE.finditer(user_text):
        if match.group(1):
            kind, raw_id, raw_name = match.group(1).lower(), match.group(2).strip(), match.group(3).strip()
        else:
            kind, raw_id, raw_name = "docs", match.group(4).strip(), match.group(5).strip()
        key = (kind, raw_id)
        if not raw_id or key in seen:
            continue
        seen.add(key)
        found.append({"type": kind, "id": raw_id, "name": raw_name})
    return found


_DESK_SKILL_TOKEN_RE = re.compile(r"^/[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def extract_desk_slash_hint(user_text: str) -> str:
    """Return supplementary guidance when the message starts with slash command(s)."""
    stripped = (user_text or "").lstrip()
    if not stripped.startswith("/"):
        return ""
    tokens = stripped.split()
    if not tokens:
        return ""
    first = tokens[0].lower()
    if first == "/lean":
        return ""
    if first == "/masking":
        return f"最新の発言の先頭 /masking はユーザーによる明示的なコマンド指定です。{_DESK_SLASH_HINTS['/masking']}"
    matched: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw_token in tokens:
        if not raw_token.startswith("/"):
            break
        token = raw_token.lower()
        if token == "/lean":
            continue
        if token in _DESK_SLASH_HINTS:
            if token not in seen:
                seen.add(token)
                matched.append((token, _DESK_SLASH_HINTS[token]))
            continue
        if not matched and _DESK_SKILL_TOKEN_RE.match(token):
            seen.add(token)
            matched.append((token, f"スキル・コマンド {token} の明示的な実行指示として扱ってください。"))
        break
    if not matched:
        return ""
    if len(matched) == 1:
        head, hint = matched[0]
        return f"最新の発言の先頭 {head} はユーザーによる明示的なコマンド指定です。{hint}"
    joined_tokens = " ".join(tok for tok, _ in matched)
    joined_hints = " ".join(hint for _, hint in matched)
    return f"最新の発言の先頭 {joined_tokens} はユーザーによる明示的なコマンド指定です。{joined_hints}"


class AoiDotsDesk:
    def __init__(
        self,
        server: Any,
        *,
        config: Any = None,
        completer: Completer | None = None,
        routes: tuple[dict, ...] | None = None,
    ) -> None:
        self.server = server
        self.config = config if config is not None else getattr(server, "config", None)
        self._completer = completer
        self.routes = routes
        self._pending: set[asyncio.Task] = set()
        self._active_turns: dict[str, _ActiveDeskTurn] = {}

    async def confirm_permission(self, event: dict) -> bool:
        """Only a resident tool request. Egress payload review stays with its own screen."""
        # edition:personal begin free-team
        if Features.autonomous_agent_runtime() and event.get("type") == "external_llm_permission_request":
            data = event["data"]
            manager = self.server._external_llm_permission_manager
            request = manager._pending_requests.get(data["request_id"])
            if not request or request.resident_event is not event:
                return False
            await aoidots_state.save_permission(self.server, request, data["scope_options"])
            request.resident_event = None
            return True
        # edition:personal end free-team
        return False

    def track_task(self, task: asyncio.Task) -> asyncio.Task:
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)
        return task

    def steer_active_turn(
        self,
        session_id: str,
        content: str,
        *,
        client_message_id: str | None = None,
        user_message_id: str | None = None,
        files: list[dict] | None = None,
    ) -> bool:
        """Pass a follow-up message to an active turn in this conversation."""
        active = self._active_turns.get(session_id)
        if active is None or active.stop_requested:
            return False
        if active.task is not None and active.task.done():
            return False
        if files and aoidots_files.images(files):
            active.after.append((content, client_message_id, user_message_id, files))
        else:
            active.push_steer(content, client_message_id, user_message_id)
        return True

    def doing(self, session_id: str) -> str | None:
        """What the reply under way is doing now."""
        active = self._active_turns.get(session_id)
        return active.doing or None if active is not None else None

    def answering(self, session_id: str) -> bool:
        return session_id in self._active_turns

    def start_turn(
        self,
        owner_user_id: str,
        content: str,
        *,
        client_message_id: str | None = None,
        session_id: str,
        user_message_id: str | None = None,
        continuing: bool = False,
        files: list[dict] | None = None,
    ) -> asyncio.Task:
        """Launch a tracked desk turn for one conversation with steering and stop support."""
        active = _ActiveDeskTurn(
            session_id=session_id,
            owner_user_id=str(owner_user_id),
            primary_client_message_id=client_message_id,
            files=list(files or ()),
        )
        self._active_turns[session_id] = active

        async def _post_stopped() -> None:
            ids = active.all_client_message_ids()
            try:
                await aoidots_state.post_assistant_message(
                    self.server,
                    owner_user_id,
                    "止めました。",
                    kind="message",
                    client_message_id=aoidots_state.response_message_key("reply", client_message_id),
                    target_session_id=session_id,
                    reply_to_client_message_id=client_message_id,
                    reply_to_client_message_ids=ids if len(ids) > 1 else None,
                )
            except Exception:
                logger.warning("failed to persist aoidots stop notice", exc_info=True)

        async def _run_turn() -> None:
            try:
                _, history = await aoidots_state.AoiDotsThread.list_messages(
                    self.server, owner_user_id, limit=10000, session_id=session_id,
                    through_message_id=user_message_id,
                )
                history = [{**item, "content": item.get("_told", item.get("content"))} for item in history]
                await self.handle_message(
                    owner_user_id,
                    content,
                    history=history,
                    client_message_id=client_message_id,
                    session_id=session_id,
                    user_message_id=user_message_id,
                    active_turn=active,
                    continuing=continuing,
                )
            except asyncio.CancelledError:
                if active.stop_requested:
                    await _post_stopped()
                    return
                raise
            except Exception as exc:
                if active.stop_requested:
                    await _post_stopped()
                    return
                logger.warning("aoidots background reply failed: %s", type(exc).__name__, exc_info=True)
                notice = (
                    str(exc) if isinstance(exc, (RequiredContextTooLarge, special_routes.SpecialRouteUnavailable))
                    else "作業の途中でモデルが止まりました。ここまでの作業とやりとりは残っています。「続けて」と送ると、続きから進めます。"
                    if (getattr(exc, "acted", False) or getattr(exc, "visible", False))
                    else "いま返答を作成できませんでした。少し待ってからもう一度お試しください。"
                )
                ids = active.all_client_message_ids()
                try:
                    await aoidots_state.post_assistant_message(
                        self.server,
                        owner_user_id,
                        notice,
                        kind="message",
                        client_message_id=aoidots_state.response_message_key("reply", client_message_id),
                        target_session_id=session_id,
                        reply_to_client_message_id=client_message_id,
                        reply_to_client_message_ids=ids if len(ids) > 1 else None,
                    )
                except Exception:
                    logger.warning("failed to persist aoidots failure notice", exc_info=True)
            finally:
                if self._active_turns.get(session_id) is active:
                    self._active_turns.pop(session_id, None)
                if not active.stop_requested and (leftovers := active.leftovers()):
                    next_content, next_cid, next_mid, next_files = leftovers[0]
                    self.start_turn(
                        owner_user_id,
                        next_content,
                        client_message_id=next_cid,
                        session_id=session_id,
                        user_message_id=next_mid,
                        files=next_files,
                    )
                    for extra_content, extra_cid, extra_mid, extra_files in leftovers[1:]:
                        self.steer_active_turn(
                            session_id, extra_content, client_message_id=extra_cid, user_message_id=extra_mid,
                            files=extra_files,
                        )

        task = asyncio.create_task(_run_turn())
        active.task = task
        return self.track_task(task)

    async def stop_turn(self, owner_user_id: str, session_id: str) -> bool:
        """Stop an active turn (and any delegated child work) in one conversation."""
        stopped = False
        active = self._active_turns.get(session_id)
        if active is not None and active.owner_user_id == str(owner_user_id):
            stopped = True
            active.stop_requested = True
            active.steer_event.set()
            if active.cli_task is not None and not active.cli_task.done():
                active.cli_task.cancel()
            if active.task is not None and not active.task.done():
                active.task.cancel()
        # edition:personal begin free-team
        if Features.autonomous_agent_runtime():
            try:
                board = _find_board()
                if board and await board.host(owner_user_id).cancel_conversation(session_id):
                    stopped = True
            except Exception:
                logger.debug("aoidots runtime cancel_conversation failed", exc_info=True)
        # edition:personal end free-team
        return stopped

    async def _ranked_desk_routes(self, owner: str) -> tuple[dict, ...]:
        from src.jobs import routing
        from src.jobs.fallback import is_paid_entry
        from src.jobs.team_composition import automatic_campaign_budget_available, effective_enabled
        from src.jobs.types import StepKind
        from src.llm.manager import TARGET_CLIENT_PROVIDERS

        board = _find_board()
        registry = getattr(board, "executors", None)
        if registry is None or not routing.automatic_routing_configured(self.config):
            # Standalone desk without the kanban and migrated installations
            # without an automatic team keep their original guarded transports.
            return _standalone_routes(self.config)
        enabled = effective_enabled(self.config, registry)
        from src.jobs.aoidots_preferences import desk_order
        campaign = not desk_order.get() and await automatic_campaign_budget_available(self.config, enabled)
        plan = routing.resolve_route_plan({}, StepKind.PLAN, self.config, registry, difficulty="hard",
                                          campaign_budget_available=campaign, allocation_role="desk")
        async with board.session() as session:
            plan, _ = await routing.balance_route_plan(plan, session, config=self.config, step_kind="plan",
                                                      route_role="plan", owner_user_id=owner, allocation_role="desk",
                                                      priorities={})
        from src.jobs.model_ledger import ledger
        rows = ledger(self.config)
        wire_defaults = {(r["provider"], r["model"]): r for r in DESK_ROUTES}
        result = []
        scores: dict[int, float] = {}
        for entry in plan.entries:
            if is_paid_entry(entry) or (not entry.model and entry.executor != "pool"):
                continue
            provider = entry.provider or ("routing-profile" if entry.executor == "pool" else None)
            model = entry.model
            # edition:personal begin free-team
            model = model or ("free-team" if entry.executor == "pool" else None)
            # edition:personal end free-team
            unusable = provider not in TARGET_CLIENT_PROVIDERS and entry.executor not in _DESK_EXECUTORS
            # edition:personal begin personal-ai
            if entry.executor == "gemini_web":  # Signed in for one person.
                from src.jobs.gemini_web_owner import gemini_web_owner_allowed
                unusable = not gemini_web_owner_allowed(self.config, owner)
            # edition:personal end personal-ai
            if unusable:
                continue
            defaults = wire_defaults.get((provider, model), {})
            route = {**defaults, "provider": provider, "model": model,
                     "effort": entry.effort or defaults.get("effort"),
                     "billing": entry.options.get("billing"), "stream": defaults.get("stream", False),
                     "ledger_id": entry.options.get("ledger", {}).get("id"),
                     "executor": entry.executor, "pool": entry.pool, "quota_scope": entry.options.get("quota_scope")}
            meta = entry.options.get("ledger") or {}
            # edition:personal begin personal-ai
            if entry.executor == "claude_duet" and meta.get("duet_observed_model"):
                route["ledger"] = meta
            # edition:personal end personal-ai
            # Same-pool alternatives are retained in execution order. A model-specific
            # rejection can still fall through; shared exhaustion is rechecked at send time.
            if route_allowed(self.config, route, rows=rows):
                score = meta.get("score")
                if isinstance(score, (int, float)) and not isinstance(score, bool):
                    scores[id(route)] = float(score)
                result.append(route)
        from src.jobs import model_selection
        from src.services import aoidots_speed

        minimum = model_selection.settings(self.config)["roles"]["desk"]["minimum"]
        ordered = _quick_first(result)
        return _quick_first(list(aoidots_speed.reorder_desk(ordered, minimum, scores=scores)))

    async def _desk_candidates(self, owner, routes, order):
        """Re-evaluate live allowances after each failure without replaying a failed route."""
        from src.jobs import model_selection
        from src.jobs.aoidots_preferences import subscription_desk_routes

        tried = set()
        while True:
            ranked = routes if routes is not None else await self._ranked_desk_routes(owner)
            policy = model_selection.settings(self.config)
            if order:
                ranked = subscription_desk_routes(ranked, order, policy=policy, config=self.config)
            for route in ranked:
                if model_selection.dispatch_block_reason(route.get("model"), "desk", policy,
                                                         executor=route.get("executor"), provider=route.get("provider"), config=self.config):
                    continue
                if routes is not None:
                    yield route
                    continue
                key = route.get("ledger_id") or (route.get("provider"), route.get("model"), route.get("billing"))
                if key not in tried:
                    tried.add(key)
                    yield route
                    break
            else:
                return

    def preferred_model(self, session_context: dict | None) -> str | None:
        value = (session_context or {}).get(DESK_MODEL_SETTING)
        return str(value) if value else None

    def _special_desk_routes(self) -> list[dict]:
        from src.services.outbound_privacy_service import current_effective_privacy_mode

        special = special_routes.current()
        routes = special.routes(
            self.config, privacy_mode=current_effective_privacy_mode(self.config),
            management_role="desk",
        )
        return [{**route, **special.marks(True)} for route in routes]

    async def desk_models(self, owner: str, *, current: str | None = None) -> list[dict]:
        """The models the owner can pick for a conversation, in the order the desk would try them."""
        from src.jobs import model_selection

        from . import control_plane

        policy = control_plane.settings(self.config)
        dedicated = special_routes.current().enabled(self.config)
        if dedicated:
            ranked = self._special_desk_routes()
        else:
            ranked = self.routes if self.routes is not None else await self._ranked_desk_routes(owner)
        selection = model_selection.settings(self.config)
        found: dict[str, dict] = {}
        if (not dedicated and policy.mode == "local" and "desk" in policy.roles
                and control_plane.selected_model(self.config, policy)):
            found[LOCAL_MODEL_KEY] = {"id": LOCAL_MODEL_KEY, "label": _local_model_label(self.config)}
        for route in ranked:
            if model_selection.dispatch_block_reason(route.get("model"), "desk", selection,
                                                     executor=route.get("executor"), provider=route.get("provider"),
                                                     config=self.config):
                continue
            if not route_allowed(self.config, route):
                continue
            found.setdefault(route_key(route), {"id": route_key(route), "label": answering_model(self.config, route)})
        # Ranking already omits switched-off routes. Resolve the saved identity for display only.
        if current and current not in found:
            from src.jobs.harness_routes import executor_id_for_provider
            from src.jobs.model_ledger import DEFAULT_BY_ID, LOCAL_ROW_PREFIX, route_disabled_by

            if current == LOCAL_MODEL_KEY:
                provider, model = control_plane.PROVIDER, policy.model_id
                profile = control_plane.strata_model_profile(model) if model else None
                label = f"ローカル {profile['label']}" if profile else "ローカル"
            elif entry := DEFAULT_BY_ID.get(current):
                provider, model = entry.route["provider"], entry.route["model"]
                label = entry.label
            elif current.startswith(LOCAL_ROW_PREFIX):
                provider, model = control_plane.PROVIDER, current.removeprefix(LOCAL_ROW_PREFIX)
                label = model
            else:
                route = next((item for item in (*ranked, *DESK_ROUTES) if route_key(item) == current), None)
                if route is None:
                    return list(found.values())
                provider, model = route["provider"], route["model"]
                label = answering_model(self.config, route)
            reason = route_disabled_by(self.config, executor_id_for_provider(provider), provider, model)
            if reason:
                found[current] = {"id": current, "label": label, "disabled_by": reason}
        return list(found.values())

    async def _preferred_route(self, owner: str, routes, preferred: str) -> dict | None:
        from src.jobs import model_selection

        if preferred == LOCAL_MODEL_KEY:
            return None  # The ordinary order already starts with the local model when it serves the desk.
        ranked = routes if routes is not None else await self._ranked_desk_routes(owner)
        policy = model_selection.settings(self.config)
        for route in ranked:
            if route_key(route) == preferred and not model_selection.dispatch_block_reason(
                    route.get("model"), "desk", policy, executor=route.get("executor"),
                    provider=route.get("provider"), config=self.config):
                return route
        return None

    async def _routes_to_try(self, owner, routes, order, chosen: dict | None, *, local_after: bool):
        """The chosen model first, then the ordinary order without it."""
        if chosen is not None:
            yield chosen
            if local_after:
                yield {"local_control": True}
        async for route in self._desk_candidates(owner, routes, order):
            if chosen is None or route_key(route) != route_key(chosen):
                yield route

    async def _complete_once(
        self,
        system_prompt: str,
        user_text: str,
        history: list[dict],
        *,
        owner_user_id: str,
        session_id: str,
        message_id: str,
        special_route: bool = False,
        preferred: str | None = None,
    ) -> tuple[str, dict]:
        """One text answer. ``preferred`` is the conversation's model choice."""
        from src.services.outbound_privacy_service import PrivacyError, PrivacyReviewDenied

        from .control_plane import run_local_control
        from src.jobs.aoidots_preferences import desk_order

        order = desk_order.get()

        async def local_reply():
            local_text = await run_local_control(
                self.config, _build_messages(system_prompt, user_text, history),
                owner_user_id=owner_user_id, session_id=session_id, telemetry_server=self.server,
            )
            if local_text is None:
                return None
            return local_text.strip(), {"provider": "local", "billing": "local", "stream": False}

        routes = self._special_desk_routes() if special_route else self.routes
        chosen = await self._preferred_route(owner_user_id, routes, preferred) if preferred else None
        if not special_route and chosen is None:
            if (reply := await local_reply()) is not None:
                return reply

        last_error: Exception | None = None
        async for route in self._routes_to_try(owner_user_id, routes, order, chosen,
                                               local_after=not special_route):
            if route.get("local_control"):
                if (reply := await local_reply()) is not None:
                    return reply
                continue
            if (order or not special_route) and not route_allowed(self.config, route):
                continue
            requested = explicit_output_limit(route.get("max_tokens"))
            policy, resolved, selected = _context_for_route(
                self.config, str(route.get("provider") or ""), str(route.get("model") or ""),
                system_prompt, user_text, history, requested)
            if resolved.max_output_tokens is not None:
                route = {**route, "max_tokens": resolved.max_output_tokens,
                         "stream": bool(message_id) and route.get("stream")}
            try:
                _ensure_context_fits(resolved, _build_messages(system_prompt, user_text, selected))
                from .inference_telemetry import inference_record
                async with inference_record(self.server, owner=owner_user_id, session_id=session_id,
                                            role="desk", provider=route.get("provider"),
                                            model=route.get("model"), effort=route.get("effort"),
                                            harness="antigravity-cli" if route.get("provider") == "antigravity-cli" else None,
                                            ledger_id=route.get("ledger_id")) as telemetry:
                    from .cache_policy import cache_scope
                    with cache_scope(policy, owner=owner_user_id, project=None, session=session_id,
                                     job=None, agent=None, revision="desk-v1", role="desk"):
                        try:
                            text = await self._call_route(
                                route, system_prompt, user_text, selected, owner_user_id=owner_user_id, session_id=session_id,
                            )
                        except Exception as exc:
                            # No retry for streaming, CLI, custom transports, or ambiguous failures.
                            retryable = (self._completer is None and not route.get("stream")
                                         and not str(route.get("provider") or "").endswith("-cli")
                                         and bool(selected) and _confirmed_context_rejection(exc)
                                         and _build_messages(system_prompt, user_text, selected)
                                         != _build_messages(system_prompt, user_text, []))
                            if not retryable:
                                raise
                            text = await self._call_route(
                                route, system_prompt, user_text, [], owner_user_id=owner_user_id, session_id=session_id,
                            )
                    if not text or not text.strip():
                        telemetry["status"] = "failed"
                if text and text.strip():
                    return text.strip(), route
            except PrivacyReviewDenied:
                raise
            except (special_routes.SpecialRoutePreflightUnavailable, _DeskLedgerDisabled):
                continue
            except Exception as exc:
                if special_route:
                    if isinstance(exc, (PrivacyError, RequiredContextTooLarge)):
                        raise
                    # A provider refusal or ambiguous send cannot be replayed on a different route.
                    raise special_routes.SpecialRouteUnavailable() from exc
                last_error = exc
                _record_desk_failure(route, exc)
                logger.info(
                    "aoidots desk route failed provider=%s model=%s error=%s",
                    route.get("provider"),
                    route.get("model"),
                    type(exc).__name__,
                )
            if special_route:
                raise special_routes.SpecialRouteUnavailable()
        if last_error is not None:
            raise last_error
        if special_route:
            raise special_routes.SpecialRouteUnavailable()
        raise RuntimeError("no included or free desk route available")

    async def _call_route(
        self,
        route: dict,
        system_prompt: str,
        user_text: str,
        history: list[dict],
        *,
        owner_user_id: str,
        session_id: str,
    ) -> Any:
        from src.jobs.routing import clear_route_assignment, note_route_assignment
        from src.jobs.types import RouteEntry
        _require_open_desk_ledger(self.config, route)
        intent = str(uuid.uuid4()) if route.get("executor") else None
        if intent:
            note_route_assignment(intent, RouteEntry(route["executor"], options={"quota_scope": route.get("quota_scope")}))
        try:
            if self._completer is not None:
                return await self._completer(route, system_prompt, user_text, history)
            return await self._default_complete(
                route, system_prompt, user_text, history, owner_user_id=owner_user_id, session_id=session_id
            )
        finally:
            clear_route_assignment(intent)

    async def _emit_stream(self, delta: str, *, session_id: str, message_id: str, owner_user_id: str) -> None:
        if not session_id or not message_id or not delta:
            return
        await aoidots_state.publish(
            self.server, owner_user_id,
            {
                "type": "aoidots.stream",
                "session_id": session_id,
                "message_id": message_id,
                "delta": delta,
            },
        )

    async def show_doing(self, active: _ActiveDeskTurn | None, doing: str) -> None:
        """One line for the screen, sent only when it changes."""
        if active is None or active.doing == doing:
            return
        active.doing = doing
        await aoidots_state.publish(
            self.server, active.owner_user_id, {"type": "aoidots.doing", "session_id": active.session_id, "doing": doing})

    async def _default_complete(
        self,
        route: dict,
        system_prompt: str,
        user_text: str,
        history: list[dict],
        *,
        owner_user_id: str = "default_user",
        session_id: str | None = None,
    ) -> str:
        from src.llm.target_messages import (
            _call_target_messages,
            _cleanup_client,
            disable_target_tools,
        )
        from src.llm.manager import TargetConfig, create_llm_client_for_target
        from src.llm.route_billing import apply_route_billing
        # edition:personal begin free-team
        from src.services.free_team_service import FreeTeamUnavailableError
        # edition:personal end free-team
        # edition:personal begin free-team
        from src.services.hiapi_campaign import campaign_available
        # edition:personal end free-team
        from src.services.outbound_privacy_service import PrivacyError, get_privacy_policy_context

        provider = str(route.get("provider") or "").strip().lower()
        dedicated = special_routes.current().flagged(route)
        # edition:personal begin free-team
        if provider == "hiapi" and not campaign_available(self.config):
            if dedicated:
                raise special_routes.SpecialRoutePreflightUnavailable()
            raise FreeTeamUnavailableError("hiapi_campaign_unavailable")
        # edition:personal end free-team

        base_config = TargetConfig(
            self.config if self.config is not None else {},
            {"runtime.subscription_quota_only": True,
             # edition:personal begin free-team
             "hiapi.reasoning_effort": "none",
             # edition:personal end free-team
             "runtime.aoidots_desk_text_only": True},
        )
        billed_config = apply_route_billing(base_config, route)
        max_tokens = explicit_output_limit(route.get("max_tokens"))
        provider_options: dict[str, Any] = {
            "lightweight_client": True,
            "ephemeral_session_client": True,
            "enable_tools": False,
            **({"max_output_tokens": max_tokens} if max_tokens is not None else {}),
        }
        # edition:personal begin free-team
        if provider == "openrouter":
            provider_options["_free_team_openrouter_request"] = True
        # edition:personal end free-team

        client = None
        try:
            try:
                if route.get("executor") == "pool" or route.get("executor") in _DESK_EXECUTORS:
                    attempt, executor = self._desk_attempt(route, system_prompt, user_text, history, owner_user_id, session_id)
                    if route["executor"] in _DESK_EXECUTORS:
                        async def progress(_):
                            pass
                        handle = await executor.start(attempt)
                        try:
                            reply = await executor.wait(handle, on_progress=progress)
                        except asyncio.CancelledError:
                            await executor.cancel(handle)
                            raise
                        if not reply.succeeded:
                            raise _DeskExecutorFailure(reply)
                        return reply.output_text
                    # The pool itself selects and leases the verified credit
                    # account and enforces the budget before every send.
                    client = executor._create_client(attempt)
                else:
                    client = create_llm_client_for_target(
                        billed_config,
                        provider=provider,
                        model=str(route["model"]),
                        effort=str(route.get("effort") or ""),
                        provider_options=provider_options,
                        allow_construction_fallback=False,
                    )
            except Exception as exc:
                if dedicated and not isinstance(exc, PrivacyError):
                    raise special_routes.SpecialRoutePreflightUnavailable() from exc
                raise
            if hasattr(client, "set_session_context"):
                client.set_session_context(
                    str(owner_user_id), {"surface": aoidots_state.SURFACE}
                )
            if hasattr(client, "_privacy_session_context"):
                client._privacy_session_context = dict(get_privacy_policy_context().session_context or {})
            disable_target_tools(client)
            messages = _wire_desk_messages(_build_messages(system_prompt, user_text, history))
            if dedicated:
                from .control_plane import pinned_model_slot

                async with pinned_model_slot(self.config, provider, str(route["model"])):
                    _require_open_desk_ledger(self.config, route)
                    result = await _call_target_messages(client, messages, max_tokens=max_tokens)
            else:
                result = await _call_target_messages(client, messages, max_tokens=max_tokens)
            text = str(getattr(result, "text", result) or "").strip()
            if not text:
                raise RuntimeError("empty desk completion")
            return text
        finally:
            if client is not None:
                await _cleanup_client(client)

    def _desk_attempt(self, route, system_prompt, user_text, history, owner, session_id):
        """One text-only turn of a CLI or a guarded transport."""
        from src.jobs.types import AttemptBudget, AttemptInput, ContextDocument, RouteEntry, StepKind
        ident = str(uuid.uuid4())
        options = {"billing": route["billing"]}
        # edition:personal begin personal-ai
        if route["executor"] == "claude_duet" and route.get("ledger"):
            options["ledger"] = route["ledger"]
        # edition:personal end personal-ai
        entry = RouteEntry(route["executor"], route["provider"], route["model"], route.get("effort"),
                           route.get("pool"), options=options)
        documents = tuple(ContextDocument("history", message["role"], message["content"])
                          for message in _wire_desk_messages(_build_messages("", "", history))
                          if message.get("role") != "system" and message.get("content"))
        attempt = AttemptInput(attempt_id=ident, job_id=session_id or ident, step_id=ident, step_kind=StepKind.TEAM_REPLY,
                               attempt_number=1, owner_user_id=owner, agent_id="desk", agent_revision_id="desk",
                               project_id=None, route=entry, system_prompt=system_prompt, instruction=user_text,
                               documents=documents, tool_ids=(), workspace=None,
                               budget=AttemptBudget(max_tokens=explicit_output_limit(route.get("max_tokens"))))
        return attempt, _find_board().executors.get(entry.executor)

    async def handle_message(
        self,
        owner_user_id: str,
        user_text: str,
        *,
        history: list[dict] | None = None,
        client_message_id: str | None = None,
        session_id: str | None = None,
        user_message_id: str | None = None,
        active_turn: _ActiveDeskTurn | None = None,
        continuing: bool = False,
    ) -> DeskReply:
        session_id = session_id or await aoidots_state.get_or_create_thread(self.server, owner_user_id)
        session_context = await aoidots_state.thread_context(self.server, owner_user_id, session_id)
        reply_message_id = str(uuid.uuid4())

        async def post(text: str, route: dict | None = None, cards: list[dict] | None = None) -> DeskReply:
            if active_turn is not None and active_turn.stop_requested:
                raise asyncio.CancelledError()
            merged_ids = list(active_turn.merged_client_message_ids) if active_turn is not None else []
            message = await aoidots_state.post_assistant_message(
                self.server, owner_user_id, text, model=answering_model(self.config, route) if route else None,
                cards=[*(item for item in cards or [] if item and item["type"] == "chat"),
                       *desk_cards.merge(cards, desk_cards.linked_docs(text))] or None,
                client_message_id=aoidots_state.response_message_key("reply", client_message_id),
                message_id=reply_message_id, target_session_id=session_id,
                reply_to_client_message_id=client_message_id,
                reply_to_client_message_ids=merged_ids if len(merged_ids) > 1 else None)
            return DeskReply(text=text, route=route, message=message)

        notes: list[str] = []
        if is_lean_command(user_text):
            if len(user_text.split()) == 1:
                return await post("/lean に続けて、形式仕様を策定する対象と依頼内容を入力してください。")
            instruction = lean_instruction()
            if instruction is None:
                return await post("Lean 4のSkillを読み込めませんでした。依頼は実行していません。")
            notes.append(instruction)
        if hint := extract_desk_slash_hint(user_text):
            notes.append(hint)
        if mentions := extract_desk_mentions(user_text):
            try:
                from src.services.mention_resolver import MentionResolver

                resolution = await MentionResolver().resolve(mentions, user_id=owner_user_id, session_id=session_id)
                if resolution.model_context:
                    notes.append("[ユーザーが明示的に参照した対象]\n" + resolution.model_context)
            except Exception as exc:
                logger.debug("aoidots mention resolution failed: %s", type(exc).__name__)
        extra = "\n\n".join(notes)
        with bind_turn(owner=owner_user_id, session_id=session_id, message_id=user_message_id,
                       client_message_id=client_message_id, content=user_text, config=self.config,
                       session_context=session_context):
            # edition:personal begin free-team
            from src.services import aoidots_desk
            if aoidots_desk.available(owner_user_id, session_id):
                from src.services.work_rule_service import take_unshown_work_rule_proposals

                started = datetime.utcnow()
                answered = await aoidots_desk.desk_turn(
                    self, owner_user_id, user_text, history=history or [], session_id=session_id,
                    message_id=reply_message_id, session_context=session_context, extra=extra,
                    active_turn=active_turn, continuing=continuing, files=active_turn.files if active_turn else [])
                if answered is not None:
                    text, route = answered
                    proposals: list[dict[str, Any]] = []
                    try:
                        proposals = await take_unshown_work_rule_proposals(owner_user_id, session_id)
                    except Exception:
                        logger.debug("Failed to collect work-rule proposals for desk turn", exc_info=True)
                    return await post(text, route, [
                        *await aoidots_desk.added_cards(owner_user_id, session_id, started),
                        *(desk_cards.card("work_rule", item.get("proposal_id"), item.get("rule_text") or "")
                          for item in proposals)])
            # edition:personal end free-team
            system_prompt = "".join([
                role_prompts.text(self.config, "desk"), _TEXT_ONLY, "\n\n" + extra if extra else "",
                _LIVE_CONTEXT_MARKER, datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="minutes"), "。"])
            if active_turn is not None and aoidots_files.images(active_turn.files):
                system_prompt += "\n\n" + await aoidots_files.described(self.config, user_text, active_turn.files)
            text, route = await self._complete_once(
                system_prompt, user_text, history or [], owner_user_id=owner_user_id,
                session_id=session_id, message_id=reply_message_id,
                special_route=special_routes.current().enabled(self.config),
                preferred=self.preferred_model(session_context))
            return await post(text, route)
