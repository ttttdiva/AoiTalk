"""Apply acquisition scope before every existing pinned HTTP hop."""
import asyncio
import ipaddress
import socket
from dataclasses import replace

from src.services.url_ingest_service import UrlIngestService, _TransportCancelled

from .gateway import is_public_ip, validate_url


async def resolve_public_address(host, port):
    """Check the entire DNS answer and return one address for a pinned connection."""
    answers = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    addresses = {item[4][0] for item in answers}
    if not addresses:
        raise ValueError("ssrf_blocked")
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
        if not is_public_ip(ip):
            raise ValueError("ssrf_blocked")
    return sorted(addresses)[0]


class _ScopedPrivacyGateway:
    """Recheck authority at the sender after asynchronous DNS and privacy review."""

    def __init__(self, gateway, authorize, *, private):
        self.gateway = gateway
        self.authorize = authorize
        self.private = private

    def ensure_provider_allowed(self, provider, *, base_url):
        parts, _ = validate_url(base_url)
        ensure_allowed = getattr(self.gateway, "ensure_provider_allowed", None)
        if callable(ensure_allowed):
            return ensure_allowed(provider, base_url=parts.geturl())

    async def execute(self, payload, *, sender, base_url, descriptor, **kwargs):
        parts, _ = validate_url(base_url)
        destination = parts.geturl()
        audit_destination = parts._replace(path="", query="").geturl() if self.private else destination

        async def send(protected_payload):
            try:
                await self.authorize(destination)
            except asyncio.CancelledError as exc:
                # The pinned transport has not taken ownership of the reservation.
                raise _TransportCancelled() from exc
            return await sender(protected_payload)

        return await self.gateway.execute(payload, sender=send, base_url=audit_destination,
                                          descriptor=replace(descriptor, destination=audit_destination), **kwargs)


class ScopedUrlIngest(UrlIngestService):
    def __init__(self, *, scope, hop_authorize=None, send_authorize=None, private=False,
                 connection_pool=None, **kwargs):
        self.scope = scope
        self.hop_authorize = hop_authorize
        super().__init__(**kwargs)
        self._pinned_connection_pool = connection_pool
        if send_authorize is not None:
            self._privacy_gateway = _ScopedPrivacyGateway(self._privacy_gateway, send_authorize, private=private)

    async def _resolve_public_url(self, url):
        parts, origin = validate_url(url)
        if origin != self.scope:
            raise ValueError("policy_denied: redirect outside origin")
        if self.hop_authorize is not None:
            await self.hop_authorize(parts.geturl())
        return parts, await resolve_public_address(parts.hostname, origin[2])
