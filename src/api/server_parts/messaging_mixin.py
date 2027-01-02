"""ブロードキャスト・メッセージ追加・各種コールバック設定・LLM クライアント/モード・
外部 LLM 許可・担当の切り替え・音声ステータス関連の Mixin。

server.py から移設。ロジックは一切変更していない。
"""

from ..server_shared import *  # noqa: F401,F403
from ...tools.external_llm_permission import get_permission_request_scope
from ...features import Features
from ...persona_slot import current as persona
from ...services.agent_run_service import get_current_agent_run_id
from collections import OrderedDict, deque
from collections.abc import Mapping
import time
import json
from uuid import uuid4


_STREAM_EPOCH = str(uuid4())
_STREAM_MAX_EVENTS = 20_000
_STREAM_MAX_TOTAL = 100_000
_STREAM_MAX_AGE = 15 * 60
_STREAM_MAX_EVENT_BYTES = 256 * 1024
_STREAM_MAX_SESSION_BYTES = 8 * 1024 * 1024
_STREAM_MAX_TOTAL_BYTES = 256 * 1024 * 1024
_STREAM_PRUNE_INTERVAL = 30


class _SessionReplay:
    """Owner-loop confined sequence and bounded replay history."""

    def __init__(self):
        self.heads = {}
        # The epoch is per session: once an idle session's head is evicted its
        # numbering restarts at 1, so a cursor from before the eviction must
        # never look valid against the recreated sequence.
        self.epochs = {}
        self._epoch_counter = 0
        self.sessions = OrderedDict()
        self.total = 0
        self.total_bytes = 0
        self.session_bytes = {}
        self.head_updated = {}
        self.snapshots = OrderedDict()
        self.snapshot_ended = {}
        self.last_prune = 0

    def _epoch(self, session_id, now):
        epoch = self.epochs.get(session_id)
        if epoch is None:
            self._epoch_counter += 1
            epoch = self.epochs[session_id] = f"{_STREAM_EPOCH}:{self._epoch_counter}"
            self.heads.setdefault(session_id, 0)
            self.head_updated[session_id] = now
        return epoch

    def _drop_oldest(self, key):
        events = self.sessions[key]
        _, _, size = events.popleft()
        self.total -= 1
        self.total_bytes -= size
        self.session_bytes[key] -= size
        if not events:
            del self.sessions[key]
            del self.session_bytes[key]

    def _prune(self, now):
        self.last_prune = now
        for key, events in list(self.sessions.items()):
            while events and now - events[0][0] > _STREAM_MAX_AGE:
                self._drop_oldest(key)
        for key, ended_at in list(self.snapshot_ended.items()):
            if now - ended_at > _STREAM_MAX_AGE:
                self.snapshot_ended.pop(key, None)
                self.snapshots.pop(key, None)
        active_sessions = {key[0] for key in self.snapshots}
        for key, updated in list(self.head_updated.items()):
            if (now - updated > _STREAM_MAX_AGE and key not in active_sessions
                    and key not in self.sessions):
                self.head_updated.pop(key, None)
                self.heads.pop(key, None)
                self.epochs.pop(key, None)

    def record(self, session_id, message):
        now = time.monotonic()
        if now - self.last_prune >= _STREAM_PRUNE_INTERVAL:
            self._prune(now)
        epoch = self._epoch(session_id, now)
        sequence = self.heads.get(session_id, 0) + 1
        self.heads[session_id] = sequence
        self.head_updated[session_id] = now
        result = {**message, "stream_epoch": epoch, "session_seq": sequence}
        size = len(json.dumps(result, ensure_ascii=False, default=str).encode("utf-8"))
        buffered = result
        if size > _STREAM_MAX_EVENT_BYTES:
            buffered = {"session_seq": sequence, "_unreplayable": True}
            size = len(json.dumps(buffered).encode("utf-8"))
        events = self.sessions.setdefault(session_id, deque())
        events.append((now, buffered, size))
        self.total += 1
        self.total_bytes += size
        self.session_bytes[session_id] = self.session_bytes.get(session_id, 0) + size
        kind = result.get("type")
        nested = result.get("data") if isinstance(result.get("data"), dict) else {}
        run_id = result.get("agent_run_id") or nested.get("agent_run_id")
        key = (session_id, str(run_id)) if run_id else None
        prior = self.snapshots.get(key)
        prior = dict(prior) if prior else None
        if kind == "stream_start" and key:
            prior = {"agent_run_id": run_id, "response_content": ""}
            self.snapshot_ended.pop(key, None)
        elif kind == "stream_token" and key:
            self.snapshot_ended.pop(key, None)
            if not prior:
                prior = {"agent_run_id": run_id, "response_content": ""}
        elif not prior and key and kind in {"stream_token", "stream_end", "response"}:
            prior = {"agent_run_id": run_id, "response_content": ""}
        if prior is not None:
            content = result.get("content", nested.get("content"))
            if kind == "stream_token" and isinstance(content, str):
                prior["response_content"] += content
            elif kind in {"stream_end", "response"} and isinstance(content, str) and content:
                prior["response_content"] = content
            prior = {**prior, "stream_epoch": epoch, "session_seq": sequence}
            self.snapshots[key] = prior
            self.snapshots.move_to_end(key)
            if kind in {"stream_end", "response"}:
                self.snapshot_ended[key] = now
            while len(self.snapshots) > 10_000 and self.snapshot_ended:
                oldest = next(iter(self.snapshot_ended))
                self.snapshots.pop(oldest, None)
                self.snapshot_ended.pop(oldest, None)
        while (session_id in self.sessions and
               (len(events) > _STREAM_MAX_EVENTS or
                self.session_bytes[session_id] > _STREAM_MAX_SESSION_BYTES)):
            self._drop_oldest(session_id)
        while self.sessions and (self.total > _STREAM_MAX_TOTAL or self.total_bytes > _STREAM_MAX_TOTAL_BYTES):
            oldest = min(self.sessions, key=lambda item: self.sessions[item][0][0])
            self._drop_oldest(oldest)
        return result

    def snapshot(self, session_id):
        self._prune(time.monotonic())
        values = {run: dict(value) for (session, run), value in self.snapshots.items()
                  if session == str(session_id)}
        return values or None

    def resume(self, session_id, epoch, sequence):
        now = time.monotonic()
        self._prune(now)
        current_epoch = self._epoch(session_id, now)
        head = self.heads.get(session_id, 0)
        replay = []
        if epoch is None and sequence is None:
            status = "fresh"
        else:
            try:
                seq = int(sequence)
                valid = seq >= 0 and str(seq) == str(sequence)
            except (ValueError, TypeError):
                valid = False
                seq = -1
            events = self.sessions.get(session_id, ())
            first = events[0][1]["session_seq"] if events else head + 1
            if (epoch == current_epoch and valid
                    and first - 1 <= seq <= head):
                status = "replayed"
                replay = [event for _, event, _ in events if event["session_seq"] > seq]
                if any(event.get("_unreplayable") for event in replay):
                    status = "reset"
                    replay = []
            else:
                status = "reset"
        return [{"type": "stream_resume", "session_id": session_id,
                 "stream_epoch": current_epoch, "session_seq": head,
                 "status": status, "replayed": len(replay)}, *replay]


class MessagingMixin:
    """WebChatServer のメッセージング/ライフサイクル系メソッド群。"""

    def _session_replay(self):
        store = getattr(self, "_session_replay_store", None)
        if store is None:
            store = self._session_replay_store = _SessionReplay()
        return store

    def _stream_resume_messages(self, session_id, epoch, sequence):
        return MessagingMixin._session_replay(self).resume(str(session_id), epoch, sequence)

    async def _broadcast_session_event(self, message, session_id):
        if not session_id:
            await self.manager.broadcast(message)
            return
        await self.manager.broadcast(
            message, prepare=lambda event: MessagingMixin._session_replay(self).record(str(session_id), event)
        )

    async def _handle_clear_chat(
        self,
        *,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        admin_only: bool = False,
    ):
        """Handle clear chat request"""
        self.manager.clear_history()
        await self.manager.broadcast(
            {"type": "chat_cleared"},
            user_id=user_id,
            session_id=session_id,
            admin_only=admin_only,
        )
        logger.info("Chat history cleared")

        # Call the clear chat callback to start a new session
        if self.on_clear_chat:
            try:
                self.on_clear_chat()
            except Exception as e:
                logger.error(f"Clear chat callback error: {e}")

    def _init_external_llm_permission_manager(self):
        """Initialize the external LLM permission manager"""
        if not EXTERNAL_LLM_PERMISSION_AVAILABLE:
            return

        try:
            # Create permission manager with config
            self._external_llm_permission_manager = ExternalLLMPermissionManager(
                self.config
            )

            # Set broadcast callback
            async def broadcast_permission_request(message: dict):
                if (desk := getattr(self, "_aoidots_desk", None)) and await desk.confirm_permission(message): return
                permission_user_id, permission_session_id = (
                    get_permission_request_scope()
                )
                scoped_message = dict(message)
                if permission_session_id:
                    nested_data = scoped_message.get("data")
                    if isinstance(nested_data, dict):
                        scoped_message["data"] = {
                            **nested_data,
                            "session_id": permission_session_id,
                        }
                    else:
                        scoped_message["session_id"] = permission_session_id
                target_loop = self._permission_broadcast_loop
                current_loop = asyncio.get_running_loop()
                if (
                    target_loop
                    and target_loop.is_running()
                    and target_loop is not current_loop
                ):
                    future = asyncio.run_coroutine_threadsafe(
                        self.manager.broadcast(
                            scoped_message,
                            user_id=permission_user_id,
                            session_id=permission_session_id,
                        ),
                        target_loop,
                    )
                    await asyncio.wrap_future(future)
                    return
                await self.manager.broadcast(
                    scoped_message,
                    user_id=permission_user_id,
                    session_id=permission_session_id,
                )

            self._external_llm_permission_manager.set_broadcast_callback(
                broadcast_permission_request
            )

            # Register as global instance
            set_permission_manager(self._external_llm_permission_manager)

            logger.info("[WebChatServer] External LLM permission manager initialized")
        except Exception as e:
            logger.error(f"Failed to initialize external LLM permission manager: {e}")

    def _init_human_interaction_manager(self):
        """Initialize unified human interaction transport."""
        try:
            from ...services.human_interaction import (
                HumanInteractionManager,
                set_human_interaction_manager,
            )

            # Bind the interaction transport to the same durable AgentRun
            # service used by the server.  Requests/resolutions are persisted
            # before websocket delivery, so a restart can reconcile stale
            # runs without attempting to recreate in-memory Futures.
            interaction_service = None
            try:
                from ...services.agent_run_service import AgentRunService

                interaction_service = AgentRunService(getattr(self, "_db_manager", None))
            except Exception:
                interaction_service = None
            self._human_interaction_manager = HumanInteractionManager(
                agent_run_service=interaction_service,
            )

            async def broadcast_human_interaction(message: dict):
                permission_user_id, permission_session_id = (
                    get_permission_request_scope()
                )
                scoped_message = dict(message)
                if permission_session_id:
                    nested_data = scoped_message.get("data")
                    if isinstance(nested_data, dict):
                        scoped_message["data"] = {
                            **nested_data,
                            "session_id": permission_session_id,
                        }
                    else:
                        scoped_message["session_id"] = permission_session_id
                target_loop = self._permission_broadcast_loop
                current_loop = asyncio.get_running_loop()
                if (
                    target_loop
                    and target_loop.is_running()
                    and target_loop is not current_loop
                ):
                    future = asyncio.run_coroutine_threadsafe(
                        self.manager.broadcast(
                            scoped_message,
                            user_id=permission_user_id,
                            session_id=permission_session_id,
                        ),
                        target_loop,
                    )
                    await asyncio.wrap_future(future)
                    return
                await self.manager.broadcast(
                    scoped_message,
                    user_id=permission_user_id,
                    session_id=permission_session_id,
                )

            self._human_interaction_manager.set_broadcast_callback(
                broadcast_human_interaction
            )
            set_human_interaction_manager(self._human_interaction_manager)
            logger.info("[WebChatServer] Human interaction manager initialized")
        except Exception as e:
            logger.error(f"Failed to initialize human interaction manager: {e}")

    async def _handle_human_interaction_response(
        self,
        data: dict,
        *,
        requester_user_id: Optional[str] = None,
        requester_session_id: Optional[str] = None,
    ):
        manager = getattr(self, "_human_interaction_manager", None)
        if manager is None:
            logger.warning("Human interaction manager not available")
            return
        request_id = str(data.get("request_id") or "").strip()
        if not request_id:
            logger.warning("Human interaction response missing request_id")
            return
        revision = data.get("revision")
        expected_revision = int(revision) if revision is not None else None
        manager.handle_response(
            request_id,
            dict(data),
            requester_user_id=requester_user_id,
            requester_session_id=requester_session_id,
            expected_revision=expected_revision,
        )

    async def _handle_external_llm_permission_response(
        self,
        data: dict,
        *,
        requester_user_id: Optional[str] = None,
        requester_session_id: Optional[str] = None,
    ):
        """Handle user response to external LLM permission request"""
        if not isinstance(data, dict):
            logger.warning("Malformed external LLM permission response envelope")
            return
        if not self._external_llm_permission_manager:
            logger.warning("External LLM permission manager not available")
            return

        request_id = data.get("request_id")
        approved = data.get("approved", False)
        # scope: "once"（今回だけ）/ "session"（このセッション中は許可）
        scope_value = data.get("scope", "once")
        if not isinstance(approved, bool) or not isinstance(scope_value, str):
            logger.warning("Malformed external LLM permission response")
            return
        scope = scope_value or "once"

        if not isinstance(request_id, str) or not request_id.strip():
            logger.warning("Permission response missing request_id")
            return

        self._external_llm_permission_manager.handle_permission_response(
            request_id,
            approved,
            scope,
            requester_user_id=requester_user_id,
            requester_session_id=requester_session_id,
        )
        logger.info(
            "External LLM permission response: %s -> %s (scope=%s)",
            request_id,
            "approved" if approved else "denied",
            scope,
        )

    async def _handle_external_model_prompt_response(
        self,
        data: dict,
        *,
        requester_user_id: Optional[str] = None,
        requester_session_id: Optional[str] = None,
    ):
        """Handle approval or edited prompt for an external model call."""
        if not isinstance(data, dict):
            logger.warning("Malformed external model prompt response envelope")
            return
        if not self._external_llm_permission_manager:
            logger.warning("External LLM permission manager not available")
            return

        request_id = data.get("request_id")
        approved = data.get("approved", False)
        if not isinstance(approved, bool):
            logger.warning("Malformed external model prompt approval")
            return
        # v2 egress responses use an exact final_payload string and carry the
        # nonce/binding envelope.  Legacy prompt responses continue to use
        # ``prompt`` for source compatibility; do not coerce arbitrary JSON
        # values to strings because ``'false'`` must never become approval.
        prompt_value = data.get("prompt", "")
        final_payload = data.get("final_payload")
        if prompt_value is not None and not isinstance(prompt_value, str):
            logger.warning("Malformed external model prompt payload")
            return
        if final_payload is not None and not isinstance(final_payload, str):
            logger.warning("Malformed external egress final_payload")
            return
        prompt = prompt_value or ""

        if not isinstance(request_id, str) or not request_id.strip():
            logger.warning("External model prompt response missing request_id")
            return

        self._external_llm_permission_manager.handle_external_model_prompt_response(
            request_id,
            approved,
            prompt,
            final_payload=final_payload,
            contract_version=data.get("contract_version"),
            review_nonce=data.get("review_nonce"),
            binding_digest=data.get("binding_digest"),
            review_edits=data.get("review_edits"),
            scope=data.get("scope", "once"),
            requester_user_id=requester_user_id,
            requester_session_id=requester_session_id,
        )
        logger.info(
            "External model prompt response: %s -> %s",
            request_id,
            "approved" if approved else "denied",
        )

    async def _handle_set_llm_mode(self, data: dict):
        """Handle LLM mode change from WebSocket"""
        mode = str(data.get("mode", "fast")).strip()
        state = build_llm_mode_state(self.config, client=self._llm_client)
        available_modes = state.get("available_modes") or []

        if mode not in available_modes:
            logger.warning(f"Invalid LLM mode: {mode}")
            return

        def _apply_config(key: str, next_value: Any) -> None:
            if hasattr(self.config, "save_to_file"):
                if not self.config.save_to_file(key, next_value):
                    raise RuntimeError(f"Failed to persist {key}")
            else:
                self.config.set(key, next_value)

        provider = str(state.get("provider") or "").strip()
        kind = str(state.get("kind") or "response_mode")
        if kind == "reasoning_effort":
            if provider == "codex-cli":
                _apply_config("codex_cli.reasoning_effort", mode)
            elif provider == "claude-cli":
                _apply_config("claude_cli.reasoning_effort", mode)
            elif provider == "openai":
                _apply_config("openai.reasoning_effort", mode)
            elif provider == "openai_compatible_local":
                _apply_config(
                    "openai_compatible_local.llama_cpp.reasoning_effort",
                    mode,
                )
            from ...llm.manager import create_llm_client

            from ...llm.route_billing import apply_route_billing, apply_main_route_billing
            from ...services.model_roles_service import resolve_execution_main_route
            self.set_llm_client(create_llm_client(apply_main_route_billing(self.config, resolve_execution_main_route(self.config))))
        elif (
            self._llm_client
            and hasattr(self._llm_client, "set_llm_mode")
        ):
            self._llm_client.set_llm_mode(mode)

        # Store mode for reference
        self._current_llm_mode = mode
        self.config.set("llm_runtime_mode", mode)

        # Broadcast to all clients
        await self.manager.broadcast(
            {
                "type": "llm_mode_change",
                "data": build_llm_mode_state(self.config, client=self._llm_client),
            }
        )

        logger.info(f"LLM mode set via WebSocket: {mode}")

    async def broadcast_stream_event(self, event_type: str, data: dict):
        """Broadcast streaming events (stream_start, stream_token, tool_start, etc.)"""
        event_data = data if isinstance(data, dict) else {}
        session_id = event_data.get("session_id")
        nested_data = event_data.get("data")
        if not session_id and isinstance(nested_data, dict):
            session_id = nested_data.get("session_id")
        if not session_id and event_type == "generated_image":
            session_id = getattr(
                getattr(self, "_llm_client", None), "current_session_id", None
            )
        agent_run_id = event_data.get("agent_run_id")
        if not agent_run_id and isinstance(nested_data, dict):
            agent_run_id = nested_data.get("agent_run_id")
        if not agent_run_id and session_id:
            agent_run_id = get_current_agent_run_id()
        is_cancellation_event = event_type == "stream_cancelled" and str(
            event_data.get("status") or ""
        ) in {"cancellation_pending", "cancelled", "cancellation_failed"}
        is_rejected_steering_event = (
            event_type == "steering_update"
            and str(event_data.get("status") or "") == "rejected"
        )
        if (
            self._is_fenced_generation_run(session_id, agent_run_id)
            and not is_cancellation_event
            and not is_rejected_steering_event
        ):
            logger.warning(
                "Dropping fenced generation event: event_type=%s run=%s",
                event_type,
                agent_run_id,
            )
            return
        if Features.is_enterprise() and not session_id:
            logger.error(
                "Dropping unscoped Enterprise stream event: event_type=%s",
                event_type,
            )
            return
        event_enrichments = self._update_generation_status_from_stream_event(event_type, data)
        sequence_key = f"{session_id or 'global'}:{agent_run_id or 'runless'}"
        sequence_store = getattr(self, "_websocket_event_sequences", None)
        if sequence_store is None:
            sequence_store = {}
            self._websocket_event_sequences = sequence_store
        event_sequence = int(sequence_store.get(sequence_key, 0)) + 1
        sequence_store[sequence_key] = event_sequence

        # All generation events leave through this method.  Additive envelope
        # fields keep older clients compatible while giving newer clients a
        # durable deduplication key and a monotonic ordering hint per session/run.
        from ...memory.models.conversations import public_message_metadata
        payload = public_message_metadata(dict(event_data))
        if event_enrichments:
            for key, value in event_enrichments.items():
                payload.setdefault(key, value)
        nested_data = payload.get("data")
        nested_record = nested_data if isinstance(nested_data, dict) else {}
        if session_id and not payload.get("session_id"):
            payload["session_id"] = session_id
        if agent_run_id and not payload.get("agent_run_id"):
            payload["agent_run_id"] = agent_run_id
        if session_id and agent_run_id and not payload.get("client_message_id"):
            generation_status = self._ensure_generation_status_store().get(
                self._generation_status_key(session_id), {}
            )
            status_run_id = str(
                generation_status.get("agent_run_id") or ""
            ).strip()
            status_client_message_id = str(
                generation_status.get("client_message_id") or ""
            ).strip()
            if status_run_id == str(agent_run_id).strip() and status_client_message_id:
                payload["client_message_id"] = status_client_message_id
        payload["event_id"] = str(
            payload.get("event_id")
            or nested_record.get("event_id")
            or f"ws:{event_type}:{session_id or 'global'}:{agent_run_id or 'runless'}:{event_sequence}"
        )
        payload["event_sequence"] = event_sequence
        if event_type == "memory_selection_progress":
            # The session can be shared while this automatic-memory trace is
            # private to its sender. Never trust a user_id in the event payload.
            from ...services.agent_run_service import AgentRunService
            try:
                run = await AgentRunService().get_run(str(agent_run_id or ""))
            except Exception:
                return
            if not isinstance(run, Mapping) or str(run.get("session_id") or "") != str(session_id or ""):
                return
            owner = str(run.get("user_id") or "").strip()
            if not owner:
                return
            payload.pop("user_id", None)
            await self.manager.broadcast({"type": event_type, **payload}, user_id=owner)
        else:
            await MessagingMixin._broadcast_session_event(self, {"type": event_type, **payload}, session_id)
        if (
            event_type == "ai_state"
            and agent_run_id
            and str(payload.get("state") or "") in {"completed", "failed", "cancelled"}
        ):
            # Lets the scheduler's end-of-callback announcement skip runs whose
            # terminal ai_state was already sent by a specific path.
            announced = self.__dict__.setdefault("_terminal_ai_state_run_ids", {})
            announced[str(agent_run_id)] = True
            while len(announced) > 1024:
                announced.pop(next(iter(announced)))

    async def _broadcast_new_message(self, entry: dict):
        """Broadcast a message envelope with a stable additive event identity."""
        payload = dict(entry)
        session_id = str(payload.get("session_id") or "global")
        event_id = payload.get("event_id")
        if not event_id:
            event_id = f"new_message:{session_id}:{uuid4()}"
        await MessagingMixin._broadcast_session_event(
            self,
            {
                "type": "new_message",
                "data": payload,
                "event_id": str(event_id),
            },
            payload.get("session_id"),
        )

    async def add_assistant_message(
        self,
        message: str,
        session_id: Optional[str] = None,
        attachments: Optional[list[dict[str, Any]]] = None,
    ):
        """Add assistant message"""
        if Features.is_enterprise() and not session_id:
            logger.error("Dropping unscoped Enterprise assistant message")
            return
        effective_session_id = session_id or getattr(
            getattr(self, "_llm_client", None), "current_session_id", None
        )
        agent_run_id = get_current_agent_run_id()
        if self._is_fenced_generation_run(effective_session_id, agent_run_id):
            logger.warning(
                "Dropping fenced assistant message: session=%s run=%s",
                effective_session_id,
                agent_run_id,
            )
            return
        entry = {
            "type": "assistant",
            "message": message,
            "character": self.character_name,
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "session_id": effective_session_id,
            "agent_run_id": agent_run_id,
        }
        if attachments:
            entry["attachments"] = [
                dict(item)
                for item in attachments[:32]
                if isinstance(item, dict)
            ]

        self.manager.add_to_history(entry)
        await self._broadcast_new_message(entry)
        logger.info(f"Assistant: {message}")

    async def add_system_message(self, message: str):
        """Add system message"""
        entry = {
            "type": "system",
            "message": message,
            "timestamp": datetime.now().strftime("%H:%M:%S"),
        }

        self.manager.add_to_history(entry)
        await self._broadcast_new_message(entry)
        logger.info(f"System: {message}")

    async def add_user_message(self, message: str):
        """Add user message (for voice input)"""
        # Check for duplicate messages
        current_time = time.time()
        if (
            message == self._last_user_message
            and current_time - self._last_user_message_time < self._duplicate_threshold
        ):
            logger.info(f"Duplicate user message ignored: {message}")
            return

        # Update last message tracking
        self._last_user_message = message
        self._last_user_message_time = current_time

        entry = {
            "type": "user",
            "message": message,
            "timestamp": datetime.now().strftime("%H:%M:%S"),
        }

        self.manager.add_to_history(entry)
        await self._broadcast_new_message(entry)
        logger.info(f"User (voice): {message}")

    def set_user_input_callback(self, callback, event_loop=None):
        """Set user input callback"""
        self.on_user_input = callback
        self.main_event_loop = event_loop

    def set_clear_chat_callback(self, callback):
        """Set clear chat callback (called when user starts a new conversation)"""
        self.on_clear_chat = callback

    def set_llm_client_change_callback(self, callback):
        """Set callback called when the active LLM client changes."""
        self.on_llm_client_change = callback

    def set_session_llm_route_change_callback(self, callback):
        """Set callback for retiring session-scoped response-model clients."""
        self.on_session_llm_route_change = callback

    def _configure_project_steward(self) -> None:
        """Install the Project Steward callback and broadcaster."""

        runner = getattr(self, "_project_steward_worker", None)
        if runner is None:
            return

        try:
            from ...services.project_steward_service import (
                ProjectStewardDispatcher,
            )

            dispatcher = ProjectStewardDispatcher(
                config=self.config,
                broadcaster=self.manager.broadcast,
            )

            async def _steward_admin_notify(
                message: Dict[str, Any],
            ) -> None:
                await self.manager.broadcast(
                    message,
                    admin_only=True,
                )

            async def _steward_execute(
                schedule: Any,
                scope: Dict[str, Any],
            ) -> Mapping[str, Any]:
                return await dispatcher.execute(schedule, scope)

            runner.set_execute_callback(_steward_execute)
            runner.set_admin_notify_fn(_steward_admin_notify)
            self._project_steward_dispatcher = dispatcher
        except Exception:
            # Runner itself already treats a missing callback as
            # executor_unavailable and retains its durable cursor.
            logger.exception(
                "Project Steward dispatcher initialization failed"
            )
            runner.set_execute_callback(None)
            self._project_steward_dispatcher = None

    def set_llm_client(self, llm_client):
        """Set LLM client reference for mode management

        Args:
            llm_client: LLM client instance (SGLangClient, AgentLLMClient, etc.)
        """
        self._llm_client = llm_client
        logger.info(f"LLM client set: {type(llm_client).__name__}")
        if self.on_llm_client_change:
            try:
                self.on_llm_client_change(llm_client)
            except Exception as exc:
                logger.exception("LLM client change callback failed: %s", exc)

    def _register_character_switch_callback(self):
        """担当の切り替え通知を登録"""
        try:
            # Retain the exact manager/callback pair so the composition root
            # can unregister this server on lifespan teardown.  Resolving a
            # fresh manager in cleanup would make ownership ambiguous for
            # test/runtime instances that replace the singleton.
            character_manager = persona().switch_manager()
            callback = self._on_character_switch
            character_manager.register_callback(callback)
            self._character_switch_manager = character_manager
            self._character_switch_callback = callback
            self._character_switch_callback_registered = True
            logger.info("WebChatServer: 担当の切り替えコールバックを登録しました")
        except Exception as e:
            self._character_switch_callback_registered = False
            logger.error(
                f"WebChatServer: 担当の切り替えコールバック登録エラー: {e}"
            )
    def _on_character_switch(self, character_name: str, yaml_filename: str):
        """担当の切り替え時のコールバック"""
        try:
            logger.info(
                f"WebChatServer: 担当の切り替えを受信 - {self.character_name} -> {character_name}"
            )
            old_character = self.character_name
            self.character_name = character_name

            # WebSocketで接続中のクライアントに通知
            if hasattr(self, "manager") and self.manager:
                try:
                    # 実行中のイベントループを取得
                    loop = asyncio.get_running_loop()
                    loop.create_task(
                        self.manager.broadcast(
                            {
                                "type": "character_switch",
                                "data": {
                                    "old_character": old_character,
                                    "new_character": character_name,
                                    "yaml_filename": yaml_filename,
                                    "timestamp": datetime.now().strftime("%H:%M:%S"),
                                },
                            }
                        )
                    )
                except RuntimeError:
                    # イベントループが実行されていない場合
                    logger.warning(
                        "WebChatServer: イベントループが実行されていないため、WebSocket通知をスキップします"
                    )

            logger.info(
                f"WebChatServer: 担当の名前を更新しました - {character_name}"
            )

        except Exception as e:
            logger.error(f"WebChatServer: 担当の切り替え処理エラー: {e}")

    def set_voice_recognition_ready(self, ready: bool):
        """Set voice recognition ready state"""
        self.voice_recognition_ready = ready
        # Broadcast to all clients
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.create_task(
                    self.manager.broadcast(
                        {
                            "type": "voice_status_change",
                            "data": {
                                "ready": ready,
                                "rms": self.current_rms,
                                "recording": self.is_recording,
                            },
                        }
                    )
                )
        except RuntimeError:
            # No event loop, skip broadcast
            pass

    def update_rms(self, rms: float):
        """Update microphone RMS level"""
        self.current_rms = rms
        # Broadcast to all clients
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.create_task(
                    self.manager.broadcast({"type": "rms_update", "data": {"rms": rms}})
                )
        except RuntimeError:
            # No event loop, skip broadcast
            pass

    def set_recording_state(self, recording: bool):
        """Set recording state"""
        self.is_recording = recording
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.create_task(
                    self.manager.broadcast(
                        {
                            "type": "voice_status_change",
                            "data": {
                                "ready": self.voice_recognition_ready,
                                "rms": self.current_rms,
                                "recording": recording,
                            },
                        }
                    )
                )
        except RuntimeError:
            # No event loop, skip broadcast
            pass
