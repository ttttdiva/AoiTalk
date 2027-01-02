"""Authorize read-only requests on AoiTalk's DNS-pinned transport."""
import ipaddress
import re
import socket
from urllib.parse import urlsplit


class GatewayUnavailable(RuntimeError):
    pass


def is_public_ip(address):
    if isinstance(address, ipaddress.IPv6Address):
        if address.is_site_local:
            return False
        address = address.ipv4_mapped or address
    return address.is_global and not address.is_multicast


def validate_url(url):
    if not isinstance(url, str) or "\\" in url or any(
            char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url):
        raise ValueError("ssrf_blocked")
    try:
        parts = urlsplit(url)
        port = parts.port
        ascii_host = (parts.hostname or "").encode("idna").decode("ascii").lower()
    except ValueError as exc:
        raise ValueError("ssrf_blocked") from exc
    host = ascii_host.removesuffix(".")
    bracketed = parts.netloc.startswith("[")
    if (parts.scheme not in {"http", "https"} or not host or port == 0
            or (bracketed and ":" not in host)
            or parts.username is not None or parts.password is not None
            or not re.fullmatch(r"(?:\[[^\[\]]+\]|[^:\[\]]+)(?::[0-9]+)?", parts.netloc)):
        raise ValueError("ssrf_blocked")
    if (host in {"firecrawl.dev", "localhost", "localhost.localdomain"}
            or host.endswith((".firecrawl.dev", ".local", ".localhost", ".localhost.localdomain"))
            or "%" in host):
        raise ValueError("ssrf_blocked")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # Reject non-canonical numeric/octal/hex/shortened IPv4 notations
        # (e.g. 127.1, 0177.0.0.1, 2130706433, 0x7f000001).
        try:
            socket.inet_aton(host)
        except OSError:
            pass
        else:
            raise ValueError("ssrf_blocked") from None
        if all(label.isdigit() or label.startswith("0x") for label in host.split(".") if label):
            raise ValueError("ssrf_blocked") from None
        # IDNA conversion must not introduce a delimiter into the authority.
        if not re.fullmatch(r"[a-z0-9._-]+", host):
            raise ValueError("ssrf_blocked") from None
    else:
        if not is_public_ip(ip):
            raise ValueError("ssrf_blocked")
    # Use the same ASCII authority for validation, DNS and the HTTP client.
    # Retain the DNS root dot when the caller supplied an absolute DNS name.
    authority = f"[{ascii_host}]" if bracketed else ascii_host
    if port is not None:
        authority += f":{port}"
    parts = parts._replace(netloc=authority, fragment="")
    return parts, (parts.scheme, host, port or (443 if parts.scheme == "https" else 80))


class _CombinedReservation:
    def __init__(self, local, shared):
        self.local = local
        self.shared = shared
        self.reserved = shared.reserved

    def settle(self, actual):
        self.local.settle(actual)
        self.shared.settle(actual)

    @property
    def settled(self):
        return self.shared.settled


class _CombinedBudget:
    def __init__(self, local, shared):
        self.local = local
        self.shared = shared

    def reserve(self, requested):
        local = self.local.reserve(requested)
        try:
            shared = self.shared.reserve(local.reserved)
        except BaseException:
            local.settle(0)
            raise
        return _CombinedReservation(local, shared)


class OutboundGateway:
    def __init__(self, *, privacy_gateway=None, config=None, max_bytes=8 * 1024 * 1024, hop_authorize=None):
        self.privacy_gateway = privacy_gateway
        self.config = config
        self.max_bytes = max_bytes
        self.hop_authorize = hop_authorize

    async def request(self, url, *, method="GET", hop_authorize=None, send_authorize=None, wire_budget=None,
                      cookie_header_for=None, private=False):
        parts, scope = validate_url(url)
        if method not in {"GET", "HEAD"} or (cookie_header_for is not None and parts.scheme != "https"):
            raise ValueError("policy_denied")
        evaluator = hop_authorize or self.hop_authorize
        if evaluator is None:
            raise GatewayUnavailable("per-hop authority evaluator is required")
        from ._connection_pool import current_idle_connections
        from ._transport import ScopedUrlIngest
        private = private or cookie_header_for is not None
        pool = current_idle_connections() if method == "GET" and not (private or parts.query) else None
        ingest = ScopedUrlIngest(scope=scope, config=self.config,
                                 privacy_gateway=self.privacy_gateway,
                                 max_total_bytes=self.max_bytes,
                                 max_response_bytes=self.max_bytes,
                                 hop_authorize=evaluator,
                                 send_authorize=send_authorize or evaluator,
                                 private=private, connection_pool=pool)
        if wire_budget is not None:
            ingest._byte_budget = _CombinedBudget(ingest._byte_budget, wire_budget)
        try:
            if cookie_header_for is not None:
                return await ingest._safe_get(None, parts.geturl(), method=method, cookie_header_for=cookie_header_for)
            return await ingest._safe_get(None, parts.geturl(), method=method)
        finally:
            ingest.close()
            if pool is not None:
                pool.schedule_cleanup()
