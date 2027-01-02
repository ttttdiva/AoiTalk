"""Native, in-process Grok Bot AgentLink client."""

from .client import GrokGatewayClient
from .dpapi import DPAPIUnprotector, WindowsDPAPIUnprotector
from .link import GrokDiagnostic, GrokLink
from .profile import PROFILE_FILES, ProfileReader, WindowsProfileReader
from .route import (
    MAX_RESPONSE_BYTES,
    REQUEST_TIMEOUT_S,
    GrokLinkFailure,
    GrokRouteProvider,
    HttpResponse,
    HttpTransport,
    HttpxTransport,
)
from .secrets import (
    AccountPin,
    GrokCredentials,
    assert_account_pin,
    decrypt_v10_secret,
    read_credentials,
)

__all__ = [
    "AccountPin",
    "DPAPIUnprotector",
    "GrokCredentials",
    "GrokDiagnostic",
    "GrokGatewayClient",
    "GrokLink",
    "GrokLinkFailure",
    "GrokRouteProvider",
    "HttpResponse",
    "HttpTransport",
    "HttpxTransport",
    "MAX_RESPONSE_BYTES",
    "PROFILE_FILES",
    "ProfileReader",
    "REQUEST_TIMEOUT_S",
    "WindowsDPAPIUnprotector",
    "WindowsProfileReader",
    "assert_account_pin",
    "decrypt_v10_secret",
    "read_credentials",
]
