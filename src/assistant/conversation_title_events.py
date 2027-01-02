"""Helpers for generating and broadcasting web chat session titles."""

from __future__ import annotations

import inspect
import logging
from typing import Any, Optional

from .chat_turn_persistence import ChatTurnPersistence
from ..services.conversation_title_llm import generate_title_with_llm_client
from ..services.conversation_title_service import ensure_conversation_title

logger = logging.getLogger(__name__)


async def _generate_title_with_turn_client(llm_client, prompt: str) -> Optional[str]:
    """そのターンで答えたクライアントだけで題名を作る。別モデルは作らない。"""

    if llm_client is None:
        return None
    return await generate_title_with_llm_client(llm_client, prompt)


def _provider_model_config_keys(provider: str) -> tuple[str, ...]:
    return {
        "codex-cli": ("codex_cli.model",),
        "claude-cli": ("claude_cli.model",),
        "antigravity-cli": ("antigravity_cli.model",),
        "grok-cli": ("grok_cli.model",),
        "ollama": ("ollama_model", "ollama.model"),
        "sglang": ("sglang_model", "sglang.model"),
        "openai_compatible_local": ("openai_compatible_local.model",),
    }.get(provider, (f"{provider}.model",))


def session_has_explicit_main_route(session: Any) -> bool:
    from ..services.conversation_session_selection import (
        read_session_llm_settings,
        session_main_route_override_for_binding,
    )

    settings = read_session_llm_settings(getattr(session, "context", None))
    route = session_main_route_override_for_binding(settings)
    provider = str((route or {}).get("provider") or "").strip()
    model = str((route or {}).get("model") or "").strip()
    return bool(provider and model and provider != "routing-profile")


async def generate_title_with_session_route(
    config: Any,
    session: Any,
    prompt: str,
) -> Optional[str]:
    """明示されたセッション route のモデルで題名を作る。

    route が無い、またはクライアントを作れないときは None。起動時の既定
    クライアントへは落とさない。
    """

    from ..services.conversation_session_selection import (
        read_session_llm_settings,
        session_main_route_override_for_binding,
    )

    if not session_has_explicit_main_route(session):
        return None
    settings = read_session_llm_settings(getattr(session, "context", None))
    route = session_main_route_override_for_binding(settings) or {}
    return await _generate_title_with_route(config, route, prompt)


async def _generate_title_with_route(config: Any, route: dict, prompt: str) -> Optional[str]:
    from ..services.model_fallback import client_for_route

    try:
        client = client_for_route(config, route)
    except Exception:
        logger.warning(
            "Session route title client was not created",
            exc_info=True,
        )
        return None
    try:
        return await generate_title_with_llm_client(client, prompt)
    finally:
        cleanup = getattr(client, "cleanup", None)
        if callable(cleanup):
            try:
                result = cleanup()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.debug("Title client cleanup failed", exc_info=True)


async def generate_title_with_configured_routes(
    config: Any,
    prompt: str,
    fallback=None,
    *,
    owner_user_id: Optional[str] = None,
    llm_client: Any = None,
    session: Any = None,
    allow_aux: bool = True,
) -> Optional[str]:
    """補助経路（優先時）、設定の題名モデル、呼び出し元の従来の作り方、次の無料モデルの順で題名を作る。"""
    from ..llm import aux_text
    from ..services.model_roles_service import _config_get
    from ..services.outbound_privacy_service import PrivacyError, PrivacyReviewDenied

    project_metadata = None
    use_aux = False
    if allow_aux:
        if getattr(session, "project_id", None) not in (None, ""):
            try:
                loaded, ok = await aux_text.resolve_session_project_metadata(session)
            except Exception:
                logger.debug("Title aux project privacy lookup failed", exc_info=True)
                loaded, ok = None, False
            project_metadata = loaded if ok else aux_text.PROJECT_PRIVACY_UNRESOLVED
        use_aux = await aux_text.should_use(
            config,
            owner_user_id=owner_user_id,
            llm_client=llm_client,
            session=session,
            project_metadata=project_metadata,
        )
    if use_aux:
        try:
            title = await aux_text.complete(
                config,
                system=None,
                user=prompt,
                max_tokens=128,
                timeout=20.0,
                privacy_direct_confirmed=True,
                session_context=getattr(session, "context", None),
                project_metadata=project_metadata,
            )
            logger.info("Title generation completed via=%s", aux_text.LOG_NAME)
            return title
        except (PrivacyError, PrivacyReviewDenied):
            raise
        except Exception as exc:
            logger.warning(
                "Aux title generation failed (%s); falling back to existing route",
                type(exc).__name__,
            )

    try:
        roles = _config_get(config, "model_roles.roles", {}) or {}
        routes = (roles.get("title") or {}).get("routes", [])
        for route in routes:
            try:
                title = await _generate_title_with_route(config, route, prompt)
                if title and title.strip():
                    logger.info("Title generation completed via=configured_route")
                    return title
            except Exception:
                logger.warning("Title route failed", exc_info=True)
    except Exception:
        logger.warning("Title routes could not be read", exc_info=True)
    try:
        result = await fallback(prompt) if fallback else None
    except (PrivacyError, PrivacyReviewDenied):
        raise
    except Exception:
        logger.warning("Title fallback failed", exc_info=True)
        result = None
    if result and str(result).strip():
        logger.info("Title generation completed via=fallback")
        return result
    return await _generate_title_with_free_models(prompt, owner_user_id=owner_user_id, session=session)


async def _generate_title_with_free_models(prompt: str, *, owner_user_id: Any, session: Any) -> Optional[str]:
    from ..llm import aux_text
    from ..services.model_fallback import NoModelAnswered, ask_free_models
    from ..services.outbound_privacy_service import reset_privacy_policy_context, set_privacy_policy_context

    project_metadata = None
    project_id = getattr(session, "project_id", None)
    token = None
    try:
        if project_id not in (None, ""):
            project_metadata, ok = await aux_text.resolve_session_project_metadata(session)
            if not ok:
                return None
        token = set_privacy_policy_context(
            session_context=getattr(session, "context", None), project_metadata=project_metadata,
        )
        title, _model = await ask_free_models(
            prompt, owner=owner_user_id or getattr(session, "user_id", None), project_id=project_id,
        )
        return title
    except NoModelAnswered as error:
        logger.warning("題名を作れるモデルがありません: %s", error)
    except Exception:
        logger.warning("Title free models failed", exc_info=True)
    finally:
        if token is not None:
            reset_privacy_policy_context(token)
    return None


async def maybe_generate_and_broadcast_session_title(
    *,
    web_interface,
    session_id: Optional[str],
    chat_persistence: ChatTurnPersistence,
    config,
    log_prefix: str,
    llm_client=None,
) -> None:
    if not web_interface or not session_id:
        return
    repo = getattr(chat_persistence.memory_manager, "repository", None)
    if not repo or not all(
        hasattr(repo, name)
        for name in ("get_session_by_id", "get_session_messages", "update_session_title")
    ):
        return

    async def _llm_generator(prompt: str) -> Optional[str]:
        session_obj = None
        lookup_ok = True
        try:
            session_obj = await repo.get_session_by_id(session_id, with_messages=False)
        except TypeError:
            try:
                session_obj = await repo.get_session_by_id(session_id)
            except Exception:
                logger.debug("Title session lookup failed", exc_info=True)
                lookup_ok = False
        except Exception:
            logger.debug("Title session lookup failed", exc_info=True)
            lookup_ok = False
        if not lookup_ok or session_obj is None:
            # Session privacy cannot be confirmed. Keep the previous title path only.
            return await generate_title_with_configured_routes(
                config,
                prompt,
                lambda value: _generate_title_with_turn_client(llm_client, value),
                allow_aux=False,
            )
        return await generate_title_with_configured_routes(
            config,
            prompt,
            lambda value: _generate_title_with_turn_client(llm_client, value),
            owner_user_id=getattr(session_obj, "user_id", None),
            llm_client=llm_client,
            session=session_obj,
        )

    try:
        generated = await ensure_conversation_title(
            repo=repo,
            session_id=session_id,
            llm_generator=_llm_generator,
        )
        if not generated:
            return

        broadcaster = getattr(web_interface, "broadcast_stream_event", None)
        if not broadcaster:
            return
        result = broadcaster(
            "conversation_title_updated",
            {
                "session_id": session_id,
                "title": generated.title,
                "source": generated.source,
            },
        )
        if inspect.isawaitable(result):
            await result
    except Exception as exc:
        print(f"[{log_prefix}] セッションタイトル生成エラー: {exc}")
