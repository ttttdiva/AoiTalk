"""Search in a long tool list, and pages of an input that is too long for one message."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace

from src.tools.core import ToolDefinition, ToolParam

SEARCH = "search_job_tools"
CALL = "call_job_tool"
CONTEXT = "read_job_context"
# Frequent operations stay one call away even with a large owner catalog.
_DIRECT = frozenset({
    "read_file", "edit_file", "write_file", "search_files", "list_directory",
    "execute_command", "read_command_output", "submit_job_result", CONTEXT, "cannot_complete_as_specified",
})


def lookup(tools, query="", offset=0):
    if not isinstance(query, str) or type(offset) is not int or offset < 0:
        raise ValueError("Invalid tool query")
    needle = query.strip().casefold()
    matches = []
    for tool in tools:
        if tool.name.casefold() == needle:
            return {"name": tool.name, "description": tool.description, "inputSchema": tool.to_json_schema()}
        if needle in tool.name.casefold() or needle in tool.description.casefold():
            matches.append(tool.name)
    return {"names": matches[offset:offset + 30], "total": len(matches)}


def _presentation_only(**kwargs):
    raise RuntimeError("Catalog calls must be resolved before dispatch")


def present(tools, *, native):
    if len(tools) <= 24 or any(t.name in {SEARCH, CALL} for t in tools):
        return tools, ()
    direct = [t for t in tools if t.name in _DIRECT]
    deferred = tuple(t for t in tools if t.name not in _DIRECT)
    direct.append(ToolDefinition(
        name=SEARCH, description="Search other granted tools by keyword. Exact name returns argument schema."
        + (" Use call_job_tool to invoke." if native else " Call the returned name directly."),
        function=_presentation_only, parameters=[
            ToolParam("query", "string"), ToolParam("offset", "integer", required=False, default=0),
        ],
    ))
    if native:
        direct.append(ToolDefinition(
            name=CALL, description="Invoke a granted tool found by search_job_tools. arguments_json encodes an object.",
            function=_presentation_only, parameters=[ToolParam("name", "string"), ToolParam("arguments_json", "string")],
        ))
    return direct, deferred


def context_tool():
    return ToolDefinition(
        name=CONTEXT, description="Read a referenced page of this Attempt's input, numbered from 1.",
        function=_presentation_only, parameters=[ToolParam("page", "integer")],
    )


def resolve(call, deferred):
    """Unwrap before authorization, auditing and checkpointing, preserving the wire call ID."""
    if call.get("name") != CALL or call.get("argument_error"):
        return call
    args = call["args"]
    name = args.get("name")
    if (set(args) == {"name", "arguments_json"} and isinstance(args["arguments_json"], str)
            and any(tool.name == name for tool in deferred)):
        try:
            values = json.loads(args["arguments_json"])
        except (ValueError, RecursionError):
            values = None
        if isinstance(values, dict):
            return {**call, "name": name, "args": values}
    return {**call, "argument_error": "Expected a granted extra tool and JSON object arguments."}


def fingerprint(*parts):
    raw = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8", "backslashreplace")).hexdigest()


def project_documents(attempt):
    """Each document once; a long one becomes pages the worker reads when it needs them."""
    documents, pages, seen = [], [], set()
    for doc in attempt.documents:
        identity = (doc.kind, doc.title, doc.text, doc.ref)
        if identity in seen:
            continue
        seen.add(identity)
        if len(doc.text) > 6000:
            start = len(pages) + 1
            pages.extend(doc.text[i:i + 5000] for i in range(0, len(doc.text), 5000))
            ref = str(start) if start == len(pages) else f"{start}～{len(pages)}"
            doc = replace(doc, text=f"{doc.text[:660]}…（以下は read_job_context(page={ref}) で全文を確認してください。）")
        documents.append(doc)
    return tuple(documents), tuple(pages)
