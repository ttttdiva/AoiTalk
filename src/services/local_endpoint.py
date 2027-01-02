"""モデルの接続先が、許可されたローカルの宛先かを確認する。"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import httpx


class LocalEndpointRefused(ValueError):
    """接続先が許可されたローカルの宛先ではない。"""


def local_endpoint(raw: Any, provider: str, hosts: tuple[str, ...]) -> httpx.URL:
    """許可されたローカルの宛先なら正規化した URL を返し、そうでなければ例外を送出する。"""
    from .outbound_privacy_service import provider_classification

    value = str(raw or "")
    try:
        parts = urlsplit(value)
        if (
            not parts.hostname or parts.scheme not in {"http", "https"} or parts.port == 0
            or parts.username is not None or parts.password is not None
            or parts.netloc.endswith(":")
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in "\\?#" for c in value)
            or provider_classification(provider, base_url=value, trusted_local_hosts=hosts) != "local"
        ):
            raise LocalEndpointRefused
        target = httpx.URL(value.rstrip("/") + "/")
        # Verify the HTTP library's interpretation as well as the configured URL.
        if target.host.casefold() != parts.hostname.casefold():
            raise LocalEndpointRefused
        return target
    except (httpx.InvalidURL, ValueError):
        raise LocalEndpointRefused from None
