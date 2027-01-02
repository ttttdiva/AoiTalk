"""Read what a worker declared about its own completion."""
from __future__ import annotations

import ast
import io
import json
import tokenize
from typing import Any, Mapping

from src.llm.text_records import log_dropped, read_records

RESOLVED_OBJECTIVE_STATES = frozenset({"completed", "resolved", "verified_noop", "condition_not_met"})


def _report(output: Any, text: str) -> dict:
    """Combine typed submissions with explicit lines in a worker's report."""
    report = dict(output) if isinstance(output, Mapping) else {"text": output}
    labels = ("completion", "remaining", "held", "unresolved", "objectives")
    extra = {}
    dropped = 0
    for raw in (report.get("text"), report.get("summary"), text):
        if not isinstance(raw, str) or not raw:
            continue
        for key, value in read_records(raw, labels, job="worker_completion"):
            if key == "completion":
                if value.lower() not in {"complete", "incomplete"}:
                    dropped += 1
                elif value.lower() == "incomplete" or key not in report:
                    report[key] = value
            elif _has_work(value):
                extra.setdefault(key, []).append(value)
    for key, values in extra.items():
        combined = _values(report, key) + values
        report[key] = combined[0] if len(combined) == 1 else combined
    log_dropped("worker_completion", dropped)
    return report


def format_remaining(value: Any) -> str:
    """Render model-provided remaining-work arrays as plain bullet points.

    Old records may contain a bounded Python list repr. Parse only string
    lists (never execute input); for an old clipped repr preserve complete
    items and mark the omitted fragment instead of inventing a task.
    """
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        if not all(isinstance(item, str) for item in value):
            return json.dumps(value, ensure_ascii=False, default=str)
        items = [item.strip() for item in value if item.strip()]
        return "\n".join("- " + item for item in items)
    text = str(value).strip()
    if text.startswith("[") and len(text) <= 12000:
        for parse in (json.loads, ast.literal_eval):
            try:
                parsed = parse(text)
            except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
                continue
            if isinstance(parsed, list) and all(isinstance(x, str) for x in parsed):
                return format_remaining(parsed)
        # Historical events were truncated to 500 chars mid-list.
        # Extract only complete quoted strings, in order.
        if text[1:].lstrip().startswith(("'", '"')):
            items = []
            try:
                for token in tokenize.generate_tokens(io.StringIO(text).readline):
                    if token.type == tokenize.STRING:
                        item = ast.literal_eval(token.string)
                        if isinstance(item, str):
                            items.append(item)
                    elif token.type not in (tokenize.OP, tokenize.NEWLINE, tokenize.NL, tokenize.ENDMARKER):
                        break
            except (tokenize.TokenError, ValueError, SyntaxError):
                pass
            if items:
                return format_remaining(items) + "\n（以降の旧記録は省略されています）"
    return text


def _has_work(value: Any) -> bool:
    """Read declared fields, including serialized empty values in old records."""
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return value.strip() not in {"", "[]", "{}", "null"}
    if isinstance(value, Mapping):
        return any(_has_work(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_work(item) for item in value)
    return bool(value)


def _values(output: Mapping, key: str) -> list[Any]:
    value = output.get(key)
    if isinstance(value, (list, tuple)):
        return [item for item in value if _has_work(item)]
    return [value] if _has_work(value) else []


def _description(item: Any) -> str:
    if not isinstance(item, Mapping):
        return str(item).strip()
    subject = next((str(item[key]).strip() for key in ("objective", "description", "path", "name", "title")
                    if _has_work(item.get(key))), "")
    reason = str(item.get("reason") or "").strip()
    if subject and reason and subject != reason:
        return subject + ": " + reason
    return subject or reason or json.dumps(item, ensure_ascii=False, default=str)


def resolution_problems(output: Mapping) -> list[str]:
    """Read declared unresolved work without turning questions into blockers.

    This checks consistency of the worker's report, not whether reported
    evidence is true. It must never authorize a deletion or replace the
    independent candidate/side-effect measurements.
    """
    problems = []
    for key, label in (("held", "未解決"), ("unresolved", "未解決"), ("objectives", "未達の成果")):
        for item in _values(output, key):
            if isinstance(item, Mapping):
                status = str(item.get("status") or "").strip().lower()
                resolved = status in RESOLVED_OBJECTIVE_STATES
                if resolved and _has_work(item.get("evidence")):
                    continue
                if resolved:
                    problems.append(label + ": " + _description(item) + "（解消した根拠が未記録）")
                    continue
            problems.append(label + ": " + _description(item))
    return list(dict.fromkeys(problems))


def read_completion(output_json: Any, text: str = "", *, require_resolution: bool = False) -> tuple[str | None, str]:
    report = _report(output_json, text)
    value = report.get("completion")
    completion = value.strip().lower() if isinstance(value, str) else None
    if completion not in {"complete", "incomplete"}:
        completion = None
    remaining = report.get("remaining")
    details = [format_remaining(remaining)] if _has_work(remaining) else []
    if require_resolution:
        details.extend(resolution_problems(report))
    if details:
        # A successful tool/process exit and a model's "complete" flag do
        # not erase declared unfinished work. Existing continuation/recovery
        # decides how to proceed; this never creates a human dependency.
        completion = "incomplete"
    return completion, "\n".join(dict.fromkeys(details))[:2000]
