"""Single-use handoff transactions using the deployed PostgreSQL schema.

Authorization and consumption lock the transaction before the subject. No
external call is made while either lock is held. A failed check rolls back;
the fixed-window counter is committed in a separate transaction.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
import hmac
from math import ceil

from sqlalchemy import case, delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ...memory.models import (
    AuthHandoffClientTransaction as External,
    AuthHandoffRateLimit as Counter,
    AuthHandoffTransaction as Browser,
    User,
)
from .protocol import (
    ATLAS,
    ATLAS_CALLBACK,
    CALLBACK,
    DESTINATION,
    DIRECT,
    direct_token,
    LIFETIME,
    MAX_SESSION,
    SOURCE,
    Client,
    Rejected,
    Source,
    challenge,
    digest,
    issuer,
    opaque,
    registrations,
    renewal_source,
    web_token,
    ticket,
)

SessionFactory = Callable[[], Awaitable[AsyncSession]]


def _utc() -> datetime:
    return datetime.now(UTC)


def _timestamp(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def _browser_bound(row: Browser, destination: str = DESTINATION) -> bool:
    return (
        row.source_origin == SOURCE
        and destination in (DESTINATION, DIRECT, ATLAS)
        and row.destination_origin == destination
        and row.callback_path == (ATLAS_CALLBACK if destination == ATLAS else CALLBACK)
    )


def _registered(row: External, authenticated: Client | None = None) -> Client:
    current = registrations().get(row.client_id)
    if (
        not current
        or row.source_origin != issuer()
        or row.destination_origin != current.origin
        or row.callback_path != current.callback
        or row.audience != current.audience
        or not hmac.compare_digest(current.binding, row.registration_hash)
        or (
            authenticated is not None
            and not hmac.compare_digest(current.binding, authenticated.binding)
        )
    ):
        raise Rejected()
    return current


async def _cleanup(
    db: AsyncSession, table: type[External] | type[Browser], now: datetime
) -> None:
    # Do not wait behind a live authorization or exchange, nor delete its active row.
    expired = (
        select(table.id)
        .where(or_(table.expires_at < now, table.consumed_at < now))
        .limit(100)
        .with_for_update(skip_locked=True)
    )
    await db.execute(
        delete(table)
        .where(table.id.in_(expired))
        .execution_options(synchronize_session=False)
    )


async def _subject(db: AsyncSession, source: Source) -> None:
    user = (
        await db.execute(
            select(
                User.session_version, User.is_active, User.is_password_reset_required
            )
            .where(User.id == source.user_id)
            .with_for_update()
        )
    ).one_or_none()
    if (
        user is None
        or user.is_active is not True
        or user.is_password_reset_required is not False
        or source.version < 1
        or user.session_version != source.version
    ):
        raise Rejected()


async def _lock(db: AsyncSession, table: type[External] | type[Browser], condition):
    row = (
        await db.execute(select(table).where(condition).with_for_update())
    ).scalar_one_or_none()
    if row is None or row.consumed_at is not None:
        raise Rejected()
    return row


def _source(row: Browser | External) -> Source:
    if (
        row.authorized_at is None
        or not row.source_user_id
        or not row.source_session_version
        or not row.source_expires_at
        or not row.code_hash
    ):
        raise Rejected()
    return Source(
        row.source_user_id,
        row.source_session_version,
        int(row.source_expires_at.timestamp()),
    )


def _open(row: Browser | External, source: Source, now: datetime) -> int:
    # Read the wall clock *after* both locks. PostgreSQL current_timestamp
    # would still be the transaction start, even after a long lock wait.
    seconds = int(now.timestamp())
    if row.expires_at <= now or source.expires <= seconds:
        raise Rejected()
    return seconds


def _authorize(row: Browser | External, source: Source, now: datetime) -> str:
    seconds = _open(row, source, now)
    if (
        row.authorized_at is not None
        or row.code_hash is not None
        or row.source_user_id is not None
        or row.source_session_version is not None
        or row.source_expires_at is not None
    ):
        raise Rejected()
    code = opaque()
    row.authorized_at = now
    row.source_user_id = source.user_id
    row.source_session_version = source.version
    row.source_expires_at = _timestamp(min(seconds + MAX_SESSION, source.expires))
    row.code_hash = digest(code)
    return code


class HandoffStore:
    def __init__(
        self, session: SessionFactory, *, clock: Callable[[], datetime] = _utc
    ):
        self.session = session
        self.clock = clock

    async def retry_after(self, kind: str, principal: Client | Source | None) -> int:
        """Return zero when admitted. One shared anonymous bucket per operation."""
        if kind not in ("requests", "exchange", "authorize"):
            raise ValueError("unknown handoff quota")
        if principal is None:
            subject, limit = "anonymous", 20
        elif kind == "authorize" and isinstance(principal, Source):
            subject, limit = f"source:{principal.user_id}", 60
        elif kind != "authorize" and isinstance(principal, Client):
            subject, limit = (
                f"client:{principal.client_id}",
                30 if kind == "requests" else 60,
            )
        else:
            raise ValueError("mismatched quota identity")
        bucket = f"auth-handoff:{kind}:{subject}"
        now = self.clock().timestamp()
        window = _timestamp(int(now) // 60 * 60)
        newer = Counter.window_started_at >= window
        statement = (
            insert(Counter)
            .values(bucket=bucket, window_started_at=window, attempts=1)
            .on_conflict_do_update(
                index_elements=[Counter.bucket],
                set_={
                    "window_started_at": case(
                        (newer, Counter.window_started_at), else_=window
                    ),
                    "attempts": case((newer, Counter.attempts + 1), else_=1),
                },
            )
            .returning(Counter.window_started_at, Counter.attempts)
        )
        async with await self.session() as db, db.begin():
            stamp, attempts = (await db.execute(statement)).one()
            return (
                0
                if 0 < attempts <= limit
                else max(1, ceil(stamp.timestamp() + 60 - now))
            )

    async def start(self, return_path: str) -> tuple[str, str]:
        state, binding, verifier = opaque(), opaque(), opaque()
        async with await self.session() as db, db.begin():
            await _cleanup(db, Browser, self.clock())
            now = self.clock()
            db.add(
                Browser(
                    state_hash=digest(state),
                    binding_hash=digest(binding),
                    pkce_challenge=challenge(verifier),
                    pkce_verifier=verifier,
                    source_origin=SOURCE,
                    destination_origin=DESTINATION,
                    callback_path=CALLBACK,
                    return_path=return_path,
                    created_at=now,
                    expires_at=_timestamp(int(now.timestamp()) + LIFETIME),
                )
            )
        return state, binding

    async def launch(self, source: Source, return_path: str, *, destination: str = DIRECT) -> str:
        """A grant is never looked up as a state, even before redemption."""
        if destination not in (DIRECT, ATLAS):
            raise Rejected()
        grant = opaque()
        async with await self.session() as db, db.begin():
            await _cleanup(db, Browser, self.clock())
            await _subject(db, source)
            now = self.clock()
            if source.expires <= int(now.timestamp()):
                raise Rejected()
            db.add(
                Browser(
                    state_hash=digest("launch:" + grant),
                    binding_hash=digest(opaque()),
                    pkce_challenge=opaque(),
                    pkce_verifier=opaque(),
                    source_origin=SOURCE,
                    destination_origin=destination,
                    callback_path=ATLAS_CALLBACK if destination == ATLAS else CALLBACK,
                    source_user_id=source.user_id,
                    source_session_version=source.version,
                    source_expires_at=_timestamp(source.expires),
                    return_path=return_path,
                    created_at=now,
                    expires_at=_timestamp(int(now.timestamp()) + LIFETIME),
                )
            )
        return grant

    async def start_direct(self, grant: str, *, destination: str = DIRECT) -> tuple[str, str]:
        state, binding, verifier = opaque(), opaque(), opaque()
        async with await self.session() as db, db.begin():
            row = await _lock(db, Browser, Browser.state_hash == digest("launch:" + grant))
            if (
                destination not in (DIRECT, ATLAS)
                or not _browser_bound(row, destination)
                or row.authorized_at
                or row.code_hash
            ):
                raise Rejected()
            source = Source(
                row.source_user_id, row.source_session_version, int(row.source_expires_at.timestamp())
            )
            await _subject(db, source)
            seconds = _open(row, source, self.clock())
            # Rotate the lookup key under the row lock. Concurrent redemption
            # must no longer match the grant after this transaction commits.
            row.state_hash = digest(state)
            row.binding_hash = digest(binding)
            row.pkce_challenge = challenge(verifier)
            row.pkce_verifier = verifier
            row.expires_at = _timestamp(seconds + LIFETIME)
        return state, binding

    async def authorize_browser(self, state: str, source: Source) -> tuple[str, str]:
        async with await self.session() as db, db.begin():
            row = await _lock(db, Browser, Browser.state_hash == digest(state))
            if not _browser_bound(row, row.destination_origin):
                raise Rejected()
            await _subject(db, source)
            if row.destination_origin in (DIRECT, ATLAS):
                if row.source_user_id != source.user_id or row.source_session_version != source.version:
                    raise Rejected()
                source = Source(
                    source.user_id, source.version, min(source.expires, int(row.source_expires_at.timestamp()))
                )
                row.source_user_id = row.source_session_version = row.source_expires_at = None
            return row.destination_origin, _authorize(row, source, self.clock())

    async def callback(
        self,
        state: str,
        binding: str,
        code: str,
        existing: Source | None,
        destination: str = DESTINATION,
    ) -> tuple[str, str, int]:
        async with await self.session() as db, db.begin():
            row = await _lock(db, Browser, Browser.state_hash == digest(state))
            source = _source(row)
            if (
                not _browser_bound(row, destination)
                or not hmac.compare_digest(row.binding_hash, digest(binding))
                or not hmac.compare_digest(row.code_hash, digest(code))
                or not hmac.compare_digest(
                    row.pkce_challenge, challenge(row.pkce_verifier)
                )
                or existing is not None
                and (
                    existing.user_id != source.user_id
                    or existing.version != source.version
                )
            ):
                raise Rejected()
            await _subject(db, source)
            now = self.clock()
            seconds = _open(row, source, now)
            if existing and existing.expires <= seconds:
                raise Rejected()
            expires = min(source.expires, seconds + MAX_SESSION)
            # Keep the signed deadline. A new timed cookie with the full
            # configured lifetime could outlive the original session.
            token = (
                direct_token(source, seconds, audience=destination)
                if destination in (DIRECT, ATLAS)
                else web_token(source, seconds, password_reset_required=False)
            )
            row.consumed_at = now
            return row.return_path, token, expires

    async def create(self, client: Client, body: dict[str, str]) -> tuple[str, str]:
        client.check(body, "requests")
        handle = opaque()
        async with await self.session() as db, db.begin():
            await _cleanup(db, External, self.clock())
            if registrations().get(client.client_id) != client:
                raise Rejected()
            origin = issuer()
            now = self.clock()
            db.add(
                External(
                    request_hash=digest(handle),
                    recipient_state_hash=digest(body["state"]),
                    client_id=client.client_id,
                    registration_hash=client.binding,
                    source_origin=origin,
                    destination_origin=client.origin,
                    callback_path=client.callback,
                    audience=client.audience,
                    pkce_challenge=body["code_challenge"],
                    created_at=now,
                    expires_at=_timestamp(int(now.timestamp()) + LIFETIME),
                )
            )
        return origin, handle

    async def authorize_client(
        self, handle: str, state: str, source: Source
    ) -> tuple[str, str]:
        async with await self.session() as db, db.begin():
            row = await _lock(db, External, External.request_hash == digest(handle))
            if not hmac.compare_digest(row.recipient_state_hash, digest(state)):
                raise Rejected()
            await _subject(db, source)
            client = _registered(row)
            return client.redirect, _authorize(row, source, self.clock())

    async def exchange(
        self, client: Client, body: dict[str, str], *, consumer: bool = False
    ) -> dict:
        client.check(body, "consumer-exchange" if consumer else "exchange")
        async with await self.session() as db, db.begin():
            row = await _lock(db, External, External.code_hash == digest(body["code"]))
            source = _source(row)
            if not hmac.compare_digest(
                row.recipient_state_hash, digest(body["state"])
            ) or not hmac.compare_digest(
                row.pkce_challenge, challenge(body["code_verifier"])
            ):
                raise Rejected()
            await _subject(db, source)
            _registered(row, client)
            now = self.clock()
            seconds = _open(row, source, now)
            expires = min(source.expires, seconds + LIFETIME)
            identity = {
                "iss": row.source_origin,
                "sub": str(source.user_id),
                "aud": client.audience,
                "iat": seconds,
                "exp": expires,
            }
            if consumer:
                result = {
                    "ticket": ticket(client, source, seconds),
                    "expires_at": expires,
                    "renewal_proof": ticket(client, source, seconds, renewal=True),
                    "source_expires_at": source.expires,
                    "identity": identity,
                }
            else:
                result = identity
            row.consumed_at = now
            return result

    async def renew(self, client: Client, body: dict[str, str]) -> dict:
        client.check(body, "consumer-renew")
        source = renewal_source(client, body["renewal_proof"])
        async with await self.session() as db, db.begin():
            await _subject(db, source)
            if registrations().get(client.client_id) != client:
                raise Rejected()
            seconds = int(self.clock().timestamp())
            return {
                "ticket": ticket(client, source, seconds),
                "expires_at": min(source.expires, seconds + LIFETIME),
            }
