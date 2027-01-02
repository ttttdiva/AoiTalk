"""Per-user first-login operation guide state stored in ``users.user_settings``.

The state lives under the single ``onboarding_guide`` key of the existing JSON
``user_settings`` column (no schema migration).  It is owned by the
authenticated user and is exposed through ``GET/PATCH /api/users/me/settings``.

Shape::

    {"version": int >= 1, "completed": bool, "skipped": bool,
     "current_step": int >= 0, "updated_at": ISO-8601 UTC, set by the server}

This module is pure (no I/O) so it can be unit-tested and reused by both the
route layer and any other reader.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

ONBOARDING_GUIDE_KEY = "onboarding_guide"
ONBOARDING_GUIDE_VERSION = 1
MAX_CURRENT_STEP = 1000

# Fields a client may send.
_CLIENT_FIELDS = frozenset({"version", "completed", "skipped", "current_step"})
# Server-managed fields that may be echoed back when a client spreads the full
# GET /api/users/me/settings payload into a PATCH request.  They are accepted
# without error and stripped so the server remains authoritative.
_SERVER_MANAGED_FIELDS = frozenset({"updated_at"})


class OnboardingGuideValidationError(ValueError):
    """Raised when a client-supplied ``onboarding_guide`` patch is invalid."""


def default_onboarding_guide() -> Dict[str, Any]:
    """Return the state of a user who has not yet seen the guide."""
    return {
        "version": ONBOARDING_GUIDE_VERSION,
        "completed": False,
        "skipped": False,
        "current_step": 0,
        "updated_at": None,
    }


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_updated_at(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not value:
        return None
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value


def normalize_onboarding_guide(raw: Any) -> Dict[str, Any]:
    """Leniently normalize a stored value (never raises).

    Anything missing or malformed falls back to the default for that field so
    a corrupted row can never block the user or crash a settings read.
    """
    state = default_onboarding_guide()
    if not isinstance(raw, dict):
        return state
    version = raw.get("version")
    if _is_int(version) and version >= 1:
        state["version"] = version
    for flag in ("completed", "skipped"):
        if isinstance(raw.get(flag), bool):
            state[flag] = raw[flag]
    step = raw.get("current_step")
    if _is_int(step) and 0 <= step <= MAX_CURRENT_STEP:
        state["current_step"] = step
    state["updated_at"] = _valid_updated_at(raw.get("updated_at"))
    return state


def validate_onboarding_guide_patch(patch: Any) -> Dict[str, Any]:
    """Strictly validate a client patch and return a copy of the allowed fields.

    Partial patches are allowed.  Unknown fields, wrong types, ``version < 1``
    and a negative / oversized ``current_step`` raise
    :class:`OnboardingGuideValidationError`.
    """
    if not isinstance(patch, dict):
        raise OnboardingGuideValidationError("onboarding_guide must be an object")
    unknown = sorted(
        str(key)
        for key in patch
        if key not in _CLIENT_FIELDS and key not in _SERVER_MANAGED_FIELDS
    )
    if unknown:
        raise OnboardingGuideValidationError(
            "onboarding_guide has unsupported fields: " + ", ".join(unknown)
        )
    result: Dict[str, Any] = {}
    if "version" in patch:
        if not _is_int(patch["version"]) or patch["version"] < 1:
            raise OnboardingGuideValidationError(
                "onboarding_guide.version must be an integer >= 1"
            )
        result["version"] = patch["version"]
    for flag in ("completed", "skipped"):
        if flag in patch:
            if not isinstance(patch[flag], bool):
                raise OnboardingGuideValidationError(
                    f"onboarding_guide.{flag} must be a boolean"
                )
            result[flag] = patch[flag]
    if "current_step" in patch:
        step = patch["current_step"]
        if not _is_int(step) or step < 0 or step > MAX_CURRENT_STEP:
            raise OnboardingGuideValidationError(
                f"onboarding_guide.current_step must be an integer between 0 and {MAX_CURRENT_STEP}"
            )
        result["current_step"] = step
    return result


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def apply_onboarding_guide_patch(
    settings: Dict[str, Any],
    patch: Dict[str, Any],
    *,
    now: Optional[str] = None,
) -> Dict[str, Any]:
    """Merge a validated ``onboarding_guide`` patch into locked ``settings``.

    Once a user has completed or skipped a guide version, stale updates for the
    same or older version cannot roll the state back to pending or overwrite
    completion with a skip.  In that case the existing normalized state (and
    its ``updated_at``) is preserved unchanged.
    """
    result = dict(settings)
    if not patch:
        return result
    has_existing = ONBOARDING_GUIDE_KEY in result
    current = normalize_onboarding_guide(result.get(ONBOARDING_GUIDE_KEY))
    target_version = patch.get("version", current["version"])
    if target_version < current["version"]:
        if has_existing:
            result[ONBOARDING_GUIDE_KEY] = current
        return result
    if target_version == current["version"] and (current["completed"] or current["skipped"]):
        result[ONBOARDING_GUIDE_KEY] = current
        return result
    if target_version > current["version"]:
        next_state = default_onboarding_guide()
        next_state["version"] = target_version
        next_state.update(patch)
    else:
        next_state = dict(current)
        next_state.update(patch)
    normalized = normalize_onboarding_guide(next_state)
    normalized["updated_at"] = now or _now_iso()
    result[ONBOARDING_GUIDE_KEY] = normalized
    return result


def stamp_onboarding_guide(settings: Dict[str, Any], *, now: Optional[str] = None) -> Dict[str, Any]:
    """Normalize ``settings['onboarding_guide']`` in place-copy and stamp ``updated_at``.

    Used as the ``transform`` of ``UserRepository.patch_user_settings`` after
    the (already validated) partial patch was merged into the locked row.
    Other keys are returned untouched.
    """
    result = dict(settings)
    state = normalize_onboarding_guide(result.get(ONBOARDING_GUIDE_KEY))
    state["updated_at"] = now or _now_iso()
    result[ONBOARDING_GUIDE_KEY] = state
    return result


def with_onboarding_guide_default(settings: Dict[str, Any]) -> Dict[str, Any]:
    """Return the normalized guide state for a read (default when absent)."""
    return normalize_onboarding_guide(settings.get(ONBOARDING_GUIDE_KEY) if isinstance(settings, dict) else None)
