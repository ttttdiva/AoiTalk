"""Put the official TinyASR Japanese model and runtime into AOITALK_TINYASR_DIR.

Model and VAD: https://huggingface.co/TelegramMessenger/TinyASR
Source and browser build: https://github.com/dkaraush/tinyasr, the repository that page names.
Both are GPL-3.0-or-later, so they stay outside this repository and its packages.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.audio import tinyasr  # noqa: E402

SOURCE = "https://github.com/dkaraush/tinyasr"
COMMIT = "8bdecc4d2bdd3eb53f3c7961372f8b102ea86dd0"
MODELS = "https://huggingface.co/TelegramMessenger/TinyASR/resolve/fd84d0d9d53869464859e521b7e783ddae89f056/models/"
FILES = {
    tinyasr.MODEL: (MODELS + tinyasr.MODEL, "a45ae9ceefd835f445129186d305162ee40a2c7603b2c8bd762e4a51cbb303d7"),
    tinyasr.VAD: (MODELS + tinyasr.VAD, "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13"),
    tinyasr.WASM: (
        f"https://raw.githubusercontent.com/dkaraush/tinyasr/{COMMIT}/web/{tinyasr.WASM}",
        "feaf674f85b66ff80243397f3c10f103d5eef92ffae277490601ea45af2eb0e7",
    ),
}


def fetch(folder: Path, name: str) -> None:
    url, digest = FILES[name]
    target = folder / name
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
        return
    with urllib.request.urlopen(url, timeout=60) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit(f"{name}: SHA-256 does not match")
    target.write_bytes(data)


def build(folder: Path) -> None:
    temp = ROOT / "temp"
    temp.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="tinyasr-", dir=temp, ignore_cleanup_errors=True) as work:
        def git(*arguments: str) -> None:
            subprocess.run(["git", *arguments], cwd=work, check=True)

        git("init", "-q")
        git("sparse-checkout", "set", "--no-cone", "/src/", "/include/", "/Cargo.toml", "/LICENSE*", "/README.md")
        git("fetch", "-q", "--depth", "1", "--filter=blob:none", SOURCE, COMMIT)
        git("checkout", "-q", "FETCH_HEAD")
        # The checkout sits inside this repository; keep cargo from looking for it in our workspace.
        with (Path(work) / "Cargo.toml").open("a", encoding="utf-8") as manifest:
            manifest.write("\n[workspace]\n")
        subprocess.run(
            ["cargo", "rustc", "--release", "--features", "c-api", "--lib", "--crate-type", "cdylib",
             "--target-dir", str(Path(work) / "target")],
            cwd=work, check=True,
        )
        shutil.copyfile(Path(work) / "target" / "release" / tinyasr.LIBRARY, folder / tinyasr.LIBRARY)
        shutil.copyfile(Path(work) / "LICENSE", folder / "LICENSE")


def main() -> None:
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    folder = tinyasr.model_dir()
    if folder is None or not folder.is_absolute() or folder.resolve().is_relative_to(ROOT):
        raise SystemExit("AOITALK_TINYASR_DIR must name a folder outside this repository")
    folder.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        fetch(folder, name)
    if "--rebuild" in sys.argv or not (folder / tinyasr.LIBRARY).is_file():
        build(folder)
    tinyasr.load()
    print(f"TinyASR is ready: {folder}")


if __name__ == "__main__":
    main()
