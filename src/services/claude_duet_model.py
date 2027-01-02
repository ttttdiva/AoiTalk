"""Fresh, authenticated Duet model observations; independent of allowance/billing."""
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from filelock import FileLock, Timeout

from . import claude_duet_quota as quota

CANONICAL = frozenset(("claude-opus-5-6",))
#: What the owner set in Duet. Its pages don't show the model of a channel, so this counts while nothing was read.
SET_BY_OWNER = "claude-opus-5-6"


def normalize(value):
    return value if isinstance(value, str) and value in CANONICAL else None


def _path(owner: str, scope: str) -> Path:
    return quota._path(owner, scope).with_suffix(".model.json")


def record_browser_choice(owner: str, scope: str, model) -> None:
    if not owner or not scope:
        return
    path = _path(owner, scope)
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(path) + ".lock", timeout=.5):
            with NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as stream:
                temp = Path(stream.name)
                json.dump({"source": "selected_model_control", "version": 1,
                           "observed_at": datetime.now(timezone.utc).isoformat(),
                           "model_id": normalize(model)}, stream)
            temp.replace(path)
    except (OSError, Timeout):
        pass
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def read_browser_choice(owner: str, scope: str, *, now: datetime | None = None):
    if not owner or not scope:
        return None
    try:
        now = now or datetime.now(timezone.utc)
        path = _path(owner, scope)
        if path.stat().st_size > 2048:
            return None
        value = json.loads(path.read_text(encoding="utf8"))
        if (not isinstance(value, dict) or value.get("version") != 1
                or value.get("source") != "selected_model_control"):
            return None
        age = now - quota._timestamp(value.get("observed_at"))
        if 0 <= age.total_seconds() < quota.FRESH_FOR.total_seconds() and now < quota.PROMO_END:
            return normalize(value.get("model_id"))
    except (OSError, ValueError, TypeError, OverflowError):
        pass
    return None
