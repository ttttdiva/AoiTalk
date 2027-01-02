"""Safe environment projection for scoped guest processes."""
from __future__ import annotations

from typing import Any

# Values intentionally forwarded into the guest namespace.  Host-derived
# paths, credentials, provider endpoints and arbitrary environment variables
# never cross the WSL/bwrap boundary.  Dynamic local preview uses only the
# loopback bind values below.
SCOPED_GUEST_PATH = "/opt/aoitalk/toolchain/bin:/usr/bin:/bin"

SCOPED_GUEST_ENV_ALLOWLIST = frozenset(
    {
        "BROWSER",
        "CI",
        "HOST",
        "HOSTNAME",
        "LANG",
        "LC_ALL",
        "NODE_ENV",
        "NO_COLOR",
        "PORT",
        "PATH",
        "PYTHON_DOTENV_DISABLED",
        "PYTHONIOENCODING",
        "PYTHONUNBUFFERED",
        "TZ",
    }
)


def scoped_guest_env(values: dict[str, Any] | None = None) -> dict[str, str]:
    """Project safe scalar values into the guest process environment."""

    result: dict[str, str] = {}
    for name in SCOPED_GUEST_ENV_ALLOWLIST:
        value = (values or {}).get(name)
        if value is None:
            continue
        text = str(value)
        if not text or "\x00" in text or "\r" in text or "\n" in text:
            continue
        result[name] = SCOPED_GUEST_PATH if name == "PATH" else text[:512]
    return result


