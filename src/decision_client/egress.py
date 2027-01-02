"""Pre-send review for standalone use: a payload that contains a credential never leaves."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Mapping

_NAME = re.compile("KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.I)
_UNRELATED_GOOGLE = re.compile("GOOGLE|GEMINI|PROMO", re.I)
DEDICATED_GEMINI = "GEMINI_DECISION_API_KEY"


def contains_secret(payload: Any, env: Mapping[str, str] | None = None) -> bool:
    """True when any credential-looking environment value appears in ``payload``.

    Fails closed: a payload that cannot be serialised is treated as unsafe.
    """
    env = os.environ if env is None else env
    try:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return True
    for name, raw in env.items():
        if not _NAME.search(name):
            continue
        if name != DEDICATED_GEMINI and _UNRELATED_GOOGLE.search(name):
            continue
        value = str(raw).strip()
        if not value or (name != DEDICATED_GEMINI and len(value) < 8):
            continue
        if value in text or json.dumps(value, ensure_ascii=False)[1:-1] in text:
            return True
    return False
