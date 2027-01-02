"""Grok (xAI) X search tool integration."""
import os
import json
import time
from datetime import datetime
from typing import List, Optional

import requests
from types import SimpleNamespace

from ..external_llm_permission import check_permission_sync
from ..external.x_search_mcp.api_client import (
    XAI_DEFAULT_API_BASE,
    XAI_DEFAULT_MODEL_NAME,
    append_x_citations,
    build_x_search_tool,
    normalize_usage,
    normalize_xai_response_usage,
    require_protected_x_payload,
    persist_xai_usage_sync as _persist_xai_usage_sync,
)
from ...services.outbound_privacy_service import (
    OutboundPrivacyGateway,
    get_privacy_policy_context,
)
from ...services.turn_context import get_turn_context
from ...services.search_egress_policy import (
    SearchEgressPreconditionError,
    assert_search_egress_approved,
    is_enterprise_profile,
)

from ..core import tool



def persist_usage_sync(*args, **kwargs):
    """Lazy seam for tests and the shared TokenUsage persistence path."""

    from ...llm.conversation_context import persist_usage_sync as _persist

    return bool(_persist(*args, **kwargs))


def persist_xai_usage_sync(usage, *, requested_model, latency_ms=0):
    """Persist xAI usage through this module's patchable sync seam."""

    return _persist_xai_usage_sync(
        usage,
        requested_model=requested_model,
        latency_ms=latency_ms,
        persistence_fn=persist_usage_sync,
    )

XAI_API_BASE = os.getenv('XAI_API_BASE', XAI_DEFAULT_API_BASE)
XAI_DEFAULT_MODEL = os.getenv('XAI_GROK_MODEL', XAI_DEFAULT_MODEL_NAME)
XAI_SYSTEM_PROMPT = (
    "あなたは速報性の高いニュースリサーチャーです。"
    "GrokのX検索ツールで取得した投稿の要点を2〜4個の箇条書きでまとめ、"
    "最終行に投稿へのURLまたはハンドルを提示してください。"
)

_GROK_PRIVACY_FAILURE = "Grok検索はプライバシー保護に失敗したため停止しました。"
_GROK_EGRESS_FAILURE = "Grok検索に到達できませんでした（egress_unreachable）。承認済みネットワーク経路を確認してください。"
_GROK_PROVIDER_FAILURE = "Grok検索に失敗しました。設定と承認済みエグレスを確認してください。"

_RECORDED_USAGE_RESPONSES: list[object] = []


def _grok_egress_descriptor(model: str, destination: str):
    try:
        from ...services.outbound_privacy_service import EgressDescriptor

        return EgressDescriptor(
            action="grok_x_search",
            transport="requests.post",
            destination=destination,
            provider="grok",
            tool="grok_x_search",
            model=model,
        )
    except ImportError:  # pragma: no cover - old stripped embeds
        return SimpleNamespace(
            action="grok_x_search",
            transport="requests.post",
            destination=destination,
            provider="grok",
            tool="grok_x_search",
            model=model,
        )


def _grok_privacy_gateway(config=None) -> OutboundPrivacyGateway:
    try:
        if config is None:
            from ...config import Config

            config = Config()
    except Exception as exc:
        raise RuntimeError("Grok検索のプライバシー設定を解決できません") from exc
    try:
        turn = get_turn_context()
    except Exception:
        turn = None
    inherited = get_privacy_policy_context()
    return OutboundPrivacyGateway(
        config,
        user_id=str(getattr(turn, "user_id", None) or ""),
        session_id=str(getattr(turn, "session_id", None) or ""),
        session_context=inherited.session_context,
        project_metadata=inherited.project_metadata,
    )


def _mark_usage_recorded(payload: object) -> bool:
    """Prevent accidental duplicate dashboard rows for one HTTP response."""

    if any(item is payload for item in _RECORDED_USAGE_RESPONSES):
        return True
    _RECORDED_USAGE_RESPONSES.append(payload)
    del _RECORDED_USAGE_RESPONSES[:-8]
    return False


def _parse_handles(raw_value: str) -> List[str]:
    """Normalize comma-separated handles into a clean list."""
    if not raw_value:
        return []
    handles = []
    for part in raw_value.replace('＠', '@').split(','):
        handle = part.strip()
        if not handle:
            continue
        if handle.startswith('@'):
            handle = handle[1:]
        if handle:
            handles.append(handle)
    return handles


def _validate_iso_date(value: str, label: str) -> Optional[str]:
    """Validate YYYY-MM-DD dates accepted by Grok."""
    if not value:
        return None
    try:
        datetime.fromisoformat(value)
    except ValueError as exc:  # pragma: no cover - simple validation
        raise ValueError(f"{label}はYYYY-MM-DD形式で指定してください: {value}") from exc
    return value


def _extract_text_from_response(payload: dict) -> str:
    """Extract assistant text from Grok response payload."""
    # 最優先: トップレベル output_text
    if payload.get('output_text'):
        if isinstance(payload['output_text'], list):
            return '\n'.join(str(t) for t in payload['output_text']).strip()
        return str(payload['output_text']).strip()
    # output 配列からメッセージを抽出
    outputs = payload.get('output', [])
    if not isinstance(outputs, list):
        outputs = []
    texts: List[str] = []
    for item in outputs:
        if isinstance(item, str):
            texts.append(item)
            continue
        if not isinstance(item, dict):
            continue
        if item.get('type') != 'message':
            continue
        content = item.get('content', [])
        if isinstance(content, str):
            if content:
                texts.append(content)
            continue
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, str):
                if block:
                    texts.append(block)
                continue
            if not isinstance(block, dict):
                continue
            block_type = block.get('type', '')
            if block_type in ('output_text', 'text'):
                text_value = block.get('text') or block.get('output_text')
                if text_value:
                    texts.append(str(text_value))
    if texts:
        return '\n'.join(texts).strip()
    return json.dumps(payload, ensure_ascii=False)


def _build_tool_config(
    allowed_handles: List[str],
    excluded_handles: List[str],
    from_date: Optional[str],
    to_date: Optional[str],
    enable_image_understanding: bool,
    enable_video_understanding: bool,
    max_results: int,
    freshness: str,
    search_mode: str,
    language: str,
) -> dict:
    tool_config = {
        'max_results': max_results,
        'search_mode': search_mode,
        'freshness': freshness,
        'language': language,
    }
    if allowed_handles:
        tool_config['allowed_x_handles'] = allowed_handles
    if excluded_handles:
        tool_config['excluded_x_handles'] = excluded_handles
    if from_date:
        tool_config['from_date'] = from_date
    if to_date:
        tool_config['to_date'] = to_date
    if enable_image_understanding:
        tool_config['enable_image_understanding'] = True
    if enable_video_understanding:
        tool_config['enable_video_understanding'] = True
    return tool_config


@tool
def grok_x_search(
    query: str,
    max_results: int = 8,
    allowed_x_handles: str = '',
    excluded_x_handles: str = '',
    from_date: str = '',
    to_date: str = '',
    freshness: str = 'auto',
    search_mode: str = 'auto',
    language: str = 'ja',
    enable_image_understanding: bool = False,
    enable_video_understanding: bool = False,
    temperature: float = 0.2,
    max_output_tokens: int = 900,
    timeout_seconds: int = 45,
) -> str:
    """Grok 4.1のX検索ツールで最新ポストを調査します"""
    print(f"[Tool] grok_x_search called: query_chars={len(str(query or ''))} max_results={max_results}")

    if not query or not query.strip():
        return "検索クエリを指定してください。"

    runtime_config = None
    if max_results < 1 or max_results > 25:
        return "max_resultsは1〜25の範囲で指定してください。"

    try:
        temperature = float(temperature)
    except (TypeError, ValueError):
        return "temperatureは数値で指定してください。"
    temperature = max(0.0, min(1.0, temperature))

    allowed_handles = _parse_handles(allowed_x_handles)
    excluded_handles = _parse_handles(excluded_x_handles)
    if allowed_handles and excluded_handles:
        return "allowed_x_handlesとexcluded_x_handlesは同時に指定できません。"

    try:
        parsed_from_date = _validate_iso_date(from_date, 'from_date')
        parsed_to_date = _validate_iso_date(to_date, 'to_date')
    except ValueError as exc:
        return str(exc)

    freshness = freshness.lower() if freshness else 'auto'
    search_mode = search_mode.lower() if search_mode else 'auto'

    api_key = os.getenv('XAI_API_KEY') or os.getenv('GROK_API_KEY')
    if not api_key:
        return "Grok X検索を使うにはXAI_API_KEY (またはGROK_API_KEY) を設定してください。"
    if is_enterprise_profile():
        from ...config import Config
        runtime_config = Config()
        try:
            assert_search_egress_approved(
                runtime_config,
                "grok",
                credential=api_key,
                endpoint=XAI_API_BASE,
            )
        except SearchEgressPreconditionError:
            return _GROK_EGRESS_FAILURE

    tool_entry = build_x_search_tool(
        allowed_handles, excluded_handles, parsed_from_date, parsed_to_date,
        enable_image_understanding, enable_video_understanding,
    )

    payload = {
        'model': XAI_DEFAULT_MODEL,
        'input': [
            {'role': 'system', 'content': XAI_SYSTEM_PROMPT},
            {'role': 'user', 'content': query.strip()},
        ],
        'tools': [tool_entry],
        'temperature': temperature,
        'max_output_tokens': max_output_tokens,
    }

    # The ordinary permission check is separate from the privacy transaction
    # and intentionally runs first.  A cancellation therefore cannot start a
    # sidecar/review callback or provider transport.  The gateway receives the
    # original payload only inside the sender boundary below.
    permission_query = query.strip()
    approved = check_permission_sync(
        tool_name="grok_x_search",
        tool_args={"query": permission_query, "max_results": max_results},
        description=f"X (Twitter) 検索: 「{permission_query}」",
    )
    if not approved:
        return "ユーザーによってX検索がキャンセルされました。"

    url = f"{XAI_API_BASE.rstrip('/')}/responses"
    headers = {
        'Authorization': f"Bearer {api_key}",
        'Content-Type': 'application/json'
    }

    try:
        gateway = _grok_privacy_gateway(runtime_config)
    except Exception:
        return _GROK_PRIVACY_FAILURE

    started_at = time.monotonic()
    try:
        execute_sync = getattr(gateway, "execute_sync", None)
        if not callable(execute_sync):
            return _GROK_PRIVACY_FAILURE

        def send(protected_payload):
            try:
                wire_payload = require_protected_x_payload(protected_payload)
            except (TypeError, ValueError) as exc:
                raise RuntimeError(
                    "privacy protection returned no protected xAI payload"
                ) from exc
            return requests.post(
                url,
                headers=headers,
                json=wire_payload,
                timeout=timeout_seconds,
                allow_redirects=False,
            )

        response = execute_sync(
            payload,
            provider="grok",
            descriptor=_grok_egress_descriptor(XAI_DEFAULT_MODEL, url),
            sender=send,
            base_url=XAI_API_BASE,
            source_kind="grok_x_search",
            model=XAI_DEFAULT_MODEL,
        )
    except requests.RequestException:
        return _GROK_EGRESS_FAILURE
    except Exception:
        return _GROK_PRIVACY_FAILURE

    if response.status_code >= 300:
        return _GROK_PROVIDER_FAILURE

    try:
        response_payload = response.json()
    except ValueError:
        return _GROK_PROVIDER_FAILURE

    # xAI Responses returns usage only on successful provider responses.  Keep
    # the direct tool on the same normalization/storage path as native LLM
    # clients, while treating persistence as best-effort for tool UX.
    usage = normalize_xai_response_usage(
        response_payload,
        normalizer=normalize_usage,
    )
    if usage and not _mark_usage_recorded(response_payload):
        try:
            persist_xai_usage_sync(
                usage,
                requested_model=XAI_DEFAULT_MODEL,
                latency_ms=max(0, int((time.monotonic() - started_at) * 1000)),
            )
        except Exception:
            # A dashboard/database outage must not hide a successful search.
            pass

    text = _extract_text_from_response(response_payload)
    text = str(gateway.restore_aliases(append_x_citations(text, response_payload)))
    if not text:
        text = json.dumps(response_payload, ensure_ascii=False)

    return text


__all__ = ['grok_x_search']
