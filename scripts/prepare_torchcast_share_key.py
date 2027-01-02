"""Provision a dedicated same-user native Decision credential without printing it."""
import os
from pathlib import Path
import re
import secrets


def main():
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise SystemExit("LOCALAPPDATA is required")
    directory = Path(local) / "AoiTalk"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "torchcast-share.key"
    if path.is_symlink():
        raise SystemExit("Unexpected shared credential symlink")
    try:
        with path.open("x", encoding="ascii", newline="\n") as stream:
            stream.write(secrets.token_urlsafe(32) + "\n")
    except FileExistsError:
        pass
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", path.read_text(encoding="ascii").strip()):
        raise SystemExit("Existing shared credential is invalid; no replacement performed")
    print("Torchcast shared native credential is provisioned.")


if __name__ == "__main__":
    main()
