"""人同士の会話で、AIを「呼ばれた時だけ」応答させる。

人を選んで作った会話（人だけのグループ）には、AIの参加者がいない。
発言の本文に ``@アシスタント`` がある時だけ、呼んだ本人の既定アシスタントを
そのターンの応答者にする。応答は本人の権限と設定で実行するため、他の参加者の
権限は借りない。参加者に加える行は ``auto_respond=False`` とし、呼ばれない
発言で応答が始まらないようにする。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from typing import Any

logger = logging.getLogger(__name__)

ASSISTANT_DISPLAY_NAME = "アシスタント"
UNAVAILABLE_REASON = "アシスタントを呼び出せませんでした。時間をおいて、もう一度呼んでください。"

# ``@アシスタントマネージャー`` のような別の語や、メールアドレスの一部は呼び出しにしない。
_CALL_RE = re.compile(
    r"(?<![A-Za-z0-9_.+\-])[@＠](?:アシスタント(?![ァ-ヶー])|assistant(?![A-Za-z0-9_.\-]))",
    re.IGNORECASE,
)
_FENCE_RE = re.compile(r"```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")


def message_calls_assistant(text: str | None) -> bool:
    """本文が共有会話のAIを呼んでいるか。コードと引用行の中は数えない。"""

    if not text:
        return False
    body = _FENCE_RE.sub(" ", str(text))
    body = _INLINE_CODE_RE.sub(" ", body)
    body = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith(">"))
    return _CALL_RE.search(body) is not None


def is_people_group(conversation: Any) -> bool:
    """人を選んで作った会話か（AIの役を参加させて作った会話は含めない）。"""

    return bool(getattr(conversation, "is_group_chat", False)) and not (
        getattr(conversation, "group_character_names", None) or []
    )


def _has_agent_mention(mentions: Iterable[Any]) -> bool:
    return any(
        isinstance(item, Mapping)
        and str(item.get("type") or "").strip().casefold() == "agent"
        and str(item.get("id") or "").strip()
        for item in mentions
    )


async def assistant_mentions_for_turn(
    *,
    session_id: str,
    sender_user_id: str,
    message: str,
    mentions: Iterable[Any] | None,
    config: Any | None = None,
    repository: Any | None = None,
    provisioning: Any | None = None,
) -> tuple[list[Any], str | None]:
    """この発言の応答者を、mention の形で返す。

    戻り値は ``(mentions, failure_reason)``。呼び出しがない、人同士の会話でない、
    明示の agent mention がある場合は ``mentions`` を変えない。呼び出しているのに
    準備できなかった場合だけ理由を返し、人の発言は通常どおり送る。
    """

    current = list(mentions or [])
    if not message_calls_assistant(message) or _has_agent_mention(current):
        return current, None
    try:
        if repository is None:
            from ..memory.conversation_repository import ConversationRepository

            repository = ConversationRepository()
        conversation = await repository.get_session_by_id(session_id, with_messages=False)
        if conversation is None or not is_people_group(conversation):
            return current, None
        if not await repository.user_has_session_write_access(session_id, sender_user_id):
            return current, None
        if provisioning is None:
            from .agent_private_provisioning import AgentPrivateProvisioningService

            provisioning = AgentPrivateProvisioningService(config=config)
        provisioned = await provisioning.ensure_default_chat_agent(sender_user_id)
        agent_id = str(provisioned["agent"]["id"])
        joined = any(
            str(getattr(row, "participant_type", "")) == "agent"
            and str(getattr(row, "participant_id", "")) == agent_id
            and str(getattr(row, "status", "")) == "joined"
            for row in await repository.get_session_participants(session_id)
        )
        if not joined:
            await repository.ensure_participant(
                session_id,
                "agent",
                agent_id,
                display_name=ASSISTANT_DISPLAY_NAME,
                role="member",
                status="joined",
                auto_respond=False,
            )
    except Exception:
        logger.warning(
            "Failed to prepare the assistant for conversation %s", session_id, exc_info=True
        )
        return current, UNAVAILABLE_REASON
    return [*current, {"type": "agent", "id": agent_id, "name": ASSISTANT_DISPLAY_NAME}], None


def speaker_label(conversation: Any, role: str, sender_display_name: Any) -> str:
    """人同士の会話では、AIに渡す発言へ話者名を付ける。"""

    if role != "user" or not is_people_group(conversation):
        return ""
    name = " ".join(str(sender_display_name or "").split()).strip()
    return f"[{name}] " if name else ""


__all__ = [
    "ASSISTANT_DISPLAY_NAME",
    "UNAVAILABLE_REASON",
    "assistant_mentions_for_turn",
    "is_people_group",
    "message_calls_assistant",
    "speaker_label",
]
