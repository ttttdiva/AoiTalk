"""AgentLink implementation for a locally installed Grok Bot desktop app."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import re
import time
from typing import Callable, Mapping

from ..codes import AgentLinkFailure, LinkErrorCode, normalize_code
from ..contracts import (
    Channel,
    LinkHealth,
    Observation,
    Phase,
    PreparedSend,
    SendReceipt,
    TurnRef,
)
from .client import GrokGatewayClient
from .route import GrokLinkFailure

TAIL_LIMIT = 40
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_SENSITIVE_ID = re.compile(
    r"(?:token|secret|credential|password|cookie|authorization|bearer|api[_-]?key)",
    re.IGNORECASE,
)


def _safe_identifier(value: object) -> str | None:
    if (
        not isinstance(value, str)
        or not _IDENTIFIER.fullmatch(value)
        or _SENSITIVE_ID.search(value)
    ):
        return None
    return value


def _request_from_tail(
    entries: list[Mapping[str, object]], *, nonce: str, agent_id: str,
    baseline: Mapping[str, object],
) -> tuple[dict[str, str] | None, bool]:
    baseline_id = _safe_identifier(baseline.get("entry_id"))
    gap_reset = baseline_id is not None and not any(e.get("id") == baseline_id for e in entries)
    matches = [entry for entry in entries if entry.get("kind") == "message"
               and entry.get("role") == "user" and entry.get("clientNonce") == nonce]
    if len(matches) != 1:
        return None, gap_reset
    candidate = matches[0]
    message_id = _safe_identifier(candidate.get("id"))
    request_id = _safe_identifier(candidate.get("requestId"))
    if message_id is None or request_id is None:
        return None, gap_reset
    return {"message_id": message_id, "request_id": request_id}, gap_reset


def _is_tool_entry(entry: Mapping[str, object]) -> bool:
    message = entry.get("message")
    if not isinstance(message, Mapping):
        return False
    message_type = message.get("type")
    normalized = (
        re.sub(r"[-_ ]", "", message_type).lower()
        if isinstance(message_type, str)
        else ""
    )
    return normalized in {"toolcall", "toolresult", "toolstart", "toolend", "functioncall"} or any(
        key in message
        for key in (
            "toolCall",
            "tool_call",
            "toolResult",
            "tool_result",
            "functionCall",
            "function_call",
        )
    )


def _reply_evidence(
    entries: list[Mapping[str, object]], request: Mapping[str, str], *,
    nonce: str, agent_id: str,
) -> tuple[dict[str, Mapping[str, object]], list[str], int, int]:
    replies: dict[str, Mapping[str, object]] = {}
    text_parts: list[str] = []
    tool_count = non_text_count = 0
    for entry in entries:
        if entry.get("requestId") != request["request_id"]:
            continue
        if _is_tool_entry(entry):
            tool_count += 1
        if entry.get("kind") != "send-message" or _is_subagent_entry(entry):
            continue
        identifier = _safe_identifier(entry.get("id"))
        if identifier is None:
            continue
        replies[identifier] = entry
        message = entry.get("message")
        if isinstance(message, Mapping) and message.get("type") == "text" and isinstance(message.get("content"), str):
            text_parts.append(message["content"])
        else:
            non_text_count += 1
    return replies, text_parts, tool_count, non_text_count


# A Job prompt asks Grok Bot to end its answer with this per-attempt marker.
# Only its SHA-256 is kept in the journal baseline; it correlates a final reply
# that Grok Bot sends from a later, system-woken turn (for example after its own
# background subagent finished) whose requestId differs from the request's.
_DONE_MARKER = re.compile(r"\[\[AOITALK_DONE:[0-9a-f]{32}\]\]")
_SUBAGENT_KEYS = ("subagentId", "subagent_id", "parentAgentId", "parentToolCallId", "isSubagent", "subagent")
_MAX_COLLECTED_TURNS = 64


def _marker_sha256(text: object) -> str | None:
    matches = _DONE_MARKER.findall(text) if isinstance(text, str) else []
    return hashlib.sha256(matches[-1].encode("ascii")).hexdigest() if matches else None


def _has_marker(content: object, digest: str) -> bool:
    if not isinstance(content, str):
        return False
    last_line = content.rstrip().rsplit("\n", 1)[-1].strip()
    return bool(_DONE_MARKER.fullmatch(last_line) and hashlib.sha256(last_line.encode("ascii")).hexdigest() == digest)


def _entry_text(entry: Mapping[str, object]) -> str | None:
    message = entry.get("message")
    if isinstance(message, Mapping) and message.get("type") == "text" and isinstance(message.get("content"), str):
        return message["content"]
    return None


def _timestamp_ms(entry: Mapping[str, object]) -> int:
    value = entry.get("timestampMs")
    if isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def _is_subagent_entry(entry: Mapping[str, object]) -> bool:
    return any(entry.get(key) not in (None, False, "") for key in _SUBAGENT_KEYS)


def _wake_turn_replies(
    entries: list[Mapping[str, object]], request: Mapping[str, object] | None, *, marker_sha256: str,
) -> dict[str, Mapping[str, object]]:
    """Replies of later turns that no user message started and that carry this marker.

    A turn started by a user message belongs to that message (another Job or a
    Chat), so it is never borrowed; a woken turn is taken only when one of its
    text replies contains this request's own completion marker.
    """

    user_turns = {entry.get("requestId") for entry in entries
                  if entry.get("kind") == "message" and entry.get("role") == "user"}
    own = request.get("request_id") if request is not None else None
    after = request.get("timestamp_ms", 0) if request is not None else 0
    turns: dict[str, list[Mapping[str, object]]] = {}
    for entry in entries:
        request_id = entry.get("requestId")
        if (entry.get("kind") != "send-message" or not isinstance(request_id, str) or request_id == own
                or request_id in user_turns or _is_subagent_entry(entry)
                or (isinstance(after, int) and _timestamp_ms(entry) < after)):
            continue
        turns.setdefault(request_id, []).append(entry)
    replies: dict[str, Mapping[str, object]] = {}
    for group in turns.values():
        if not any(_has_marker(_entry_text(entry), marker_sha256) for entry in group):
            continue
        for entry in group:
            identifier = _safe_identifier(entry.get("id"))
            if identifier is not None:
                replies[identifier] = entry
    return replies


@dataclass(frozen=True)
class GrokDiagnostic:
    code: str
    stage: str
    http_status: int | None = None
    request_id: str | None = None
    gap_reset: bool = False
    reply_entries: int = 0
    tool_entries: int = 0
    non_text_entries: int = 0
    peer_active: bool = False
    peer_busy: bool = False
    latest_peer_activity_ms: int = 0


class GrokLink:
    """Grok Bot AgentLink; sends once, then reconciles through transcript reads."""

    def __init__(
        self,
        client: GrokGatewayClient,
        *,
        target_agent_id: str | None = None,
        agent_resolver: Callable[[object], str] | None = None,
        quiet_period_s: float = 20.0,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] | None = None,
        next_poll_after_s: float = 2.0,
    ) -> None:
        if quiet_period_s <= 0 or next_poll_after_s <= 0:
            raise ValueError("poll timing must be positive")
        if target_agent_id is not None and _safe_identifier(target_agent_id) is None:
            raise ValueError("target agent id is invalid")
        self.client = client
        self.target_agent_id = target_agent_id
        self.agent_resolver = agent_resolver
        self.quiet_period_s = float(quiet_period_s)
        self.monotonic = monotonic
        self._wall_clock = wall_clock
        self.next_poll_after_s = float(next_poll_after_s)
        self.last_diagnostic: GrokDiagnostic | None = None
        # Per-request replies seen so far; the transcript read is a bounded tail,
        # so a long Job can push the request and early replies out of it.
        self._collected: dict[str, dict[str, object]] = {}
        self._sent_at_ms: dict[str, int] = {}

    def _now_ms(self) -> int:
        clock = self._wall_clock if self._wall_clock is not None else time.time
        return max(1, int(clock() * 1000))

    def _remember_sent_at_ms(self, nonce: str, sent_at_ms: int) -> None:
        if nonce not in self._sent_at_ms:
            while len(self._sent_at_ms) >= _MAX_COLLECTED_TURNS:
                self._sent_at_ms.pop(next(iter(self._sent_at_ms)))
        self._sent_at_ms[nonce] = sent_at_ms

    def _diagnostic(self, error: BaseException, *, stage: str | None = None) -> GrokDiagnostic:
        code = normalize_code(getattr(error, "code", LinkErrorCode.GROK_CONTRACT_CHANGED))
        inferred_stage = {
            LinkErrorCode.GROK_PROFILE_UNAVAILABLE: "profile",
            LinkErrorCode.GROK_DPAPI_FAILED: "dpapi",
            LinkErrorCode.GROK_ACCOUNT_CHANGED: "profile",
            LinkErrorCode.GROK_AUTH_EXPIRED: "ensure",
        }.get(code, "inspect")
        actual_stage = stage or getattr(error, "stage", inferred_stage)
        if actual_stage not in {"profile", "dpapi", "ensure", "gateway", "send", "inspect"}:
            actual_stage = "inspect"
        status = error.http_status if isinstance(error, GrokLinkFailure) else None
        request_id = error.request_id if isinstance(error, GrokLinkFailure) else None
        diagnostic = GrokDiagnostic(
            code=code.value,
            stage=actual_stage,
            http_status=status,
            request_id=request_id,
        )
        self.last_diagnostic = diagnostic
        return diagnostic

    async def prepare(self, turn: TurnRef, text: str) -> PreparedSend:
        if turn.channel is not Channel.GROK_BOT or not isinstance(text, str):
            raise AgentLinkFailure(LinkErrorCode.LINK_INTERNAL)
        try:
            target_id = self.target_agent_id or turn.thread_ref
            if target_id != turn.thread_ref:
                raise AgentLinkFailure(LinkErrorCode.GROK_GATEWAY_REJECTED)
            entries = await self.client.list_transcript_entries(agent_id=target_id, limit=TAIL_LIMIT)
            already_sent = any(entry.get("kind") == "message" and entry.get("role") == "user"
                               and entry.get("clientNonce") == turn.nonce for entry in entries)
            entry_id = next(
                (
                    identifier
                    for entry in reversed(entries)
                    if (identifier := _safe_identifier(entry.get("id"))) is not None
                ),
                None,
            )
            baseline = {"entry_id": entry_id} if entry_id is not None else {}
            baseline["sent_at_ms"] = self._now_ms()
            marker_sha256 = _marker_sha256(text)
            if marker_sha256 is not None:
                baseline["marker_sha256"] = marker_sha256
            if already_sent:
                baseline["seq"] = 1
            self.last_diagnostic = None
            return PreparedSend(turn=turn, text=text, baseline=baseline)
        except BaseException as error:
            if isinstance(error, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                raise
            self._diagnostic(error)
            if isinstance(error, AgentLinkFailure):
                raise
            raise AgentLinkFailure(LinkErrorCode.LINK_INTERNAL) from None

    async def send(self, prepared: PreparedSend) -> SendReceipt:
        turn = prepared.turn
        baseline = dict(prepared.baseline)
        if baseline.get("seq") == 1:
            raw_sent = baseline.get("sent_at_ms")
            if isinstance(raw_sent, int) and not isinstance(raw_sent, bool) and raw_sent > 0:
                self._remember_sent_at_ms(turn.nonce, raw_sent)
            return SendReceipt(turn=turn, phase=Phase.SENT,
                               remote_ids={"message_id": turn.nonce}, baseline=baseline)
        sent_at_ms = self._now_ms()
        baseline["sent_at_ms"] = sent_at_ms
        self._remember_sent_at_ms(turn.nonce, sent_at_ms)
        try:
            await self.client.send_prompt(
                agent_id=turn.thread_ref,
                prompt=prepared.text,
                client_nonce=turn.nonce,
            )
        except BaseException as error:
            if isinstance(error, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                raise
            diagnostic = self._diagnostic(error, stage="send")
            code = normalize_code(getattr(error, "code", LinkErrorCode.GROK_SEND_UNCERTAIN))
            if code is LinkErrorCode.GROK_SEND_REJECTED:
                phase = Phase.REJECTED
            elif isinstance(error, GrokLinkFailure) and not error.request_started:
                phase = Phase.REJECTED
            elif isinstance(error, AgentLinkFailure) and not isinstance(error, GrokLinkFailure):
                phase = Phase.REJECTED
            else:
                phase = Phase.UNCERTAIN
                if code is LinkErrorCode.LINK_INTERNAL:
                    code = LinkErrorCode.GROK_SEND_UNCERTAIN
            return SendReceipt(
                turn=turn,
                phase=phase,
                code=code.value,
                baseline=baseline,
            )
        self.last_diagnostic = None
        return SendReceipt(turn=turn, phase=Phase.SENT,
                           remote_ids={"message_id": turn.nonce}, baseline=baseline)

    async def observe(
        self, turn: TurnRef, baseline: Mapping[str, object]
    ) -> Observation:
        try:
            tail_entries = await self.client.list_transcript_entries(
                agent_id=turn.thread_ref, limit=TAIL_LIMIT
            )
            request, gap_reset = _request_from_tail(
                tail_entries, nonce=turn.nonce, agent_id=turn.thread_ref, baseline=baseline
            )
            state = self._collected.get(turn.nonce)
            if state is None:
                while len(self._collected) >= _MAX_COLLECTED_TURNS:
                    self._collected.pop(next(iter(self._collected)))
                state = self._collected[turn.nonce] = {"request": None, "replies": {}, "tools": set()}
            if request is not None:
                stamp = next((_timestamp_ms(entry) for entry in tail_entries
                              if entry.get("id") == request["message_id"]), 0)
                state["request"] = {**request, "timestamp_ms": stamp}
            request = state["request"]
            collected: dict[str, Mapping[str, object]] = state["replies"]
            tools: set[str] = state["tools"]
            if request is not None:
                own, _, _, _ = _reply_evidence(
                    tail_entries, request, nonce=turn.nonce, agent_id=turn.thread_ref
                )
                collected.update(own)
                for entry in tail_entries:
                    if entry.get("requestId") == request["request_id"] and _is_tool_entry(entry):
                        identifier = _safe_identifier(entry.get("id"))
                        if identifier is not None:
                            tools.add(identifier)
            marker_sha256 = baseline.get("marker_sha256")
            if not (isinstance(marker_sha256, str) and re.fullmatch(r"[0-9a-f]{64}", marker_sha256)):
                marker_sha256 = None
            if marker_sha256 is not None:
                collected.update(_wake_turn_replies(tail_entries, request, marker_sha256=marker_sha256))
            evidence = dict(collected)
            ordered = sorted(evidence.values(), key=_timestamp_ms)
            text_parts = [text for entry in ordered if (text := _entry_text(entry)) is not None]
            non_text_count = len(ordered) - len(text_parts)
            tool_count = len(tools)
            reply_text = "\n".join(text_parts) if text_parts else None
            marker_seen = marker_sha256 is None
            if marker_sha256 is not None:
                # Progress can contain a provisional plan or a sample tool request.
                # Only the provider message carrying this Job's sentinel is its result.
                final = next((text for text in reversed(text_parts) if _has_marker(text, marker_sha256)), None)
                if final is not None:
                    reply_text = final
                    marker_seen = True
            status = await self.client.get_selected_live_status(turn.thread_ref)
            if status is None or status.live is None:
                statuses = await self.client.list_agent_statuses([turn.thread_ref])
                status = statuses[0] if len(statuses) == 1 else None
            running = False
            if status is not None and status.live is not None:
                live = status.raw.get("live", {})
                running = status.is_running or any(
                    live.get(name, False) for name in
                    ("isRunning", "isComposingMessage", "isRetrying", "hasRunningSubagents")
                )
                if evidence and not running and marker_seen:
                    self.last_diagnostic = None
                    return Observation(phase=Phase.REPLIED, reply_text=reply_text,
                                       complete=True, complete_basis="display_text_ready")
            own_request_id = request.get("request_id") if request is not None else None
            after_ms = request.get("timestamp_ms", 0) if request is not None else 0
            if not isinstance(after_ms, int) or isinstance(after_ms, bool) or after_ms <= 0:
                sent_ms = self._sent_at_ms.get(turn.nonce, 0)
                if sent_ms <= 0:
                    raw_sent = baseline.get("sent_at_ms")
                    if isinstance(raw_sent, int) and not isinstance(raw_sent, bool) and raw_sent > 0:
                        sent_ms = raw_sent
                if sent_ms <= 0:
                    sent_ms = int(state.get("fallback_after_ms") or 0)
                if sent_ms <= 0:
                    sent_ms = self._now_ms()
                    state["fallback_after_ms"] = sent_ms
                after_ms = sent_ms
            other_activity_ms = 0
            for entry in tail_entries:
                if entry.get("kind") != "send-message" and not _is_tool_entry(entry):
                    continue
                if own_request_id is not None and entry.get("requestId") == own_request_id:
                    continue
                entry_ms = _timestamp_ms(entry)
                if entry_ms <= after_ms:
                    continue
                if entry_ms > other_activity_ms:
                    other_activity_ms = entry_ms
            peer_active = bool(running or other_activity_ms > 0 or tool_count > 0 or non_text_count > 0)
            peer_busy = bool((running or other_activity_ms > 0) and not evidence and tool_count == 0 and non_text_count == 0)
            availability = None
            if reply_text is None:
                try:
                    availability = await self.client.get_sand_usage_availability()
                except AgentLinkFailure as error:
                    if error.code is LinkErrorCode.GROK_ACCOUNT_CHANGED:
                        raise
            if availability is False:
                self.last_diagnostic = GrokDiagnostic(
                    code=LinkErrorCode.GROK_USAGE_LIMIT_EXCEEDED.value, stage="inspect"
                )
                return Observation(
                    phase=Phase.SENT, complete=False, code=self.last_diagnostic.code,
                    next_poll_after_s=self.next_poll_after_s,
                )
            self.last_diagnostic = GrokDiagnostic(
                code=LinkErrorCode.GROK_REPLY_PENDING.value,
                stage="inspect", gap_reset=gap_reset, reply_entries=len(evidence),
                tool_entries=tool_count, non_text_entries=non_text_count,
                peer_active=peer_active, peer_busy=peer_busy,
                latest_peer_activity_ms=other_activity_ms,
            )
            return Observation(
                phase=Phase.SENT, reply_text=reply_text, complete=False,
                code=self.last_diagnostic.code, next_poll_after_s=self.next_poll_after_s,
            )
        except BaseException as error:
            if isinstance(error, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                raise
            diagnostic = self._diagnostic(error, stage="inspect")
            return Observation(
                phase=Phase.SENT,
                complete=False,
                code=diagnostic.code,
                next_poll_after_s=self.next_poll_after_s,
            )

    async def health(self) -> LinkHealth:
        started = self.monotonic()
        try:
            statuses = await self.client.list_agent_statuses([self.target_agent_id]) if self.target_agent_id else ()
            if not statuses:
                raise AgentLinkFailure(LinkErrorCode.GROK_GATEWAY_REJECTED)
            self.last_diagnostic = None
            return LinkHealth(
                healthy=True,
                stage="health",
                elapsed_ms=max(0, int((self.monotonic() - started) * 1000)),
            )
        except BaseException as error:
            if isinstance(error, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                raise
            diagnostic = self._diagnostic(error)
            return LinkHealth(
                healthy=False,
                code=diagnostic.code,
                stage=(
                    diagnostic.stage
                    if diagnostic.stage in {"prepare", "send", "observe", "health", "internal"}
                    else "health"
                ),
                http_status=diagnostic.http_status,
                elapsed_ms=max(0, int((self.monotonic() - started) * 1000)),
            )

    async def close(self) -> None:
        await self.client.close()
