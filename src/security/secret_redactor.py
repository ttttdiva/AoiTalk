"""Redaction of credentials in runtime output."""

from __future__ import annotations

import os
import re
from typing import Any, Iterable, Mapping

_SECRET_ENV_NAME_RE = re.compile(
    r"(?i)(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|COOKIE|CREDENTIAL|AUTH|PRIVATE)"
)
_SECRET_TEXT_RES = (
    re.compile(
        r"(?i)\b((?:[A-Za-z0-9_]*?)(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|"
        r"secret|password|passwd|credential|cookie|authorization))(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
    ),
    re.compile(r"(?is)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"\b(?:sk|ghp|gho|ghs|github_pat|xox[baprs]|aoitpat)[-_][A-Za-z0-9_-]{12,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
)

class SecretRedactor:
    """Redact credential-looking text and the literal values of secret env vars."""

    def __init__(self, extra_values: Iterable[str] = ()):
        values = set()
        for name, value in os.environ.items():
            if value and len(value) >= 8 and _SECRET_ENV_NAME_RE.search(name):
                values.add(value)
        for value in extra_values:
            if isinstance(value, str) and len(value) >= 8:
                values.add(value)
        # Longest first so an overlapping shorter value cannot leave a suffix.
        self._values = sorted(values, key=len, reverse=True)

    def text(self, value: Any, limit: int | None = None, *, redact: bool = True) -> str:
        text = value if isinstance(value, str) else str(value)
        for secret in self._values if redact else ():
            if secret in text:
                text = text.replace(secret, "[REDACTED]")
        for pattern in _SECRET_TEXT_RES if redact else ():
            if pattern.groups >= 3:
                text = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", text)
            else:
                text = pattern.sub("[REDACTED]", text)
        if limit is not None and len(text) > limit:
            head = max(0, limit - 200)
            text = text[:head] + f"\n...[truncated {len(text) - limit} chars]...\n" + text[-150:]
        return text

    def value(self, value: Any, limit: int = 20_000) -> Any:
        if isinstance(value, str):
            return self.text(value, limit)
        if isinstance(value, Mapping):
            result = {}
            for key, item in value.items():
                if isinstance(key, str) and _SECRET_ENV_NAME_RE.search(key) and isinstance(item, str) and item:
                    result[key] = "[REDACTED]"
                else:
                    result[str(key)] = self.value(item, limit)
            return result
        if isinstance(value, (list, tuple)):
            return [self.value(item, limit) for item in list(value)[:500]]
        return value


