"""Cache pinned pure-Python pytest wheels for offline Pickle Job tests."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
WHEEL_LIMIT = 4 * 1024 * 1024


def provision(cache: Path) -> None:
    manifest = json.loads((ROOT / "resources/pickle-test-wheels.json").read_text(encoding="utf-8"))
    cache.mkdir(parents=True, exist_ok=True)
    for name, digest in manifest["wheels"].items():
        url = manifest["downloads"][name]
        parts = urlsplit(url)
        if (Path(name).name != name or not name.endswith("-none-any.whl")
                or parts.scheme != "https" or parts.netloc != "files.pythonhosted.org"):
            raise ValueError("Invalid pinned wheel in the Pickle test manifest")
        target = cache / name
        if target.is_file() and target.stat().st_size <= WHEEL_LIMIT:
            if hashlib.sha256(target.read_bytes()).hexdigest() == digest:
                continue
        with urlopen(url, timeout=30) as response:
            data = response.read(WHEEL_LIMIT + 1)
        if len(data) > WHEEL_LIMIT or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Download integrity check failed for {name}")
        temp = NamedTemporaryFile(dir=cache, delete=False)
        staged = Path(temp.name)
        try:
            with temp:
                temp.write(data)
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)
    print(f"Verified {len(manifest['wheels'])} offline test dependencies in {cache}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / "cache/pickle-test-wheels/v1")
    provision(parser.parse_args().cache)
