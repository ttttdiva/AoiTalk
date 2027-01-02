"""Opaque credentials, registered recipients and purpose-separated tickets.

An external client is selected by a verified credential, never Host or an
unverified caller identifier. A credential digest is bound to every phase.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import os
import re
import secrets
from uuid import UUID, uuid4

import jwt

from ...services.remote_consumer_auth import (
    ACCESS_PURPOSE as CONSUMER,
    RENEWAL_PURPOSE as RENEWAL,
    DDNS_CALLBACK as CALLBACK,
    DDNS_ORIGIN as DESTINATION,
    DEFAULT_ISSUER as SOURCE,
    DIRECT_ORIGIN as DIRECT,
    canonical_https,
    consumer_signing_key,
    registered_clients,
    registration_hash,
    unique_mapping,
)

ATLAS = "https://atlas.direct.gateway.invalid"
# edition:personal begin personal
ATLAS = "https://atlas.direct.nk-h01.f5.si"
# edition:personal end personal
ATLAS_CALLBACK = "/atlas/callback"
HANDOFF = "/at/api/auth/handoff"
OPAQUE = re.compile(r"[a-zA-Z0-9_-]{43}")
PKCE = re.compile(r"[a-zA-Z0-9._~-]{43,128}")
TOKEN = re.compile(r"[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+")
LIFETIME = 60
MAX_SESSION = 7 * 24 * 60 * 60
CLIENTS_ENV = "AOITALK_AUTH_HANDOFF_CLIENTS"


class Rejected(Exception):
    """Deny an operation without returning its inputs or internal state."""


class Unavailable(Exception):
    """The signing or persistence boundary is not currently available."""


def opaque() -> str:
    return secrets.token_urlsafe(32)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def challenge(verifier: str) -> str:
    return (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )


def json_data(data: bytes) -> dict[str, str]:
    """The wire format contains only strings. Reject duplicate names before validation."""
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique_mapping)
    except (ValueError, RecursionError) as exc:
        raise Rejected() from exc
    if not isinstance(obj, dict) or not all(isinstance(v, str) for v in obj.values()):
        raise Rejected()
    return obj


def issuer() -> str:
    configured = os.getenv("AOITALK_AUTH_HANDOFF_ISSUER", "")
    if not configured.strip():
        return SOURCE
    if not canonical_https(configured, origin=True):
        raise Unavailable()
    return configured


@dataclass(frozen=True)
class Client:
    client_id: str
    origin: str
    callback: str
    audience: str
    secret_hash: str = field(repr=False)
    consumer: str | None = None

    @property
    def redirect(self) -> str:
        return self.origin + self.callback

    @property
    def binding(self) -> str:
        return registration_hash(
            self.client_id,
            self.origin,
            self.callback,
            self.audience,
            self.secret_hash,
            self.consumer,
        )

    def check(self, body: dict[str, str], endpoint: str) -> None:
        if endpoint == "consumer-renew":
            proof = body.get("renewal_proof", "")
            if (
                body.keys() != {"consumer_app", "renewal_proof"}
                or len(proof) > 4096
                or not TOKEN.fullmatch(proof)
            ):
                raise Rejected()
        else:
            fields = {"redirect_uri", "state", "audience"}
            if (
                body.get("redirect_uri") != self.redirect
                or body.get("audience") != self.audience
                or not OPAQUE.fullmatch(body.get("state", ""))
            ):
                raise Rejected()
            if endpoint == "requests":
                fields.update({"code_challenge", "code_challenge_method"})
                if body.get("code_challenge_method") != "S256" or not OPAQUE.fullmatch(
                    body.get("code_challenge", "")
                ):
                    raise Rejected()
            elif endpoint in ("exchange", "consumer-exchange"):
                fields.update({"code", "code_verifier"})
                if endpoint == "consumer-exchange":
                    fields.add("consumer_app")
                if not OPAQUE.fullmatch(body.get("code", "")) or not PKCE.fullmatch(
                    body.get("code_verifier", "")
                ):
                    raise Rejected()
            else:
                raise Rejected()
            if body.keys() != fields:
                raise Rejected()
        if endpoint.startswith("consumer-") and (
            self.consumer is None or body["consumer_app"] != self.consumer
        ):
            raise Rejected()


def registrations() -> dict[str, Client]:
    # Reuse the verifier's canonical HTTPS/URN and uniqueness checks on every phase.
    # A removed or rotated registration invalidates outstanding codes and renewals.
    rows = registered_clients(os.getenv(CLIENTS_ENV, ""))
    return {
        row["clientId"]: Client(
            row["clientId"],
            row["origin"],
            row["callbackPath"],
            row["audience"],
            row["secretSha256"],
            row.get("consumerApp"),
        )
        for row in rows
    }


def authenticate(header: str | None) -> Client | None:
    if not header or not header.startswith("Basic ") or len(header) > 4096:
        return None
    encoded = header[6:]
    try:
        raw = base64.b64decode(encoded, validate=True)
        if base64.b64encode(raw).decode() != encoded:
            return None
        identifier, _, secret = raw.decode("utf-8").partition(":")
    except (binascii.Error, UnicodeError, ValueError):
        return None
    if not identifier or not secret or len(secret.encode("utf-16-le")) > 1024:
        return None
    client = registrations().get(identifier)
    if client and hmac.compare_digest(client.secret_hash, digest(secret)):
        return client
    return None


@dataclass(frozen=True)
class Source:
    user_id: UUID
    version: int
    expires: int


def signing_secret() -> bytes:
    secret = os.getenv("NEXTAUTH_SECRET", "").strip()
    if not secret:
        raise Unavailable()
    return secret.encode()


def web_token(source: Source, now: int, *, password_reset_required: bool) -> str:
    if source.expires <= now or source.version < 1:
        raise Unavailable()
    return jwt.encode(
        {
            "sub": str(source.user_id),
            "password_reset_required": password_reset_required,
            "session_version": source.version,
            "iat": now,
            "exp": min(source.expires, now + MAX_SESSION),
            "jti": str(uuid4()),
        },
        signing_secret(),
        algorithm="HS256",
    )


def direct_token(source: Source, now: int, *, audience: str = DIRECT) -> str:
    """This cookie cannot authenticate at Portal or another direct service."""
    if audience not in (DIRECT, ATLAS):
        raise Rejected()
    return jwt.encode(
        {
            "iss": SOURCE,
            "aud": audience,
            "purpose": "direct-browser",
            "sub": str(source.user_id),
            "session_version": source.version,
            "iat": now,
            "exp": min(source.expires, now + MAX_SESSION),
            "jti": opaque(),
        },
        signing_secret(),
        algorithm="HS256",
    )


def direct_source(token: str, *, audience: str = DIRECT) -> Source:
    if audience not in (DIRECT, ATLAS):
        raise Rejected()
    try:
        claims = jwt.decode(
            token,
            signing_secret(),
            algorithms=["HS256"],
            audience=audience,
            issuer=SOURCE,
            options={"require": ["iss", "aud", "sub", "iat", "exp", "jti", "session_version"]},
        )
        if (
            claims["aud"] != audience
            or claims.get("purpose") != "direct-browser"
            or not OPAQUE.fullmatch(claims["jti"])
            or type(claims["session_version"]) is not int
            or claims["session_version"] < 1
            or type(claims["iat"]) is not int
            or type(claims["exp"]) is not int
            or not 0 < claims["exp"] - claims["iat"] <= MAX_SESSION
        ):
            raise Rejected()
        return Source(UUID(claims["sub"]), claims["session_version"], claims["exp"])
    except (jwt.PyJWTError, ValueError, TypeError, AttributeError) as exc:
        raise Rejected() from exc


def ticket(client: Client, source: Source, now: int, *, renewal: bool = False) -> str:
    if client.consumer not in ("73", "86") or source.expires <= now:
        raise Rejected()
    purpose = RENEWAL if renewal else CONSUMER
    return jwt.encode(
        {
            "iss": issuer(),
            "sub": str(source.user_id),
            "aud": "41",
            "purpose": purpose,
            "consumer_app": client.consumer,
            "client_id": client.client_id,
            "registration_hash": client.binding,
            "session_version": source.version,
            "iat": now,
            "exp": source.expires if renewal else min(source.expires, now + LIFETIME),
            "jti": opaque(),
        },
        consumer_signing_key(signing_secret(), purpose),
        algorithm="HS256",
    )


def renewal_source(client: Client, proof: str) -> Source:
    if not client.consumer:
        raise Rejected()
    try:
        claims = jwt.decode(
            proof,
            consumer_signing_key(signing_secret(), RENEWAL),
            algorithms=["HS256"],
            audience="41",
            issuer=issuer(),
            options={
                "require": ["iss", "aud", "sub", "iat", "exp", "jti", "session_version"]
            },
        )
        header = jwt.get_unverified_header(proof)
        if (
            header.get("typ") != "JWT"
            or claims["aud"] != "41"
            or claims.get("purpose") != RENEWAL
            or claims.get("consumer_app") != client.consumer
            or claims.get("client_id") != client.client_id
            or not hmac.compare_digest(
                claims.get("registration_hash", ""), client.binding
            )
            or not OPAQUE.fullmatch(claims["jti"])
            or type(claims["session_version"]) is not int
            or claims["session_version"] < 1
            or type(claims["iat"]) is not int
            or type(claims["exp"]) is not int
            or not 0 < claims["exp"] - claims["iat"] <= MAX_SESSION
        ):
            raise Rejected()
        subject = UUID(claims["sub"])
        if str(subject) != claims["sub"]:
            raise Rejected()
        return Source(subject, claims["session_version"], claims["exp"])
    except (jwt.PyJWTError, ValueError, TypeError, AttributeError) as exc:
        raise Rejected() from exc
