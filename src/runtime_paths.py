"""Code follows the selected commit. Machine state and project 41 stay at home."""

import os
from pathlib import Path
import re


def home_for(source: Path) -> Path:
    if (source.parent.parts[-2:] == (".local", "runtime")
            and re.fullmatch("[0-9a-f]{40}", source.name)):
        return source.parents[2]
    return source


SOURCE_ROOT = Path(__file__).resolve().parents[1]
HOME_ROOT = home_for(SOURCE_ROOT)
SOURCE_REVISION = SOURCE_ROOT.name if HOME_ROOT != SOURCE_ROOT else None


# A coordinator or broker can outlive several backend generations. Its open
# handle is released by the OS on exit, including abnormal termination.
_source_handle = None
if SOURCE_REVISION and SOURCE_ROOT.with_suffix(".owned").is_file():
    _source_handle = SOURCE_ROOT.with_suffix(".owned").open("rb")
    if os.name != "nt":
        import fcntl

        fcntl.flock(_source_handle, fcntl.LOCK_SH)


def release_source() -> None:
    """The deployment operator has finished using its temporary build source."""
    if _source_handle:
        _source_handle.close()


def module_environment() -> dict[str, str]:
    """Run python -m from home without importing Python modules from cwd."""
    return {**os.environ, "PYTHONSAFEPATH": "1", "PYTHONPATH": str(SOURCE_ROOT)}
