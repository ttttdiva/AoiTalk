"""Persistent, fail-closed reservation ledger for the HiAPI campaign."""
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import func, select, text

from ..memory.database import get_db_session
from ..memory.models.free_team import FreeTeamCandidateModel, FreeTeamCredentialProfile, FreeTeamReservation
from .free_team_service import FreeTeamUnavailableError

_CREDENTIAL = 'hiapi-campaign-ledger'
_CANDIDATE = 'hiapi-campaign-ledger'
_FREE = 'hiapi-bf2026'
_PAID = 'hiapi-paid'
_INFLIGHT = 'hiapi_inflight'
_UNCERTAIN = 'hiapi_uncertain'
_SETTLED = 'hiapi_settled'


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise FreeTeamUnavailableError('hiapi_invalid_time')
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _number(value):
    if type(value) is not int or value < 0:
        raise FreeTeamUnavailableError('hiapi_invalid_usage')
    return value


def _day(now):
    start = (now - timedelta(hours=8)).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(hours=8)
    return start, start + timedelta(days=1)


async def _lock(session):
    dialect = session.get_bind().dialect.name
    if dialect == 'sqlite':
        # A file-backed SQLite database serializes writers before any reads.
        if session.get_bind().url.database in (None, '', ':memory:'):
            raise FreeTeamUnavailableError('hiapi_database_unsupported')
        await session.execute(text('BEGIN IMMEDIATE'))
    elif dialect == 'postgresql':
        await session.execute(text('SELECT pg_advisory_xact_lock( :key )'), {'key': 0x4849415049323032})
    else:
        raise FreeTeamUnavailableError('hiapi_database_unsupported')


async def _identity(session):
    credential = await session.get(FreeTeamCredentialProfile, _CREDENTIAL)
    if credential is None:
        credential = FreeTeamCredentialProfile(id=_CREDENTIAL, display_name='HiAPI campaign ledger', provider='hiapi-ledger', enabled=False, billing_mode='free', allow_paid_overage=False)
        session.add(credential)
        await session.flush()
    elif (credential.provider != 'hiapi-ledger' or credential.enabled or credential._api_key or credential.environment_variable or credential.cli_auth_reference or credential.base_url or credential.allow_paid_overage):
        raise FreeTeamUnavailableError('hiapi_ledger_identity_conflict')
    candidate = await session.get(FreeTeamCandidateModel, _CANDIDATE)
    if candidate is None:
        session.add(FreeTeamCandidateModel(id=_CANDIDATE, credential_profile_id=_CREDENTIAL, provider='hiapi-ledger', model='deepseek-v4.1-flash', enabled=False))
        await session.flush()
    elif candidate.credential_profile_id != _CREDENTIAL or candidate.provider != 'hiapi-ledger' or candidate.enabled or candidate.model != 'deepseek-v4.1-flash':
        raise FreeTeamUnavailableError('hiapi_ledger_identity_conflict')


def _row_usage(row):
    if row.status not in (_INFLIGHT, _UNCERTAIN, _SETTLED):
        raise FreeTeamUnavailableError('hiapi_ledger_corrupt')
    expected = row.pool_id == _FREE
    for data in (row.estimated_usage, row.actual_usage):
        if not isinstance(data, dict) or not {'total_tokens', 'header_attached'} <= set(data) or not set(data) <= {'total_tokens', 'header_attached', 'request_dispatched', 'dispatched_at', 'header_prepared'} or type(data['header_attached']) is not bool:
            raise FreeTeamUnavailableError('hiapi_ledger_corrupt')
        dispatched = data.get('request_dispatched', 'legacy')
        if dispatched not in (True, False, None, 'legacy') or (dispatched == 'legacy' and data['header_attached'] is not expected) or (dispatched is True and data['header_attached'] is not expected) or (dispatched is not True and dispatched != 'legacy' and data['header_attached']):
            raise FreeTeamUnavailableError('hiapi_ledger_corrupt')
        _number(data['total_tokens'])
    amount = row.actual_usage['total_tokens']
    if row.status != _SETTLED or 'request_dispatched' not in row.actual_usage:
        amount = max(amount, row.estimated_usage['total_tokens'])
    return amount


async def _usage(session, now):
    start, end = _day(now)
    rows = (await session.scalars(select(FreeTeamReservation).where(FreeTeamReservation.candidate_id == _CANDIDATE, FreeTeamReservation.pool_id == _FREE))).all()
    daily = total = 0
    for row in rows:
        amount = _row_usage(row)
        total += amount
        if (start <= row.created_at < end or
            (row.created_at < start and (row.status in (_INFLIGHT, _UNCERTAIN) or
             (row.finalized_at is not None and row.finalized_at >= start)))):
            daily += amount
    return daily, total


async def reserve_request(*, now: datetime, estimate: int, daily_limit: int, total_limit: int, rpm: int, concurrency: int, header_attached: bool, fit_estimate=None) -> UUID:
    now = _utc(now)
    for value in (estimate, daily_limit, total_limit, rpm, concurrency):
        _number(value)
    if type(header_attached) is not bool:
        raise FreeTeamUnavailableError('hiapi_invalid_header')
    async with await get_db_session() as session:
        async with session.begin():
            await _lock(session)
            await _identity(session)
            if header_attached:
                active = await session.scalar(select(func.count()).select_from(FreeTeamReservation).where(FreeTeamReservation.candidate_id == _CANDIDATE, FreeTeamReservation.pool_id == _FREE, FreeTeamReservation.status.in_((_INFLIGHT, _UNCERTAIN))))
                recent = await session.scalar(select(func.count()).select_from(FreeTeamReservation).where(FreeTeamReservation.candidate_id == _CANDIDATE, FreeTeamReservation.pool_id == _FREE, FreeTeamReservation.created_at > now - timedelta(seconds=61)))
                if active >= concurrency or recent >= rpm:
                    raise FreeTeamUnavailableError('hiapi_rate_or_concurrency_limit')
                daily, total = await _usage(session, now)
                if fit_estimate is not None:
                    # Fit an unspecified output budget under the same lock that
                    # accounts for other in-flight requests.
                    estimate = _number(fit_estimate(min(daily_limit - daily, total_limit - total)))
                if daily + estimate > daily_limit or total + estimate > total_limit:
                    raise FreeTeamUnavailableError('hiapi_campaign_quota_exhausted')
            reservation_id = uuid4()
            usage = {'total_tokens': estimate, 'header_attached': False, 'request_dispatched': False}
            session.add(FreeTeamReservation(id=reservation_id, candidate_id=_CANDIDATE, routing_profile_id=_CREDENTIAL, pool_id=_FREE if header_attached else _PAID, status=_INFLIGHT, estimated_usage=usage, actual_usage=dict(usage), created_at=now, expires_at=now + timedelta(days=1)))
        return reservation_id


async def mark_dispatched(reservation_id, *, now: datetime) -> None:
    now = _utc(now)
    async with await get_db_session() as session:
        async with session.begin():
            await _lock(session)
            row = await session.get(FreeTeamReservation, reservation_id)
            if row is None or row.candidate_id != _CANDIDATE or row.status != _INFLIGHT:
                raise FreeTeamUnavailableError('hiapi_reservation_missing')
            _row_usage(row)
            row.actual_usage = {**row.actual_usage, 'request_dispatched': None,
                                'header_attached': False, 'header_prepared': row.pool_id == _FREE,
                                'dispatched_at': now.isoformat()}


async def settle_request(reservation_id, *, usage: int | None, uncertain: bool = False, now: datetime | None = None, not_dispatched: bool = False, dispatched: bool = False) -> None:
    if usage is not None:
        _number(usage)
    if type(uncertain) is not bool:
        raise FreeTeamUnavailableError('hiapi_invalid_settlement')
    async with await get_db_session() as session:
        async with session.begin():
            await _lock(session)
            row = await session.get(FreeTeamReservation, reservation_id)
            if row is None or row.candidate_id != _CANDIDATE or row.pool_id not in (_FREE, _PAID):
                raise FreeTeamUnavailableError('hiapi_reservation_missing')
            _row_usage(row)
            if row.status == _SETTLED:
                return
            # Uncertainty must never reduce the conservative estimate.
            amount = row.estimated_usage['total_tokens'] if usage is None else usage
            if uncertain:
                amount = max(amount, row.actual_usage['total_tokens'], row.estimated_usage['total_tokens'])
            if row.status == _UNCERTAIN and uncertain and row.actual_usage['total_tokens'] == amount:
                return
            row.actual_usage = {**row.actual_usage, 'total_tokens': amount}
            if dispatched:
                row.actual_usage = {**row.actual_usage, 'request_dispatched': True, 'header_attached': row.pool_id == _FREE}
            if not_dispatched:
                row.actual_usage = {'total_tokens': amount, 'header_attached': False, 'request_dispatched': False}
            row.status = _UNCERTAIN if uncertain else _SETTLED
            row.finalized_at = None if uncertain else _utc(now or datetime.now(timezone.utc))
            row.settlement_version += 1


async def campaign_usage(now: datetime) -> tuple[int, int]:
    now = _utc(now)
    async with await get_db_session() as session:
        async with session.begin():
            await _lock(session)
            return await _usage(session, now)
