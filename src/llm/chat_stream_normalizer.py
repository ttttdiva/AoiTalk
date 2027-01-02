"""Chat Completions のストリーム集約で、連結してはいけない項目を守る。

OpenAI SDK の ``ChatCompletionStreamState`` は delta の文字列項目をすべて連結する。
一部の provider（OpenRouter の無料モデルなど）は、各チャンクに ``role`` や
tool_call の ``id`` / ``function.name`` を毎回繰り返して送るため、そのまま集約すると
``role`` が ``assistantassistant…`` になり、ツール実行後の次リクエストが 400 になる。

連結してよいのは増分（``content`` / ``arguments`` / ``reasoning`` など）だけである。
ここでは集約に渡す前に、識別子（role / tool_call の id・name）の繰り返しを取り除く。
"""
from __future__ import annotations

from typing import Any, Iterable

# Chat Completions のリクエストで受理される message の role。
CHAT_ROLES = ("system", "developer", "user", "assistant", "tool", "function")


def canonical_chat_role(value: Any) -> str | None:
    """既知の role へ正規化する。

    既知の role そのもの、または既知の role が連結で繰り返されただけの値
    （``assistantassistant`` など）なら既知の role を返す。判別できなければ ``None``。
    """
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if not text:
        return None
    if text in CHAT_ROLES:
        return text
    for known in CHAT_ROLES:
        size = len(known)
        if len(text) > size and len(text) % size == 0 and text == known * (len(text) // size):
            return known
    return None


def normalize_outbound_message_roles(messages: Iterable[Any]) -> list[Any]:
    """リクエストへ載せる履歴の role を検証し、壊れた値だけ補正した複製を返す。

    入力の message は変更しない。補正は次の順で行い、判別できない role はそのまま残す
    （provider が明確に拒否するため、推測で別の role へ書き換えない）。
    1. 既知の role、またはその繰り返し。
    2. ``tool_calls`` を持つなら assistant、``tool_call_id`` を持つなら tool。
    """
    repaired: list[Any] = []
    for message in messages:
        if not isinstance(message, dict) or "role" not in message:
            repaired.append(message)
            continue
        role = message.get("role")
        if isinstance(role, str) and role in CHAT_ROLES:
            repaired.append(message)
            continue
        fixed = canonical_chat_role(role)
        if fixed is None:
            if message.get("tool_calls"):
                fixed = "assistant"
            elif message.get("tool_call_id"):
                fixed = "tool"
        if fixed is None:
            repaired.append(message)
            continue
        copy = dict(message)
        copy["role"] = fixed
        repaired.append(copy)
    return repaired


def _get(obj: Any, name: str) -> Any:
    return getattr(obj, name, None)


def _set(obj: Any, name: str, value: Any) -> None:
    try:
        setattr(obj, name, value)
    except Exception:  # noqa: BLE001 - frozen / foreign chunk types are left untouched
        pass


class ChatStreamNormalizer:
    """チャンクを SDK の集約へ渡す前に、識別子の繰り返しを取り除く。

    - ``delta.role``: choice ごとに最初の1回だけ ``assistant`` として残し、以後は除く。
    - ``tool_calls[].id``: tool call（choice と index の組）ごとに最初の1回だけ残す。
    - ``tool_calls[].function.name``: すでに集約済みの名前と同一の全体が再送された場合だけ除く。
      名前を分割して送る provider の増分は従来どおり連結される。
    ``content`` / ``arguments`` / ``reasoning`` など増分の項目は触らない。
    """

    def __init__(self) -> None:
        self._role_seen: set[int] = set()
        self._tool_ids: dict[tuple[int, int], str] = {}
        self._tool_names: dict[tuple[int, int], str] = {}

    def normalize_chunk(self, chunk: Any) -> Any:
        for position, choice in enumerate(_get(chunk, "choices") or []):
            delta = _get(choice, "delta")
            if delta is None:
                continue
            raw_index = _get(choice, "index")
            choice_index = raw_index if isinstance(raw_index, int) else position
            self._normalize_role(delta, choice_index)
            for tool_call in _get(delta, "tool_calls") or []:
                self._normalize_tool_call(tool_call, choice_index)
        return chunk

    def _normalize_role(self, delta: Any, choice_index: int) -> None:
        if not _get(delta, "role"):
            return
        if choice_index in self._role_seen:
            _set(delta, "role", None)
            return
        self._role_seen.add(choice_index)
        _set(delta, "role", "assistant")

    def _normalize_tool_call(self, tool_call: Any, choice_index: int) -> None:
        raw_index = _get(tool_call, "index")
        key = (choice_index, raw_index if isinstance(raw_index, int) else 0)

        call_id = _get(tool_call, "id")
        if call_id:
            if key in self._tool_ids:
                _set(tool_call, "id", None)
            else:
                self._tool_ids[key] = str(call_id)

        function = _get(tool_call, "function")
        name = _get(function, "name") if function is not None else None
        if name:
            accumulated = self._tool_names.get(key, "")
            if accumulated and name == accumulated:
                _set(function, "name", None)
            else:
                self._tool_names[key] = accumulated + str(name)
