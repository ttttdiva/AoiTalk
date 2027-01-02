"""Fail-closed HiAPI campaign admission and per-request accounting."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import re
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

import httpx

from .free_team_service import FreeTeamUnavailableError
from .runtime_policy_utils import config_get
from . import hiapi_campaign_ledger as ledger

# HiAPI's published completion capacity for the campaign's single model:
# https://hiapi.ai/en/models/deepseek-v4.deepseek-v4.1-flash
_FLASH_MAX_OUTPUT_TOKENS = 384_000
_START = datetime.fromisoformat('2026-11-24T17:00:00+09:00')
_END = datetime.fromisoformat('2026-12-01T17:00:00+09:00')
_HEADER = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_RESERVED = frozenset({'authorization', 'proxy-authorization', 'host', 'content-length', 'content-type', 'transfer-encoding', 'connection', 'cookie', 'set-cookie', 'accept', 'accept-encoding', 'user-agent', 'x-api-key', 'api-key'})

def valid_header_name(name: str) -> bool:
    lower = name.lower()
    return bool(_HEADER.fullmatch(name)) and lower not in _RESERVED and lower not in {
        'proxy-connection', 'keep-alive', 'te', 'trailer', 'upgrade', 'expect',
        'forwarded', 'via', 'range', 'origin', 'referer', 'cache-control', 'pragma',
    } and not lower.startswith(('proxy-', 'sec-', 'x-forwarded-', 'x-real-ip'))

def utcnow() -> datetime:
    return datetime.now(timezone.utc)

def _time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError('invalid time')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('timezone required')
    return parsed.astimezone(timezone.utc)

@dataclass(frozen=True)
class CampaignSettings:
    enabled: bool
    header_configured: bool
    in_period: bool
    reason: str
    start: datetime | None
    end: datetime | None
    key: Any
    header_name: Any
    header_value: Any
    daily_limit: Any
    total_limit: Any
    rpm: Any
    concurrency: Any
    marker: Any


def _settings(config: Any, now: datetime | None = None) -> CampaignSettings:
    enabled = config_get(config, 'hiapi.campaign.enabled', False) is True
    name = config_get(config, 'hiapi.campaign.header_name', '')
    value = config_get(config, 'hiapi.campaign.header_value', '')
    header_ok = (isinstance(name, str) and valid_header_name(name)
                 and isinstance(value, str) and bool(value.strip()) and value == value.strip()
                 and all(32 <= ord(c) <= 126 for c in value))
    try:
        start = _time(config_get(config, 'hiapi.campaign.starts_at'))
        end = _time(config_get(config, 'hiapi.campaign.ends_at'))
        current = now or utcnow()
        if current.tzinfo is None:
            raise ValueError('timezone required')
        in_period = _START <= start < end <= _END and start <= current < end
    except (ValueError, TypeError, OverflowError):
        start = end = None
        in_period = False
    limits_ok = all(type(v := config_get(config, f'hiapi.campaign.{key}')) is int and 0 < v <= ceiling for key, ceiling in [('daily_limit', 10000000), ('total_limit', 70000000), ('rpm', 10), ('concurrency', 2)])
    key = config_get(config, 'hiapi_api_key', '')
    key_ok = isinstance(key, str) and bool(key.strip())
    reason = ('header_unconfigured' if not header_ok else 'disabled' if not enabled else 'outside_period' if not in_period else 'invalid_limits' if not limits_ok else 'key_unconfigured' if not key_ok else '')
    limits = [config_get(config, 'hiapi.campaign.' + k) for k in ('daily_limit', 'total_limit', 'rpm', 'concurrency')]
    return CampaignSettings(enabled, bool(header_ok), in_period, reason, start, end, key, name, value, *limits, config_get(config, 'route_billing.hiapi_campaign'))

def campaign_available(config: Any, now: datetime | None = None) -> bool:
    return not _settings(config, now).reason

async def campaign_status(config: Any) -> dict[str, Any]:
    now = utcnow()
    settings = _settings(config, now)
    enabled, header, period, reason, start, end = (settings.enabled, settings.header_configured, settings.in_period, settings.reason, settings.start, settings.end)
    try:
        daily, total = await ledger.campaign_usage(now)
    except Exception:
        daily = total = None
        reason = reason or 'accounting_unavailable'
    if not reason and (daily >= config_get(config, 'hiapi.campaign.daily_limit') or total >= config_get(config, 'hiapi.campaign.total_limit')):
        reason = 'quota_exhausted'
    return {'enabled': enabled, 'in_period': period, 'header_configured': header,
            'active': not reason, 'reason': reason,
            'daily_used': daily, 'daily_limit': config_get(config, 'hiapi.campaign.daily_limit'),
            'total_used': total, 'total_limit': config_get(config, 'hiapi.campaign.total_limit'),
            'starts_at': start.isoformat() if start else None, 'ends_at': end.isoformat() if end else None}

def _endpoint(request):
    u = urlsplit(str(request.url))
    try:
        official = u.scheme == 'https' and u.hostname == 'api.hiapi.ai' and (u.port or 443) == 443
        loopback = False if official else ipaddress.ip_address(u.hostname or '').is_loopback
        return (official or (loopback and u.scheme in ('http', 'https'))) and not u.username and not u.password and not u.query and not u.fragment and u.path == '/v1/chat/completions'
    except ValueError:
        return False

def _estimate(request):
    try:
        if request.method != 'POST' or not _endpoint(request):
            raise ValueError()
        raw = request.content
        body = json.loads(raw)
        allowed = {'model', 'messages', 'max_tokens', 'temperature', 'top_p', 'frequency_penalty', 'presence_penalty', 'stop', 'seed', 'n', 'stream', 'tools', 'tool_choice', 'parallel_tool_calls', 'response_format', 'user', 'logit_bias', 'reasoning_effort', 'thinking'}
        if not isinstance(body, dict) or set(body) - allowed or body.get('model') != 'deepseek-v4.1-flash' or body.get('stream', False) is not False or body.get('n', 1) != 1 or type(body.get('n', 1)) is not int:
            raise ValueError()
        if 'thinking' in body:
            thinking = body['thinking']
            if not isinstance(thinking, dict) or set(thinking) != {'type'} or thinking.get('type') not in {'enabled', 'disabled'}:
                raise ValueError()
        if 'reasoning_effort' in body and body['reasoning_effort'] not in {'high', 'max'}:
            raise ValueError()
        maximum = body.get('max_tokens')
        if type(maximum) is not int or not 0 < maximum <= 10000000:
            raise ValueError()
        messages = body.get('messages')
        if not isinstance(messages, list) or not messages:
            raise ValueError()
        # Content parts can contain images/audio and are deliberately unsupported.
        for message in messages:
            # Tool rounds must echo assistant reasoning_content. Any other extra key stays rejected.
            if not isinstance(message, dict) or not isinstance(message.get('role'), str) or not isinstance(message.get('content'), (str, type(None))):
                raise ValueError()
            extra = set(message) - {'role', 'content', 'name', 'tool_calls', 'tool_call_id', 'refusal'}
            reasoning = message.get('reasoning_content')
            if extra - {'reasoning_content'} or ('reasoning_content' in message and (message.get('role') != 'assistant' or not isinstance(reasoning, (str, type(None))))):
                raise ValueError()
        def nodes(value):
            if isinstance(value, dict): return 1 + sum(nodes(k) + nodes(v) for k, v in value.items())
            if isinstance(value, list): return 1 + sum(nodes(v) for v in value)
            if value is None or type(value) in (str, bool, int): return 1
            if type(value) is float and math.isfinite(value): return 1
            raise ValueError()
        # UTF-8 bytes dominate text tokens; structural overhead covers framing.
        return len(raw) * 4 + nodes(body) * 32 + maximum
    except (ValueError, TypeError, UnicodeError, httpx.RequestNotRead):
        raise FreeTeamUnavailableError('hiapi_invalid_request') from None

def _with_output_limit(request, body, maximum):
    headers = httpx.Headers(request.headers)
    headers.pop('content-length', None)
    headers.pop('transfer-encoding', None)
    return httpx.Request(request.method, request.url, headers=headers,
                         json={**body, 'max_tokens': maximum}, extensions=dict(request.extensions))


def _fit_to_remaining_quota(request, available):
    """Insert only the finite bound needed to guarantee campaign admission."""
    try:
        body = json.loads(request.content)
        if not isinstance(body, dict) or 'max_tokens' in body:
            raise ValueError()
    except (ValueError, TypeError, UnicodeError, httpx.RequestNotRead):
        raise FreeTeamUnavailableError('hiapi_invalid_request') from None
    overhead = _estimate(_with_output_limit(request, body, 1)) - 1
    maximum = min(_FLASH_MAX_OUTPUT_TOKENS, available - overhead)
    while maximum > 0:
        outgoing = _with_output_limit(request, body, maximum)
        estimate = _estimate(outgoing)
        if estimate <= available:
            return outgoing, estimate
        maximum -= estimate - available
    raise FreeTeamUnavailableError('hiapi_campaign_quota_exhausted')


def _usage(response, estimate):
    try:
        if response.is_error:
            return estimate
        usage = response.json()['usage']
        if not isinstance(usage, dict):
            return estimate
        p, c, total = (usage.get(k) for k in ('prompt_tokens', 'completion_tokens', 'total_tokens'))
        values = [x for x in (p, c, total) if type(x) is int and x >= 0]
        if len(values) != 3 or p + c != total:
            return max([estimate, *values])
        return total
    except (ValueError, KeyError, TypeError):
        return estimate

def _safe_time(now, end):
    # Do not start a request near a reset or the end of the campaign.
    day_end = (now - timedelta(hours=8)).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1, hours=8)
    return min(day_end, end) - now > timedelta(seconds=60)

async def guarded_request(config: Any, request: httpx.Request,
                          send: Callable[[httpx.Request], Awaitable[httpx.Response]], *,
                          before_send: Callable[[httpx.Request], Awaitable[None]] | None = None) -> httpx.Response:
    marker = config_get(config, 'route_billing.hiapi_campaign')
    free = marker == 'hiapi-bf2026'
    if marker is not None and not free:
        raise FreeTeamUnavailableError('hiapi_invalid_campaign_marker')
    if not free and config_get(config, 'agent_jobs.provider_billing.hiapi') != 'paid':
        raise FreeTeamUnavailableError('hiapi_paid_not_authorized')
    now = utcnow()
    settings = _settings(config, now)
    name = settings.header_name
    if isinstance(name, str) and name and name in request.headers:
        raise FreeTeamUnavailableError('hiapi_header_collision')
    fit_estimate = None
    if free:
        if settings.reason or not _safe_time(now, settings.end):
            raise FreeTeamUnavailableError('hiapi_campaign_unavailable')
        # Check the credential at the last boundary as well as at transport entry.
        if request.headers.get('authorization') is not None and request.headers['authorization'] != f'Bearer {settings.key}':
            raise FreeTeamUnavailableError('hiapi_credential_changed')
        try:
            body = json.loads(request.content)
        except (ValueError, TypeError, UnicodeError, httpx.RequestNotRead):
            raise FreeTeamUnavailableError('hiapi_invalid_request') from None
        if isinstance(body, dict) and 'max_tokens' not in body:
            estimate = 0
            def fit_estimate(available):
                nonlocal request, estimate
                request, estimate = _fit_to_remaining_quota(request, available)
                request.headers[name] = settings.header_value
                return estimate
        else:
            if (isinstance(body, dict) and type(body.get('max_tokens')) is int
                    and body['max_tokens'] > _FLASH_MAX_OUTPUT_TOKENS):
                request = _with_output_limit(request, body, _FLASH_MAX_OUTPUT_TOKENS)
            estimate = _estimate(request)
            request.headers[name] = settings.header_value
    else:
        estimate = 0
    limits = (settings.daily_limit, settings.total_limit, settings.rpm, settings.concurrency) if free else (0, 0, 0, 0)
    try:
        ident = await ledger.reserve_request(now=now, estimate=estimate, daily_limit=limits[0], total_limit=limits[1], rpm=limits[2], concurrency=limits[3], header_attached=free, fit_estimate=fit_estimate)
    except FreeTeamUnavailableError:
        raise
    except Exception:
        raise FreeTeamUnavailableError('hiapi_accounting_unavailable') from None
    after = utcnow()
    def stale(current):
        current_settings = _settings(config, current)
        return (current < now or current - now >= timedelta(seconds=1)
                or current_settings != settings or bool(current_settings.reason)
                or not _safe_time(current, current_settings.end)
                or (request.headers.get('authorization') is not None
                    and request.headers['authorization'] != f'Bearer {current_settings.key}'))

    if free and stale(after):
        await ledger.settle_request(ident, usage=0)
        raise FreeTeamUnavailableError('hiapi_reservation_expired')
    send_started = False
    try:
        await ledger.mark_dispatched(ident, now=after)
        if before_send is not None:
            await before_send(request)
        final = utcnow()
        if free and stale(final):
            raise FreeTeamUnavailableError('hiapi_reservation_expired')
        send_started = True
        response = await send(request)
        if not free:
            await ledger.settle_request(ident, usage=0, now=utcnow(), dispatched=True)
            return response
        content = await response.aread()
        headers = httpx.Headers(response.headers)
        # A caller may enable httpx redirects; never forward campaign credentials.
        if response.is_redirect:
            headers.pop('location', None)
        headers.pop('content-encoding', None)
        headers.pop('content-length', None)
        result = httpx.Response(response.status_code, headers=headers, content=content, request=request, extensions=response.extensions)
        await response.aclose()
        amount = _usage(result, estimate) if free else 0
        await ledger.settle_request(ident, usage=amount, now=utcnow(), dispatched=True)
        return result
    except BaseException:
        try:
            await asyncio.shield(ledger.settle_request(
                ident, usage=None if send_started else 0, uncertain=send_started,
                not_dispatched=not send_started, now=utcnow()))
        except BaseException:
            pass
        raise
