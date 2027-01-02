"""The owner's own messages, copied as they are for a card. No model writes, shortens or completes them."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any

#: Other ways the owner writes an assignee's name, without spaces and in lower case.
_ALSO = {"codex": ("コーデックス",), "claude_code": ("claudecode", "クロードコード"), "antigravity": ("アンチグラビティ",),
         "gemini_web": ("geminiweb", "geminiのweb", "web版gemini", "web版のgemini", "gemini(web", "gemini（web"), "muse": ("ミューズ",),
         "grok": ("grokbuild",), "grok_bot": ("grokbot",), "claude_duet": ("claudeduet",), "gpt_dots": ("gptdots",),
         "sakana_web": ("sakanaweb",), "sakana_code": ("sakanacode",), "mistral_vibe": ("mistralvibe",),
         "opencode_free": ("opencode",), "local_llm": ("ローカル",), "pool": ("gemini", "gemma")}
_PATH = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|*?「」『』（）()、。]*")


def _flat(text: str) -> str:
    return re.sub(r"[\s_\-]+", "", text).casefold()


def beside(card: Any) -> list[str]:
    """What stands next to the owner's words on a card, marked as not theirs."""
    parts = []
    if text := card.options.get("supplement"):
        parts.append(f"【AoiDotsの補足。本人の言葉ではない】\n{text}")
    if tasks := card.options.get("related"):
        parts.append("【関連するタスク。参照用で、依頼ではない】\n" + "\n\n".join(
            f"- {task['title']} ({task['id']})" + (f"\n{task['description']}" if task.get("description") else "") for task in tasks))
    return parts


def nominated(words: str, name: str) -> str:
    """The assignee or model, if the owner named it in these words. A conversation does not choose one itself."""
    from .aoidots_external import ASSIGNEES, LABELS

    text, wanted = _flat(words), name.strip()
    key = next((key for key in ASSIGNEES if _flat(wanted) in (_flat(key), _flat(LABELS[key]))), None)
    if key:
        ways = {_flat(key), _flat(LABELS[key]), *map(_flat, _ALSO.get(key, ()))}
    else:
        ways = {part for part in re.split(r"[^0-9a-z\u3040-\u9fff]+", wanted.casefold()) if len(part) >= 3 and not part.isdigit()}
    if not any(way in text for way in ways):
        raise ValueError(f"写す発言の中で、本人は「{wanted}」を名指ししていません。assignee を省いてください。担当は自動で選ばれます。")
    return key or wanted


def folder(words: str) -> str | None:
    """A folder of this PC the owner wrote out. The only one, or none."""
    found = set()
    for match in _PATH.findall(words):
        try:
            path = Path(match)
            if path.is_dir():
                found.add(str(path))
        except OSError:
            continue
    return found.pop() if len(found) == 1 else None
