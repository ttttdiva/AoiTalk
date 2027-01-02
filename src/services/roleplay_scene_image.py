"""Roleplay 応答の SCENE_DESCRIPTION 処理と非同期シーン画像生成。

manager 経路（turn_execution.py）と gemini_engine 経路の双方で共通利用する唯一の正本。
テキスト応答はマーカー除去後に即座に確定・返却し、画像生成はセッション単位の
キュー（最新優先1スロット間引き）の下でバックグラウンド実行する。プロンプトは
``scene_image`` の仕様データで組み立て、画像は 73（NovelAI V5）で生成する。
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import re
import uuid
from dataclasses import dataclass, replace
from typing import Any

from .outbound_privacy_service import (
    OutboundPrivacyGateway,
    PrivacyPolicyContext,
    get_privacy_policy_context,
)
from .scene_state_service import (
    extract_scene_state_marker,
    load_session_scene_state,
    strip_scene_state_markers,
    update_session_scene_state_from_turn,
)

logger = logging.getLogger(__name__)

_SCENE_RE = re.compile(r"\[SCENE_DESCRIPTION:\s*(.+?)\]", re.DOTALL)
_STRIP_RE = re.compile(r"\n?\[SCENE_DESCRIPTION:\s*.+?\]\s*", re.DOTALL)
_SAFE_GENERATION_FAILURE_MESSAGE = "画像を生成できませんでした"


def extract_scene_description(response: str) -> str | None:
    """応答テキストから最初の SCENE_DESCRIPTION マーカーを抽出する。"""
    match = _SCENE_RE.search(response or "")
    if not match:
        return None
    scene = match.group(1).strip()
    return scene or None


def strip_scene_description_markers(response: str) -> str:
    """表示・保存する応答テキストから SCENE_DESCRIPTION / SCENE_STATE マーカーを除去する。"""
    stripped = _STRIP_RE.sub("", response or "")
    stripped = strip_scene_state_markers(stripped)
    return stripped.strip()


def _extract_latest_user_text(history: list[Any] | None) -> str:
    """履歴から直近のユーザー発話テキストを取り出す。"""
    if not history:
        return ""
    for item in reversed(history):
        if isinstance(item, dict):
            role = str(item.get("role") or "").strip().lower()
            content = item.get("content")
        else:
            role = str(getattr(item, "role", "") or "").strip().lower()
            content = getattr(item, "content", None)
        if role == "user" and isinstance(content, str) and content.strip():
            return content.strip()
    return ""


def _should_track_scene_state_for_client(
    client: Any,
    response_text: str,
    *,
    config: Any = None,
    character_name: str | None = None,
) -> bool:
    """ロールプレイ／自動画像生成対象キャラのみ状態を自動追跡する。

    DBキャラ設定が取得できる場合は character_type == "roleplay" または auto_image_gen を
    最優先で判定し、通常アシスタントの技術解説等に含まれる [SCENE_STATE: ...] で誤発火しない。
    """
    cfg = config if config is not None else getattr(client, "config", None)
    cname = character_name or str(getattr(client, "character_name", "") or "")
    if cfg is not None and cname and hasattr(cfg, "get_character_config"):
        try:
            char_cfg = cfg.get_character_config(cname) or {}
            db_char = char_cfg.get("_db_character") if isinstance(char_cfg, dict) else None
            if isinstance(db_char, dict):
                return bool(
                    db_char.get("auto_image_gen")
                    or db_char.get("character_type") == "roleplay"
                )
        except Exception:
            return False
    # キャラ設定が取得できないテストモック等のみ明示マーカーでフォールバック判定
    if extract_scene_description(response_text) or extract_scene_state_marker(response_text) is not None:
        return True
    return False


@dataclass(frozen=True)
class _ClientSnapshot:
    character_name: str
    session_id: str
    owner_user_id: str
    project_id: str | None
    config: Any
    history: list[Any]
    # ターン終了後のバックグラウンド実行でも、同じ送信方針を適用する。
    privacy: PrivacyPolicyContext


@dataclass
class _SceneImageJob:
    session_id: str
    message_id: str
    agent_run_id: str | None
    scene_description: str
    snapshot: _ClientSnapshot
    stream_callback: Any
    character_data: dict[str, Any] | None = None
    scene_state: dict[str, Any] | None = None
    user_text: str = ""
    assistant_text: str = ""
    recheck_trigger: bool = False
    superseded: bool = False


@dataclass
class _SessionQueueState:
    worker: asyncio.Task[None] | None = None
    in_flight: _SceneImageJob | None = None
    pending: _SceneImageJob | None = None


def _resolve_owner_user_id(client: Any) -> str:
    owner_user_id = str(getattr(client, "session_user_id", None) or "")
    getter = getattr(client, "_get_session_user_id", None)
    if callable(getter):
        try:
            resolved = getter()
            if resolved:
                owner_user_id = str(resolved)
        except Exception:
            pass
    return owner_user_id


def _snapshot_history(client: Any, history: list[Any] | None = None) -> list[Any]:
    if history is not None:
        return list(history)
    history_manager = getattr(client, "history_manager", None)
    if history_manager is not None and hasattr(history_manager, "get_all"):
        try:
            return list(history_manager.get_all() or [])
        except Exception:
            return []
    return list(getattr(client, "conversation_history", []) or [])


def _capture_client_snapshot(
    client: Any,
    *,
    history: list[Any] | None = None,
) -> _ClientSnapshot:
    project_id = getattr(client, "current_project_id", None)
    return _ClientSnapshot(
        character_name=str(getattr(client, "character_name", "") or ""),
        session_id=str(getattr(client, "current_session_id", "") or ""),
        owner_user_id=_resolve_owner_user_id(client),
        project_id=str(project_id) if project_id else None,
        config=getattr(client, "config", None),
        history=_snapshot_history(client, history),
        privacy=get_privacy_policy_context(),
    )


def _is_generation_statically_enabled(character_data: dict[str, Any] | None) -> bool:
    from .scene_image.studio_client import is_scene_image_studio_available

    return bool((character_data or {}).get("auto_image_gen")) and is_scene_image_studio_available()


def _privacy_gateway(snapshot: _ClientSnapshot) -> OutboundPrivacyGateway:
    config = snapshot.config
    if config is None:
        from ..config import Config

        config = Config()
    return OutboundPrivacyGateway(
        config,
        user_id=snapshot.owner_user_id,
        session_id=snapshot.session_id,
        session_context=snapshot.privacy.session_context,
        project_metadata=snapshot.privacy.project_metadata,
    )


async def _emit_generated_image_event(
    stream_callback: Any,
    payload: dict[str, Any],
) -> None:
    if not callable(stream_callback):
        return
    try:
        bound_loop = getattr(stream_callback, "loop", None)
        running_loop = asyncio.get_running_loop()
        if (
            isinstance(bound_loop, asyncio.AbstractEventLoop)
            and bound_loop is not running_loop
            and bound_loop.is_running()
        ):
            inner = getattr(stream_callback, "callback", stream_callback)

            async def _forward() -> None:
                res = inner("generated_image", payload)
                if inspect.isawaitable(res):
                    await res

            future = asyncio.run_coroutine_threadsafe(_forward(), bound_loop)
            await asyncio.wrap_future(future)
            return

        result = stream_callback("generated_image", payload)
        if inspect.isawaitable(result):
            await result
    except Exception:
        logger.warning("Roleplay 画像 stream 通知に失敗", exc_info=True)


async def generate_roleplay_scene_image(
    client: Any,
    scene_description: str,
    *,
    message_id: str,
    history: list[Any] | None = None,
    character_data: dict[str, Any] | None = None,
    scene_state: dict[str, Any] | None = None,
    skip_trigger_check: bool = False,
    snapshot: _ClientSnapshot | None = None,
    user_text: str = "",
    assistant_text: str = "",
) -> dict[str, Any] | None:
    """Roleplay シーン画像を1回生成し、永続 media ペイロードを返す。"""
    from .character_service import get_character_for_prompt
    from .generated_media_service import (
        generate_roleplay_scene_media,
        get_recent_scene_selections,
        should_attempt_roleplay_generation,
    )
    from .scene_image.composer import SceneImageBlocked, compose_scene_prompt
    from .scene_image.spec import load_scene_image_spec

    snap = snapshot or _capture_client_snapshot(client, history=history)
    if not snap.session_id or not message_id:
        return None

    char_data = (
        character_data
        if character_data is not None
        else await get_character_for_prompt(snap.character_name)
    )
    if not skip_trigger_check:
        if not await should_attempt_roleplay_generation(
            character_data=char_data,
            scene_description=scene_description,
            session_id=snap.session_id,
        ):
            return None

    effective_scene_state = scene_state
    if effective_scene_state is None:
        effective_scene_state = await load_session_scene_state(snap.session_id)

    char = char_data or {}
    seed = int.from_bytes(
        hashlib.sha256(f"{snap.session_id}|{message_id}".encode("utf-8")).digest()[:4], "big"
    )
    try:
        composed = compose_scene_prompt(
            load_scene_image_spec(),
            scene_description=scene_description,
            user_text=user_text or _extract_latest_user_text(snap.history),
            assistant_text=assistant_text,
            appearance_tags=str(char.get("appearance_tags") or ""),
            negative_tags=str(char.get("negative_tags") or ""),
            character_type=str(char.get("character_type") or ""),
            character_profile="\n".join(
                str(char.get(key) or "")
                for key in ("description", "personality", "scenario")
            ),
            scene_state=effective_scene_state,
            seed=seed,
            history=await get_recent_scene_selections(snap.session_id),
        )
    except SceneImageBlocked as exc:
        logger.warning("[RoleplaySceneImage] シーン画像を生成しません: %s", exc)
        return None

    logger.info(
        "[RoleplaySceneImage] シーン画像生成開始: rules=%s", ",".join(composed.rule_ids)
    )
    return await generate_roleplay_scene_media(
        owner_user_id=snap.owner_user_id,
        session_id=snap.session_id,
        message_id=message_id,
        scene_description=scene_description,
        positive_prompt=composed.positive,
        negative_prompt=composed.negative,
        seed=seed,
        selection=composed.selection,
        gateway=_privacy_gateway(snap),
        scene_state=effective_scene_state,
    )


class RoleplaySceneImageCoordinator:
    """セッション単位の非同期シーン画像キュー・間引き・通知を管理する。

    仕様:
    - 1セッション内で実行中は最大1件。実行中に連投された場合は待機スロット1件のみを保持し、
      未着手の古い待機ジョブは最新ジョブで上書きして間引く（skipped通知でpending表示を解除）。
    - 待機スロットから実行へ進む直前に should_attempt_roleplay_generation を最新DB状態で再評価し、
      trigger / interval の既存条件を維持する。
    - 完了時は確定済みメッセージへ [GENERATED_IMAGE:<id>] を冪等追記してから succeeded 通知を送る。
    - 失敗時はテキスト応答を壊さず failed 通知のみを送る。
    """

    def __init__(self) -> None:
        self._sessions: dict[tuple[int, str], _SessionQueueState] = {}

    def _key(self, session_id: str) -> tuple[int, str]:
        return (id(asyncio.get_running_loop()), session_id)

    def _state(self, session_id: str) -> _SessionQueueState:
        key = self._key(session_id)
        state = self._sessions.get(key)
        if state is None:
            state = _SessionQueueState()
            self._sessions[key] = state
        return state

    async def enqueue(self, job: _SceneImageJob) -> bool:
        from .character_service import get_character_for_prompt
        from .generated_media_service import should_attempt_roleplay_generation

        if not job.session_id or not job.message_id or not job.scene_description:
            return False

        try:
            char_data = await get_character_for_prompt(job.snapshot.character_name)
        except Exception:
            logger.warning("Roleplay キャラクター情報の取得に失敗", exc_info=True)
            return False

        if not _is_generation_statically_enabled(char_data):
            return False

        job.character_data = char_data
        state = self._state(job.session_id)
        busy = state.in_flight is not None or (
            state.worker is not None and not state.worker.done()
        )

        if not busy:
            try:
                should_generate = await should_attempt_roleplay_generation(
                    character_data=char_data,
                    scene_description=job.scene_description,
                    session_id=job.session_id,
                )
            except Exception:
                logger.warning("Roleplay 画像生成条件の判定に失敗", exc_info=True)
                return False
            if not should_generate:
                return False

            # await 中に同一セッションへ別ジョブが先行投入された場合は間引き待機へ合流する
            busy = state.in_flight is not None or (
                state.worker is not None and not state.worker.done()
            )
            if not busy:
                job.recheck_trigger = False
                state.in_flight = job
                await self._emit_status(job, status="pending")
                state.worker = asyncio.create_task(
                    self._drain_session(job.session_id),
                    name=f"roleplay-scene-image:{job.session_id}",
                )
                return True

        # 実行中ジョブがある場合: 待機スロットを最新ジョブで上書き（連投間引き）
        superseded = state.pending
        job.recheck_trigger = True
        state.pending = job
        if superseded is not None:
            superseded.superseded = True
            await self._emit_status(
                superseded,
                status="skipped",
                extra={"reason": "superseded"},
            )
        await self._emit_status(job, status="pending")
        return True

    async def _emit_status(
        self,
        job: _SceneImageJob,
        *,
        status: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "status": status,
            "session_id": job.session_id,
            "message_id": job.message_id,
        }
        if job.agent_run_id:
            payload["agent_run_id"] = job.agent_run_id
        if extra:
            payload.update(extra)
        await _emit_generated_image_event(job.stream_callback, payload)

    async def _drain_session(self, session_id: str) -> None:
        key = self._key(session_id)
        state = self._sessions.get(key)
        if state is None:
            return
        try:
            while state.in_flight is not None:
                job = state.in_flight
                try:
                    await self._execute_job(job)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.error("Roleplay 非同期シーン画像ジョブエラー", exc_info=True)
                    await self._emit_status(
                        job,
                        status="failed",
                        extra={"error": _SAFE_GENERATION_FAILURE_MESSAGE},
                    )
                finally:
                    next_job = state.pending
                    state.pending = None
                    state.in_flight = next_job
        finally:
            current = self._sessions.get(key)
            if (
                current is state
                and current.in_flight is None
                and current.pending is None
            ):
                current.worker = None
                self._sessions.pop(key, None)

    async def _execute_job(self, job: _SceneImageJob) -> None:
        from .generated_media_service import (
            append_generated_image_tag_to_message,
            should_attempt_roleplay_generation,
        )

        if job.superseded:
            return

        if job.recheck_trigger:
            should_generate = await should_attempt_roleplay_generation(
                character_data=job.character_data,
                scene_description=job.scene_description,
                session_id=job.session_id,
            )
            if not should_generate:
                await self._emit_status(
                    job,
                    status="skipped",
                    extra={"reason": "trigger_not_met"},
                )
                return

        image_event = await generate_roleplay_scene_image(
            None,
            job.scene_description,
            message_id=job.message_id,
            character_data=job.character_data,
            scene_state=job.scene_state,
            skip_trigger_check=True,
            snapshot=job.snapshot,
            user_text=job.user_text,
            assistant_text=job.assistant_text,
        )

        if image_event and image_event.get("tag"):
            try:
                appended = await append_generated_image_tag_to_message(
                    session_id=job.session_id,
                    message_id=job.message_id,
                    tag=str(image_event["tag"]),
                )
                if not appended:
                    logger.debug(
                        "[RoleplaySceneImage] 確定済みメッセージへのタグ追記を保留(message=%s)",
                        job.message_id,
                    )
            except Exception:
                logger.warning(
                    "Roleplay 生成画像タグのメッセージ追記に失敗(message=%s)",
                    job.message_id,
                    exc_info=True,
                )

            payload = {
                **image_event,
                "status": "succeeded",
                "session_id": job.session_id,
                "message_id": job.message_id,
            }
            if job.agent_run_id:
                payload["agent_run_id"] = job.agent_run_id
            await _emit_generated_image_event(job.stream_callback, payload)
            return

        await self._emit_status(
            job,
            status="failed",
            extra={"error": _SAFE_GENERATION_FAILURE_MESSAGE},
        )

    async def wait_for_session(
        self, session_id: str, *, timeout: float | None = 10.0
    ) -> None:
        state = self._sessions.get(self._key(session_id))
        if state is None or state.worker is None:
            return
        worker = state.worker
        if timeout is None:
            await worker
        else:
            await asyncio.wait_for(asyncio.shield(worker), timeout=timeout)

    def reset(self) -> None:
        for state in list(self._sessions.values()):
            if state.worker is not None and not state.worker.done():
                state.worker.cancel()
        self._sessions.clear()


_COORDINATOR = RoleplaySceneImageCoordinator()


def get_scene_image_coordinator() -> RoleplaySceneImageCoordinator:
    return _COORDINATOR


def reset_scene_image_coordinator() -> None:
    """テスト用: シーン画像コーディネータ状態を初期化する。"""
    _COORDINATOR.reset()


async def wait_for_session_scene_images(
    session_id: str, *, timeout: float | None = 10.0
) -> None:
    """テスト・検証用: 指定セッションのバックグラウンド画像生成完了を待つ。"""
    await _COORDINATOR.wait_for_session(session_id, timeout=timeout)


async def schedule_roleplay_scene_image_for_response(
    client: Any,
    response_text: str,
    *,
    message_id: str | None = None,
    history: list[Any] | None = None,
    stream_callback: Any = None,
    agent_run_id: str | None = None,
    user_text: str = "",
) -> str:
    """SCENE_DESCRIPTION / SCENE_STATE を処理して本文を即返し、画像生成を裏でスケジュールする。"""
    return await _schedule_from_snapshot(
        client,
        _capture_client_snapshot(client, history=history),
        response_text,
        message_id=message_id,
        stream_callback=stream_callback,
        agent_run_id=agent_run_id,
        user_text=user_text,
    )


async def schedule_speaker_reply_scene_image(
    client: Any,
    response_text: str,
    *,
    session_id: str,
    character_name: str,
    owner_user_id: str,
    user_text: str = "",
    stream_callback: Any = None,
    agent_run_id: str | None = None,
) -> str:
    """キャラクター会話（character engine）の返答に対する後処理。

    この経路はエンジンの返答後処理を通らないので、呼び出し側が会話の
    session・キャラ・所有者を渡す（使い捨てclientの属性には依存しない）。
    返答を保存する message ID は ``client.current_assistant_message_id`` に置く。
    """
    snapshot = replace(
        _capture_client_snapshot(client),
        session_id=session_id,
        character_name=character_name,
        owner_user_id=owner_user_id,
    )
    if not extract_scene_description(response_text) and not _should_track_scene_state_for_client(
        client, response_text, config=snapshot.config, character_name=character_name
    ):
        return response_text
    message_id = str(uuid.uuid4())
    client.current_assistant_message_id = message_id
    try:
        return await _schedule_from_snapshot(
            client,
            snapshot,
            response_text,
            message_id=message_id,
            stream_callback=stream_callback,
            agent_run_id=agent_run_id,
            user_text=user_text,
        )
    except Exception:
        logger.warning("[RoleplaySceneImage] シーン画像の予約に失敗", exc_info=True)
        return strip_scene_description_markers(response_text) or response_text


async def _schedule_from_snapshot(
    client: Any,
    snapshot: _ClientSnapshot,
    response_text: str,
    *,
    message_id: str | None,
    stream_callback: Any,
    agent_run_id: str | None,
    user_text: str,
) -> str:
    should_track = _should_track_scene_state_for_client(
        client,
        response_text,
        config=snapshot.config,
        character_name=snapshot.character_name,
    )
    scene_description = extract_scene_description(response_text) if should_track else None
    has_state_marker = (
        extract_scene_state_marker(response_text) is not None if should_track else False
    )
    visible = (
        strip_scene_description_markers(response_text)
        if (scene_description or has_state_marker)
        else response_text
    )
    if (scene_description or has_state_marker) and not visible:
        visible = response_text

    updated_state: dict[str, Any] | None = None
    effective_user_text = user_text or _extract_latest_user_text(snapshot.history)
    if snapshot.session_id and should_track:
        try:
            updated_state = await update_session_scene_state_from_turn(
                snapshot.session_id,
                user_text=effective_user_text,
                assistant_text=response_text,
                scene_description=scene_description or "",
            )
        except Exception:
            logger.warning("Roleplay シーン状態の更新に失敗", exc_info=True)

    if not scene_description:
        return visible

    assistant_message_id = message_id or str(uuid.uuid4())
    if not snapshot.session_id:
        return visible

    job = _SceneImageJob(
        session_id=snapshot.session_id,
        message_id=assistant_message_id,
        agent_run_id=agent_run_id,
        scene_description=scene_description,
        snapshot=snapshot,
        stream_callback=stream_callback,
        scene_state=updated_state,
        user_text=effective_user_text,
        assistant_text=visible,
    )
    try:
        await _COORDINATOR.enqueue(job)
    except Exception:
        logger.error("Roleplay 非同期シーン画像スケジュールに失敗", exc_info=True)
    return visible


def schedule_roleplay_scene_image_sync(
    client: Any,
    response_text: str,
    *,
    message_id: str | None = None,
    history: list[Any] | None = None,
    stream_callback: Any = None,
    agent_run_id: str | None = None,
    user_text: str = "",
    loop: asyncio.AbstractEventLoop | None = None,
) -> str:
    """同期LLM経路（gemini_engine / CLI）用: 本文を即返し、状態更新と画像生成を裏ループへ投入する。

    ``loop`` は呼び出し元が worker thread のときの本来のイベントループ。
    """
    snapshot = _capture_client_snapshot(client, history=history)
    should_track = _should_track_scene_state_for_client(
        client,
        response_text,
        config=snapshot.config,
        character_name=snapshot.character_name,
    )
    scene_description = extract_scene_description(response_text) if should_track else None
    has_state_marker = (
        extract_scene_state_marker(response_text) is not None if should_track else False
    )
    visible = (
        strip_scene_description_markers(response_text)
        if (scene_description or has_state_marker)
        else response_text
    )
    if (scene_description or has_state_marker) and not visible:
        visible = response_text
    if not scene_description and not should_track:
        return visible
    if not snapshot.session_id:
        return visible

    assistant_message_id = message_id or str(uuid.uuid4())
    effective_user_text = user_text or _extract_latest_user_text(snapshot.history)

    async def _update_and_enqueue() -> None:
        updated_state: dict[str, Any] | None = None
        if should_track:
            try:
                updated_state = await update_session_scene_state_from_turn(
                    snapshot.session_id,
                    user_text=effective_user_text,
                    assistant_text=response_text,
                    scene_description=scene_description or "",
                )
            except Exception:
                logger.warning("Roleplay シーン状態の更新に失敗(sync)", exc_info=True)
        if not scene_description:
            return
        job = _SceneImageJob(
            session_id=snapshot.session_id,
            message_id=assistant_message_id,
            agent_run_id=agent_run_id,
            scene_description=scene_description,
            snapshot=snapshot,
            stream_callback=stream_callback,
            scene_state=updated_state,
            user_text=effective_user_text,
            assistant_text=visible,
        )
        try:
            await _COORDINATOR.enqueue(job)
        except Exception:
            logger.error("Roleplay 非同期シーン画像投入に失敗(sync)", exc_info=True)

    # 本来のメインループが分かれば最優先でそこへ投入する。
    # これにより WS 配信とセッション別間引きキューが同一ループ上で整合する。
    bound_loop = loop or getattr(stream_callback, "loop", None)
    if isinstance(bound_loop, asyncio.AbstractEventLoop) and bound_loop.is_running():
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        try:
            if current_loop is bound_loop:
                bound_loop.create_task(_update_and_enqueue())
            else:
                future = asyncio.run_coroutine_threadsafe(_update_and_enqueue(), bound_loop)

                def _log_future_error(done_future: Any) -> None:
                    try:
                        exc = done_future.exception()
                    except Exception:
                        return
                    if exc is not None:
                        logger.error(
                            "Roleplay 非同期シーン画像投入タスクが失敗(bound_loop)",
                            exc_info=exc,
                        )

                future.add_done_callback(_log_future_error)
            return visible
        except Exception:
            logger.warning(
                "Roleplay 非同期シーン画像の bound_loop 投入に失敗",
                exc_info=True,
            )

    safe_op = getattr(client, "_safe_memory_operation", None)
    if callable(safe_op):
        try:
            safe_op(_update_and_enqueue, fire_and_forget=True)
            return visible
        except Exception:
            logger.warning(
                "Roleplay 非同期シーン画像の memory_loop 投入に失敗",
                exc_info=True,
            )

    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_update_and_enqueue())
    except RuntimeError:
        logger.debug(
            "[RoleplaySceneImage] 実行中のイベントループが無いため同期投入をスキップ"
        )
    return visible
