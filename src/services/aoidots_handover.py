"""Recover conversation context and identify unfinished tool calls."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import hashlib
import json
from typing import Any

#: Commands and files, as the CLIs, the web apps and AoiTalk name them in their records.
_ON_HAND = frozenset({"command", "execute_command", "run_command", "stop_command", "run_workspace_script", "run_workspace_tests",
                      "create_file", "edit_file", "append_to_file", "delete_file", "write_file", "write_to_file", "replace_file_content",
                      "multi_replace_file_content", "chat",
                      # Only looking: a page or a file that is not there breaks nothing.
                      "web_search", "web_fetch", "search_web", "read_url_content", "WebSearch", "WebFetch", "x_search",
                      "docs_search", "docs_read", "list_tasks", "get_task", "list_calendar", "search_past_chats", "read_chat_session",
                      "read_file", "view_file", "list_directory", "list_dir", "search_files", "grep_search", "find_by_name"})
_NOTE_LIMIT = 12_000


def note(name: str, ended: str, said: str, used: Sequence[Mapping[str, Any]]) -> str | None:
    """One worker's part. None if it left nothing the next one could use."""
    if not (used or said.strip()):
        return None
    lines = [f"担当: {name}\n終わり方: {ended.strip() or '不明'}"]
    if said.strip():
        lines.append("最後に書いていたこと:\n" + said.strip()[-4000:])
    left = _NOTE_LIMIT - sum(map(len, lines))
    steps: list[str] = []
    for item in reversed(used):  # The newest results matter most when there is not room for all.
        step = f"- {item['tool']} {item.get('what') or ''}{'' if item.get('ok', True) else '（失敗）'}".rstrip()
        if result := str(item.get("result") or "").strip():
            step += "\n  結果: " + result.replace("\n", "\n  ")
        if (left := left - len(step)) < 0:
            steps.append(f"- （これより前の{len(used) - len(steps)}回は省略）")
            break
        steps.append(step)
    if steps:
        lines.append("使った道具と結果（古い順）:\n" + "\n".join(reversed(steps)))
    return "\n\n".join(lines)


def unfinished(item: Mapping[str, Any]) -> bool:
    """Whether nobody knows if this use of a tool had its effect."""
    effects = item.get("side_effects")
    return effects == "unknown" or item.get("executed", True) is None and effects != "none"


def uncertain(records: Iterable[Mapping[str, Any]]) -> bool:
    """Whether something may have been sent or saved elsewhere. Then a person decides, and nobody repeats it.

    A command or a file where the card works can be looked at. The next one does that first.
    """
    return any(unfinished(item) and item.get("tool") not in _ON_HAND and not str(item.get("tool")).startswith(
        ("mcp__fastsh__", "mcp__aoitalk__"))  # AoiTalk's own records can be read again before anything is repeated.
               for item in records)


def result_text(value: Any) -> str:
    """Both ends of a result. What went wrong stands at the end of a trace."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str) if value else ""
    if text.startswith("{"):
        try:
            said = json.loads(text)
            text = str(said.get("output") or said.get("message") or said.get("error") or text)
        except ValueError:
            pass
    return text if len(text) <= 800 else f"{text[:300]}\n…\n{text[-500:]}"


def _mark(text: str) -> str:
    return hashlib.sha256(text.strip().encode()).hexdigest()[:24]


def _missed(link: dict[str, Any], history: Sequence[dict[str, str]]) -> list[dict[str, str]] | None:
    """Messages another runtime added since this session's last turn. None: the conversation was rewritten."""
    question, answer = link["seen"]
    marks = [_mark(item["content"]) for item in history]
    asked = heard = None
    # A short answer can recur on another route, so the question and its answer together decide.
    # A saved answer can differ from the generated one, and trimmed history can lack the question.
    for index in range(len(history) - 1, -1, -1):
        if history[index]["role"] == "user" and marks[index] == question:
            answered = index + 1 < len(history) and history[index + 1]["role"] == "assistant"
            if answered and marks[index + 1] == answer:
                asked = index + 2
                break
            asked = asked or index + 1 + answered
        elif history[index]["role"] == "assistant" and marks[index] == answer:
            heard = heard or index + 1
    start = asked or heard
    if start is None:
        return None if history else []
    return list(history[start:])
