"""Refuses a worker's command that would stop processes by name, image or path instead of by PID.

One file for three callers: AoiTalk's own command tools, the KT plugin (``ProcessGuard``) and Claude Code's PreToolUse
hook (``main``). The last two run it outside AoiTalk, so only the standard library is used. It reads the text of one
command. It is a guard against a mistake, not a security boundary: see engineering/agent_process_ownership_20270101.md.
"""
from __future__ import annotations

import ast
import json
import logging
import os
import re
import sys
import textwrap

try:
    from kohakuterrarium.modules.plugin.base import BasePlugin, PluginBlockError
except ImportError:  # Everywhere but inside KT.
    BasePlugin, PluginBlockError = object, PermissionError

logger = logging.getLogger(__name__)

# 11/24 1:51: 止まらない pytest を片付けようとしたプロセスの一括終了が、本番の AoiTalk・Gateway・ほかの担当の作業をまとめて止めた。
RULE = (
    "この PC では本番の AoiTalk やほかの担当の作業が同時に動いています。プロセスを名前・パス・実行ファイルの条件でまとめて止めること"
    "（Stop-Process -Name、Get-Process | Where-Object … | Stop-Process、taskkill /IM など）は絶対にしないでください。"
    "止めてよいのは、自分が起動したプロセスを PID で指定するときだけです。長くかかる試験やコマンドには時間の上限を付けてください。"
)

# Without one of these nothing is stopped, and the command is not read any further.
_STOP_WORDS = re.compile(r"kill|stop-process|spps|terminate|wmic|rcim|rwmi|remove-(?:cim|wmi)|send_signal", re.IGNORECASE)
_INERT = "\x01"
_ACTIVE = re.compile(r"[\s;|&(){}<>#`=!]")
_ESCAPE = {"posix": "\\", "ps": "`", "cmd": "^"}
_HEREDOC = re.compile(r"<<(-?)[ \t]*([\"']?)([\w.]+)\2")

# A program counts only where a command begins, so that a search for its name or a commit message passes.
_START = (
    r"(?:^|[;|&(){}=`\n!]|\b(?:do|then|else|elif|if|while|until|in|return)(?=\s))\s*"
    r"(?:(?:sudo|nohup|exec|command|env|time|timeout|nice|xargs|call|start|(?:uv|poetry)\s+run|cmd(?:\.exe)?)"
    r"(?:\s+(?:[-/]\S+|\d+\w*|\{\}|\"\"))*\s+|\w+=\S*\s+)*"
)


def _program(names: str) -> re.Pattern[str]:
    return re.compile(_START + r"[\"']?(?:[^\s\"'|;&()]*[\\/])?(" + names + r")(?:\.exe)?[\"']?(?=[\s;|&)}]|$)", re.IGNORECASE)


_TASKKILL = _program("taskkill")
_STOP_PROCESS = _program("stop-process|spps")
_KILL_ALIAS = _program("kill")
_KILLER = _program("taskkill|stop-process|spps|kill")
_PKILL = _program("pkill|killall")
_WMIC = _program("wmic")
_START_PROCESS = _program("start-process|saps")
_LIST = _program("pgrep|pidof|tasklist")
_GET_PROCESS = _program("get-process|gps|ps")
_CIM = _program("(?:get|remove)-(?:ciminstance|wmiobject)|invoke-(?:cim|wmi)method|gcim|gwmi|icim|iwmi|rcim|rwmi")
_CIM_KILLER = _program("(?:remove-(?:ciminstance|wmiobject)|rcim|rwmi)|(?:invoke-(?:cim|wmi)method|icim|iwmi)(?=[^|;\n]*\\bterminate\\b)")
_SHELL = _program(r"powershell|pwsh|cmd|bash|sh|zsh|pythonw?(?:\d[\d.]*)?|py")
_NET_LIST = re.compile(r"Process\]::GetProcesses(?:ByName)?\b", re.IGNORECASE)
_KILL_METHOD = re.compile(r"\.(?:kill|terminate)\(|(?:%|\bforeach(?:-object)?)\s+(?:-membername\s+)?[\"']?kill\b", re.IGNORECASE)

_IMAGE = re.compile(r"(?://?|-)im(?![\w.-])", re.IGNORECASE)
_FILTER = re.compile(r"(?://?|-)fi(?![\w.-])", re.IGNORECASE)
_PID = re.compile(r"(?://?|-)pid(?![\w.-])", re.IGNORECASE)
_NAME = re.compile(r"\s-(?:n(?:a(?:me?)?)?|pr\w*)(?![\w-])", re.IGNORECASE)
_NUMBER = re.compile(r"(?<!\S)[\"']?\d+(?=[\"']?(?:[\s,)]|$))|(?<=,)\d+")
# The selection names a process or its parent by number: the way to what one has started oneself.
_NARROW = re.compile(
    r"\b(?:Parent)?ProcessId\s*(?:=|-[ic]?(?:eq|in)\b)|\b(?:Id|PPID)\s+-[ic]?(?:eq|in)\b|-contains\s+\$\w+\.(?:Process)?Id\b"
    r"|\bPID[\s\x01]+eq\b|\$\d\s*==\s*[\"']?[\d$]", re.IGNORECASE)
_NARROW_OPTION = re.compile(r"\b(?:pgrep|pkill|ps)\b[^|;\n]*\s(?:-[pPgs]|--p?pid|--parent|--pgroup|--session)(?![\w-])")
_ASSIGN = re.compile(
    r"^\s*(?:\[[\w.\[\]]+\]\s*|(?:export|local|declare|set)\s+\"?)?\$?(?:\w+:)?(\w+)\s*(\+?)=(?!=)"
    r"|\bfor(?:each)?\s*\(?\s*\$?(\w+)\s+in\b|\b(?:read|mapfile|readarray)\s+(?:-\w+\s+)*(\w+)", re.IGNORECASE)
_BLOCK_ARGUMENT = re.compile(r"(?:[%?@=(,]|\b(?:foreach|where)(?:-object)?|\b(?:invoke-command|start-job)|\s-\w+)\s*$", re.IGNORECASE)
_PS_TAIL = re.compile(r"(?:\s-c(?:ommand)?\s+|^\s+)(?=[^-\s\"'/])(.*)", re.IGNORECASE | re.DOTALL)

_PY_RUNS = {"run", "Popen", "call", "check_call", "check_output", "system", "popen", "getoutput", "getstatusoutput"}
_PY_KILL = re.compile(r"\.(?:kill|terminate|send_signal)\(")
_PY_NARROW = re.compile(r"(?<!for )\bp?pid\b(?:'\]|\(\))?\s+(?:==|in)\s")


def _closing(text: str, at: int) -> int:
    depth = 0
    for index in range(at, len(text)):
        depth += {"(": 1, ")": -1}.get(text[index], 0)
        if not depth:
            return index
    return len(text)


def _scan(text: str, kind: str) -> tuple[str, list[tuple[int, str, bool]]]:
    """The text at the same positions with quoted parts made inert, and those parts: where, what, and whether a heredoc."""
    out, strings, waiting = list(text), [], []
    at, size, escape = 0, len(text), _ESCAPE[kind]

    def inert(start: int, end: int) -> None:
        for index in range(start, min(end, size)):
            if _ACTIVE.match(text[index]):
                out[index] = _INERT

    def blank(start: int, end: int) -> None:
        out[start:end] = " " * (end - start)

    while at < size:
        char = text[at]
        if char == escape and at + 1 < size:
            if text[at + 1] in "\r\n":
                end = at + (3 if text.startswith("\r\n", at + 1) else 2)
                blank(at, end)
                at = end
                continue
            if kind != "posix":
                out[at] = _INERT
            inert(at + 1, at + 2)
            at += 2
        elif char == '"' or (char == "'" and kind != "cmd"):
            start = at
            if kind == "ps" and text[at - 1:at] == "@" and text[at + 1:at + 2] in ("\r", "\n"):
                end = text.find(f"\n{char}@", at)
                end = size if end < 0 else end + 1
                inert(at + 1, end)
                strings.append((start, text[at + 1:end], False))
                at = end + 1
                continue
            content, at = [], at + 1
            while at < size:
                now, following = text[at], text[at + 1:at + 2]
                if now == char:
                    if kind != "ps" or following != char:
                        break
                    content.append(char)
                    at += 2
                elif char == '"' and following and (now == "`" if kind == "ps" else now == "\\" and following in ('"' if kind == "cmd" else '"\\$`')):
                    content.append(following)
                    inert(at, at + 2)
                    at += 2
                elif char == '"' and kind != "cmd" and now == "$" and following == "(":
                    end = _closing(text, at + 1)
                    neutral, found = _scan(text[at + 2:end], kind)
                    out[at + 2:end] = neutral
                    strings += [(at + 2 + place, inner, here) for place, inner, here in found]
                    content.append(text[at:end + 1])
                    at = end + 1
                else:
                    content.append(now)
                    inert(at, at + 1)
                    at += 1
            strings.append((start, "".join(content), False))
            at += 1
        elif kind == "ps" and text.startswith("<#", at):
            end = text.find("#>", at)
            end = size if end < 0 else end + 2
            blank(at, end)
            at = end
        elif char == "#" and kind != "cmd" and (not at or text[at - 1] in " \t\r\n;(|&"):
            end = text.find("\n", at)
            end = size if end < 0 else end
            blank(at, end)
            at = end
        elif kind == "posix" and text.startswith("<<<", at):
            at += 3
        elif kind == "posix" and (heredoc := _HEREDOC.match(text, at)):
            waiting.append((at, heredoc[3], bool(heredoc[1])))
            at = heredoc.end()
        elif char == "\n" and waiting:
            at += 1
            for place, word, tabs in waiting:
                start = end = at
                while at < size:
                    end, stop = at, text.find("\n", at)
                    stop = size if stop < 0 else stop
                    line, at = text[at:stop].rstrip("\r"), min(stop + 1, size)
                    if (line.lstrip("\t") if tabs else line) == word:
                        break
                else:
                    end = size
                strings.append((place, text[start:end], True))
                last = at - 1 if at > start and text[at - 1] == "\n" else at
                out[start:last] = _INERT * (last - start)
            waiting.clear()
        else:
            at += 1
    return "".join(out), strings


def _statements(text: str, kind: str) -> list[tuple[int, int]]:
    """Commands that share data by a pipe or by nesting stay together. What only follows another is apart from it."""
    spans, stack, begin = [], [], 0
    for at, char in enumerate(text):
        before, after = text[at - 1:at], text[at + 1:at + 2]
        cut = False
        if char in "({":
            if kind == "posix":
                if char == "{":
                    continue
                inline = before in ("$", "<", ">")
            else:
                inline = kind == "cmd" or char == "(" or bool(_BLOCK_ARGUMENT.search(text, begin, at))
            cut = not inline and not any(stack)
            stack.append(inline)
        elif char in ")}":
            if kind == "posix" and char == "}":
                continue
            inline = stack.pop() if stack else False
            cut = not inline and not any(stack)
        elif char == ";":
            cut = not any(stack)
        elif char == "\n":
            piped = text[begin:at].rstrip().endswith("|") or text[at:at + 200].lstrip().startswith("|")
            cut = not piped and not any(stack)
        elif char == "&":
            redirect = before in ("<", ">") or after == ">"
            cut = not redirect and not any(stack) and (kind != "ps" or "&" in (before, after))
        elif char == "|":
            cut = after == "|" and not any(stack)
        if cut:
            spans.append((begin, at))
            begin = at + 1
    spans.append((begin, len(text)))
    return spans


def _arguments(text: str, at: int) -> str:
    return re.compile(r"[^|;&\n}]*").match(text, at)[0]


def _by_name(part: str, raw: str, kind: str) -> str | None:
    """A stop whose own arguments name what it stops."""
    for found in _TASKKILL.finditer(part):
        arguments = _arguments(part, found.end())
        if _IMAGE.search(arguments):
            return "taskkill_image"
        if _FILTER.search(arguments) and not _PID.search(arguments) and not _NARROW.search(raw):
            return "taskkill_filter"
    for program in (_STOP_PROCESS, _KILL_ALIAS)[:2 if kind == "ps" else 1]:
        if any(_NAME.search(_arguments(part, found.end())) for found in program.finditer(part)):
            return "stop_process_name"
    for found in _PKILL.finditer(part):
        if found[1].lower() == "killall" or not _NARROW_OPTION.search(part):
            return "pkill_name"
    for found in _WMIC.finditer(part):
        arguments = raw[found.end():]
        if re.search(r"\bprocess\b.*\b(?:delete|terminate)\b", arguments, re.IGNORECASE | re.DOTALL) and not (
                _NARROW.search(arguments) or re.search(r"\bprocess\s+\d+\b", arguments, re.IGNORECASE)):
            return "wmic_process"
    if _START_PROCESS.search(part) and re.search(r"\btaskkill\b", raw, re.IGNORECASE) and _IMAGE.search(raw):
        return "taskkill_image"
    return None


def _lists(part: str, raw: str) -> bool:
    """Whether it takes processes from all of the PC."""
    return bool(
        _LIST.search(part) or _NET_LIST.search(part)
        or (_CIM.search(part) and re.search(r"\bWin32_Process\b", raw, re.IGNORECASE))
        or any(not re.search(r"\s-id\b", _arguments(part, found.end()), re.IGNORECASE) for found in _GET_PROCESS.finditer(part)))


def _stops(part: str) -> bool:
    """Whether it stops something that is not given as a plain number."""
    for found in _KILLER.finditer(part):
        arguments = _arguments(part, found.end())
        if re.match(r"\s*-(?:0|l)\b", arguments):  # Asks only.
            continue
        if "$" in arguments or "`" in arguments or not _NUMBER.search(arguments):
            return True
    return bool(_KILL_METHOD.search(part) or _CIM_KILLER.search(part))


def _inner_kind(program: str) -> str:
    name = re.split(r"[\\/]", program.lower())[-1].removesuffix(".exe")
    if name in ("powershell", "pwsh"):
        return "ps"
    if name in ("bash", "sh", "zsh"):
        return "posix"
    if name == "cmd":
        return "cmd"
    return "python" if re.fullmatch(r"pythonw?[\d.]*|py", name) else ""


def _inspect(text: str, kind: str, depth: int = 0) -> str | None:
    if depth > 4:
        return None
    if kind == "python":
        return _inspect_python(text, depth)
    neutral, strings = _scan(text, kind)
    chosen: set[str] = set()  # Variables that hold processes taken from all of the PC.
    for begin, end in _statements(neutral, kind):
        part, raw = neutral[begin:end], text[begin:end]
        if rule := _by_name(part, raw, kind):
            return rule
        broad = not _NARROW.search(raw) and not _NARROW_OPTION.search(part) and (_lists(part, raw) or any(
            re.search(rf"\$\{{?(?:\w+:)?{name}\b|[%!]{name}\b", raw, re.IGNORECASE) for name in chosen))
        if broad and _stops(part):
            return "selected_processes"
        if found := _ASSIGN.search(part):
            name = (found[1] or found[3] or found[4]).lower()
            if broad:
                chosen.add(name)
            elif not found[2]:
                chosen.discard(name)
        for found in _SHELL.finditer(part):
            inner, start = _inner_kind(found[1]), begin + found.end()
            stop = start + len(re.compile(r"[^|;&\n]*").match(part, found.end())[0])
            for place, content, heredoc in strings:
                if start <= place < stop and (inner != "python" or heredoc or text[:place].rstrip().endswith("-c")):
                    if rule := _inspect(content, inner, depth + 1):
                        return rule
            if inner == "ps" and (tail := _PS_TAIL.search(text[start:stop])):
                if rule := _inspect(tail[1], inner, depth + 1):
                    return rule
    return None


def _inspect_python(code: str, depth: int) -> str | None:
    try:
        nodes = list(ast.walk(ast.parse(textwrap.dedent(code))))
    except (SyntaxError, ValueError):
        return None
    chosen = set()

    def broad(source: str) -> bool:
        return not _PY_NARROW.search(source) and ("process_iter(" in source or any(re.search(rf"\b{name}\b", source) for name in chosen))

    for node in nodes:
        if isinstance(node, ast.Assign) and broad(ast.unparse(node.value)):
            chosen.update(target.id for target in node.targets if isinstance(target, ast.Name))
    for node in nodes:
        if isinstance(node, (ast.For, ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            over = node.iter if isinstance(node, ast.For) else node.generators[0].iter
            whole = ast.unparse(node)
            if broad(ast.unparse(over)) and _PY_KILL.search(whole) and not _PY_NARROW.search(whole):
                return "selected_processes"
        if not isinstance(node, ast.Call) or not node.args:
            continue
        if getattr(node.func, "attr", getattr(node.func, "id", "")) not in _PY_RUNS:
            continue
        given = node.args[0]
        if isinstance(given, ast.Constant) and isinstance(given.value, str):
            if rule := _inspect(given.value, "cmd" if os.name == "nt" else "posix", depth + 1):
                return rule
        elif isinstance(given, (ast.List, ast.Tuple)) and given.elts:
            words = [item.value if isinstance(item, ast.Constant) and isinstance(item.value, str) else "$value" for item in given.elts]
            inner = _inner_kind(words[0])
            texts = [(word, inner) for before, word in zip(words, words[1:]) if inner != "python" or before == "-c"] if inner else []
            texts.append((" ".join(_ACTIVE.sub(_INERT, word) for word in words), "posix"))
            for text, kind in texts:
                if rule := _inspect(text, kind, depth + 1):
                    return rule
    return None


def broad_stop(command: str, shell: str = "") -> str | None:
    """The name of the rule that the command breaks, or None. ``shell`` also takes ``python`` for code."""
    text = str(command or "")
    if not _STOP_WORDS.search(text):
        return None
    kind = {"powershell": "ps", "pwsh": "ps", "cmd": "cmd", "python": "python"}.get(str(shell or "").lower(), "posix")
    return _inspect(text, kind)


def refusal(command: str, shell: str = "", *, tool: str = "") -> str | None:
    """Why the command does not run. Neither the answer nor the log repeats the command, which can hold a secret."""
    try:
        rule = broad_stop(command, shell)
    except Exception as exc:  # A command that this cannot read is not refused for it.
        logger.warning("process_guard: unchecked tool=%s shell=%s error=%s", tool, shell, type(exc).__name__)
        return None
    if rule is None:
        return None
    logger.warning("process_guard: refused rule=%s tool=%s shell=%s", rule, tool, shell)
    return (f"プロセスを名前・パス・実行ファイルの条件で止めるコマンドなので、実行しませんでした（process_guard: {rule}）。"
            "本番の AoiTalk やほかの担当の作業まで止まります。自分が起動したプロセスの PID を、開始時刻・コマンドライン・親の PID で"
            "確かめ、その番号だけを指定してください（例: Stop-Process -Id 1234、taskkill /PID 1234 /T /F）。"
            "execute_command で始めた物は stop_command で止められます。")


class ProcessGuard(BasePlugin):
    """The same check before each command of a KT creature and of its sub-agents."""

    name = "process_guard"
    priority = 1
    inherit_fork_policy = True
    guards_calls = True
    copied_to_subagents = False

    async def pre_tool_execute(self, args, **kwargs):
        tool = kwargs.get("tool_name")
        if tool == "bash":
            reason = refusal(args.get("command", ""), args.get("type") or "bash", tool="kt.bash")
        elif tool == "python":
            reason = refusal(args.get("code", ""), "python", tool="kt.python")
        else:
            return None
        if reason:
            raise PluginBlockError(reason)
        return None


def claude_hook(program: str) -> dict:
    """Claude Code's setting that runs this file before each Bash command. ``program`` is where this file stays."""
    words = [str(word).replace("\\", "/") for word in (sys.executable, "-I", "-S", program)]
    command = " ".join(f'"{word}"' if " " in word else word for word in words)
    return {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command, "timeout": 30}]}]}


def main() -> int:
    """Claude Code gives the call as JSON. 2 refuses it and hands stderr to the model."""
    call = json.loads(sys.stdin.buffer.read().decode("utf8"))
    reason = refusal((call.get("tool_input") or {}).get("command", ""), "bash", tool="claude.Bash")
    if reason:
        sys.stderr.reconfigure(encoding="utf8", errors="replace")
        print(reason, file=sys.stderr)
    return 2 if reason else 0


if __name__ == "__main__":
    raise SystemExit(main())
