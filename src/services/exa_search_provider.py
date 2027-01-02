"""Keyless Exa MCP transport for the opt-in ordinary web search route."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from html import unescape

import httpx

from .. import __version__
from .outbound_privacy_service import EgressDescriptor, OutboundPrivacyGateway, PrivacyError


EXA_MCP_URL = "https://mcp.exa.ai/mcp"
_DESCRIPTOR = EgressDescriptor(
    action="web_search", transport="httpx.AsyncClient.stream:POST",
    destination=EXA_MCP_URL, provider="exa", tool="web_search",
)
_RESPONSE_LIMIT = 512 * 1024
_QUERY_BYTE_LIMIT = 16 * 1024
EXA_HIGHLIGHT_LIMIT = 1200
_PROTOCOL_VERSION = "2025-03-26"
_REQUEST_ID = "search"
_SSE_LINE_END = re.compile(rb"\r\n?|\n")
_RESULT_SEPARATOR = re.compile(r"\n[ \t]*\n---[ \t]*\n[ \t]*\n(?=Title:)")
_RESULT_HEADER = re.compile(
    r"\ATitle:([^\n]*)\nURL:([^\n]*)"
    r"(?:\nPublished:([^\n]*))?(?:\nAuthor:[^\n]*)?"
    r"(?:\nHighlights:(.*))?\s*\Z", re.DOTALL,
)
_PUBLISHED = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})?)?")
_UNSAFE_TEXT = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")
_MARKDOWN_LINK = re.compile(r"!?\[([^\[\]\n]{0,512})\](?:\([^()\n]{0,2048}\)|\[[^\[\]\n]{0,512}\])")
_MARKDOWN_REFERENCE = re.compile(r"(?m)^[ \t]*\[[^\[\]\n]+\]:[^\n]*$")
_MARKDOWN_LITERAL = re.compile(r"([\\`*_\[\]<>~]|(?m:^[-+#>]|^\d+[.)](?=\s)))")
_EMPTY_TEXT = {"no results", "no results found", "no search results found"}


class ExaSearchError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ExaSearchHit:
    title: str
    url: str
    snippet: str
    published_at: str | None


def _clean_text(value: str, limit: int, *, multiline: bool = False) -> str:
    text = re.sub(r"<[^<>]*>", " ", unescape(value))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _MARKDOWN_LINK.sub(r"\1", _MARKDOWN_REFERENCE.sub("", text))
    lines = [" ".join(_UNSAFE_TEXT.sub(" ", line).split()) for line in text.split("\n")]
    if multiline:
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    else:
        text = " ".join(filter(None, lines))
    if len(text) <= limit:
        return text
    # Keep a whole final table row when possible.
    prefix = text[:limit - 1].rstrip()
    if multiline and text[len(prefix)] != "\n":
        whole_lines, _, _ = prefix.rpartition("\n")
        if whole_lines and len(whole_lines) >= limit // 2:
            return whole_lines.rstrip() + "\n…"
    return prefix + "…"


def literal_exa_text(text: str) -> str:
    """Escape untrusted Markdown while leaving table cell separators readable."""
    return _MARKDOWN_LITERAL.sub(lambda match: (
        "\\" + match[0] if len(match[0]) == 1 else match[0][:-1] + "\\" + match[0][-1]
    ), text)


def _published_date(value: str) -> str | None:
    value = value.strip()
    if not _PUBLISHED.fullmatch(value):
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        datetime.fromisoformat(value)
    except ValueError:
        return None
    return value


def _json_object(data: bytes) -> dict:
    try:
        obj = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ExaSearchError("provider_response_invalid") from None
    if not isinstance(obj, dict):
        raise ExaSearchError("provider_response_invalid")
    return obj


async def _read_response(response: httpx.Response, request_id: str) -> dict:
    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in {"application/json", "text/event-stream"}:
        raise ExaSearchError("provider_response_invalid")
    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
        raise ExaSearchError("provider_response_invalid")

    chunks = response.aiter_bytes()
    try:
        return await _decode_response(chunks, sse=content_type == "text/event-stream", request_id=request_id)
    finally:
        if not response.is_closed:
            # Let HTTPX's nested readers unwind in the same task. SSE may stay
            # open, so discard any trailing events only for a short window.
            try:
                async with asyncio.timeout(0.2):
                    async for _ in chunks:
                        await asyncio.sleep(0)
            except (TimeoutError, httpx.HTTPError):
                pass


async def _decode_response(chunks: AsyncIterator[bytes], *, sse: bool, request_id: str) -> dict:
    received = 0
    buffer = bytearray()
    data_lines: list[bytes] = []
    skip_lf = False
    async for chunk in chunks:
        received += len(chunk)
        if received > _RESPONSE_LIMIT:
            raise ExaSearchError("provider_response_invalid")
        buffer.extend(chunk.removeprefix(b"\n") if skip_lf else chunk)
        skip_lf = False
        if not sse:
            continue

        # An SSE response can stay open after the JSON-RPC reply. Consume
        # complete events only and return as soon as our reply arrives.
        offset = 0
        for ending in _SSE_LINE_END.finditer(buffer):
            line = bytes(buffer[offset:ending.start()]).removeprefix(b"\xef\xbb\xbf")
            offset = ending.end()
            skip_lf = offset == len(buffer) and ending[0] == b"\r"
            if not line and data_lines:
                obj = _json_object(b"\n".join(data_lines))
                data_lines.clear()
                if obj.get("id") == request_id and "method" not in obj:
                    return obj
            elif line.startswith(b"data:"):
                data_lines.append(line[5:].removeprefix(b" "))
        del buffer[:offset]

    if not sse:
        return _json_object(buffer)
    raise ExaSearchError("provider_response_invalid")


def _rpc_result(reply: dict, request_id: str) -> dict:
    if reply.get("jsonrpc") != "2.0" or reply.get("id") != request_id or "method" in reply:
        raise ExaSearchError("provider_response_invalid")
    if "error" in reply:
        raise ExaSearchError("provider_failed")
    result = reply.get("result")
    if not isinstance(result, dict):
        raise ExaSearchError("provider_response_invalid")
    return result


async def _post_mcp(
    client: httpx.AsyncClient, message: dict, headers: dict[str, str] | None = None,
) -> tuple[dict, httpx.Headers]:
    request_id = message.get("id")
    async with client.stream(
        "POST", EXA_MCP_URL, json={"jsonrpc": "2.0", **message}, headers=headers,
    ) as response:
        # HTTPX extracts Set-Cookie automatically, even when a body is streamed.
        client.cookies.clear()
        if response.status_code in {401, 403}:
            raise ExaSearchError("provider_access_denied")
        if response.status_code == 429:
            raise ExaSearchError("provider_rate_limited")
        response.raise_for_status()
        if request_id is None and response.status_code == 202:
            return {}, response.headers
        if request_id is None or response.status_code != 200:
            raise ExaSearchError("provider_response_invalid")
        return _rpc_result(await _read_response(response, request_id), request_id), response.headers


async def _initialize(client: httpx.AsyncClient) -> dict[str, str]:
    result, response_headers = await _post_mcp(client, {
        "id": "init", "method": "initialize",
        "params": {
            "protocolVersion": _PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "AoiTalk", "version": __version__},
        },
    })
    capabilities = result.get("capabilities")
    server = result.get("serverInfo")
    if (
        result.get("protocolVersion") != _PROTOCOL_VERSION
        or not isinstance(capabilities, dict) or not isinstance(capabilities.get("tools"), dict)
        or not isinstance(server, dict)
        or any(not isinstance(server.get(key), str) or not server[key] for key in ("name", "version"))
    ):
        raise ExaSearchError("provider_response_invalid")
    headers = {"MCP-Protocol-Version": _PROTOCOL_VERSION}
    sessions = response_headers.get_list("Mcp-Session-Id")
    if sessions:
        if len(sessions) != 1 or not re.fullmatch(r"[\x21-\x7e]{1,1024}", sessions[0]):
            raise ExaSearchError("provider_response_invalid")
        headers["Mcp-Session-Id"] = sessions[0]
    await _post_mcp(client, {"method": "notifications/initialized"}, headers)
    return headers


def _parse_hits(
    result: dict, limit: int, safe_url: Callable[[str], str | None],
) -> list[ExaSearchHit]:
    if result.get("isError", False) is not False:
        raise ExaSearchError("provider_failed")
    content = result.get("content")
    if not isinstance(content, list):
        raise ExaSearchError("provider_response_invalid")

    hits: dict[str, ExaSearchHit] = {}
    malformed = False
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "text" or not isinstance(block.get("text"), str):
            malformed = True
            continue
        text = block["text"].replace("\r\n", "\n").replace("\r", "\n").strip()
        if text.casefold().rstrip(".! ") in _EMPTY_TEXT:
            continue
        for record in _RESULT_SEPARATOR.split(text):
            match = _RESULT_HEADER.fullmatch(record)
            if not match:
                malformed = True
                continue
            title, url, published, highlights = match.groups("")
            url = url.strip()
            cleaned_url = None
            if len(url) <= 2048 and not (_UNSAFE_TEXT.search(url) or re.search(r"[\s\\<>]", url)):
                cleaned_url = safe_url(url)
            cleaned_title = _clean_text(title, 240)
            if not cleaned_title or not cleaned_url or len(cleaned_url) > 2048:
                malformed = True
                continue
            hits.setdefault(cleaned_url, ExaSearchHit(
                cleaned_title, cleaned_url, _clean_text(highlights, EXA_HIGHLIGHT_LIMIT, multiline=True),
                _published_date(published),
            ))
            if len(hits) >= limit:
                return list(hits.values())
    if not hits and malformed:
        raise ExaSearchError("provider_response_invalid")
    return list(hits.values())


async def search_exa(
    query: str,
    max_results: int,
    *,
    gateway: OutboundPrivacyGateway,
    timeout: httpx.Timeout,
    safe_url: Callable[[str], str | None],
) -> list[ExaSearchHit]:
    limit = max(1, min(max_results, 10))

    async def send(payload: Mapping) -> list[ExaSearchHit]:
        protected = payload.get("query") if isinstance(payload, Mapping) else None
        if not isinstance(protected, str) or not protected.strip():
            raise PrivacyError("Exa search privacy boundary returned no protected query")
        if len(protected) > _QUERY_BYTE_LIMIT:
            raise PrivacyError("Exa search protected query exceeds the byte limit")
        try:
            encoded_query = protected.encode("utf-8")
        except UnicodeEncodeError:
            raise PrivacyError("Exa search protected query is not valid UTF-8") from None
        if len(encoded_query) > _QUERY_BYTE_LIMIT:
            raise PrivacyError("Exa search protected query exceeds the byte limit")
        request = {
            "id": _REQUEST_ID, "method": "tools/call",
            "params": {"name": "web_search_exa", "arguments": {"query": protected, "numResults": limit}},
        }
        # Use a fresh client without host credentials, environment proxies,
        # redirect following or cookies from any other search provider.
        try:
            deadline = timeout.read if timeout.read is not None else 10.0
            async with asyncio.timeout(deadline):
                async with httpx.AsyncClient(
                    timeout=timeout, trust_env=False, follow_redirects=False,
                    headers={
                        "User-Agent": f"AoiTalk/{__version__}",
                        "Accept": "application/json, text/event-stream",
                        "Accept-Encoding": "identity",
                    },
                ) as client:
                    # Exa returns 405 for session DELETE. Closing the one-use
                    # client ends our side of the session, including on failure.
                    headers = await _initialize(client)
                    result, _ = await _post_mcp(client, request, headers)
                    return _parse_hits(result, limit, safe_url)
        except (TimeoutError, httpx.TimeoutException):
            raise ExaSearchError("engine_timeout") from None
        except httpx.HTTPError:
            raise ExaSearchError("egress_unreachable") from None

    return await gateway.execute(
        {"query": query}, provider="exa", descriptor=_DESCRIPTOR, sender=send,
        base_url=EXA_MCP_URL, source_kind="web_search",
    )
