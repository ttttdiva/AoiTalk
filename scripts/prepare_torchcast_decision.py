"""Install the pinned Torchcast artifact in an external model directory."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

from filelock import FileLock

REPO = "torchcast-ai/torchcast-decision-4b"
REVISION = "492bfb19662f3c6e601cc9c4bd2911ac95609ed4"
WEIGHTS = {
    "model-00001-of-00003.safetensors": (4958192864, "13d6c12effda844c0da68b83e3e962f326fca2fb9443ea4c1447070171fe15ce"),
    "model-00002-of-00003.safetensors": (4993498424, "2a4fc379d3a38688df68e1af6d0c179c71d60e8047757100592585689e4abb5b"),
    "model-00003-of-00003.safetensors": (398327248, "9132529e66cac3079a828b70ff720888e735b62dcc8a839f7c42730ef896d42c"),
}
# Git blob IDs from the pinned Hugging Face revision, not from the local files.
SOURCE = {
    "__init__.py": "eb5f0b528ff25857e2c5a9723a4cd15bb9d56359",
    "_pin_triton.py": "c3b8ccdecb2749d10649c5647cedcbe168da8f84",
    "check.py": "653a3a205c94651a3fd40ebf4cb4873d341e38e2",
    "model.py": "a3aa2405cecbf6221a95d671d2aad81612b0d297",
    "render.py": "562be7ee0324ed8998e0d5056120240607f22087",
    "server.py": "026be9d77f17c45b26f874d6c692f450005d4048",
}
CHUNK_BYTES = 32 * 1024 * 1024


def verify_weight(path: Path, name: str):
    size, expected = WEIGHTS[name]
    file = path / name
    if file.stat().st_size != size:
        raise ValueError(f"Size mismatch: {name}")
    with file.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError(f"SHA-256 mismatch: {name}")


def verify_sources(path: Path):
    for name, expected in SOURCE.items():
        contents = (path / "torchcast_decision" / name).read_bytes()
        blob = hashlib.sha1(f"blob {len(contents)}\0".encode() + contents).hexdigest()
        if blob != expected:
            raise ValueError(f"Source integrity mismatch: {name}")
    for name in ("decision_config.json", "config.json", "tokenizer.json"):
        if not (path / name).is_file():
            raise ValueError(f"Missing artifact: {name}")


def verify(path: Path):
    verify_sources(path)
    for name in WEIGHTS:
        verify_weight(path, name)


def download_ranges(path: Path):
    """Resume bounded parallel HTTPS ranges when the Hub/Xet transfer stalls."""
    curl = shutil.which("curl.exe" if os.name == "nt" else "curl")
    if not curl:
        raise RuntimeError("curl required for range transfer")
    staging = path / ".range-download"
    staging.mkdir(exist_ok=True)
    jobs = []
    missing = []
    for name, (size, _) in WEIGHTS.items():
        if (path / name).exists():
            verify_weight(path, name)
            continue
        missing.append(name)
        for start in range(0, size, CHUNK_BYTES):
            stop = min(size, start + CHUNK_BYTES)
            jobs.append((name, start, stop, staging / f"{name}.{start}.part"))

    def transfer(job):
        name, start, stop, part = job
        if part.is_file() and part.stat().st_size == stop - start:
            return
        tmp = part.with_suffix(".partial")
        url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{name}"
        result = subprocess.run(
            [curl, "--location", "--fail", "--silent", "--show-error",
             "--connect-timeout", "20", "--max-time", "240", "--retry", "3",
             "--retry-delay", "3", "--range", f"{start}-{stop-1}",
             "--output", str(tmp), "--write-out", "%{http_code}", url],
            capture_output=True, text=True, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if result.returncode or result.stdout.strip() != "206" or not tmp.is_file() or tmp.stat().st_size != stop-start:
            raise RuntimeError(f"Range failed: {name} {start}-{stop-1}")
        tmp.replace(part)

    with ThreadPoolExecutor(max_workers=12) as pool:
        from concurrent.futures import as_completed
        futures = [pool.submit(transfer, job) for job in jobs]
        for completed, future in enumerate(as_completed(futures), start=1):
            future.result()
            if completed % 8 == 0 or completed == len(jobs):
                print(f"Verified-size ranges: {completed}/{len(jobs)}", flush=True)

    for name in missing:
        target = path / name
        assembled = target.with_suffix(".assembling")
        with assembled.open("wb") as dst:
            for job_name, _, _, part in jobs:
                if job_name == name:
                    with part.open("rb") as src:
                        shutil.copyfileobj(src, dst, length=1024 * 1024)
        size, expected = WEIGHTS[name]
        with assembled.open("rb") as f:
            if assembled.stat().st_size != size or hashlib.file_digest(f, "sha256").hexdigest() != expected:
                raise ValueError(f"Assembly integrity mismatch: {name}")
        assembled.replace(target)
        for job_name, _, _, part in jobs:
            if job_name == name:
                part.unlink()
    if staging.exists() and not any(staging.iterdir()):
        staging.rmdir()


def prepare(path: Path, *, range_download: bool = False):
    # Keep all transfer state on the external model volume and never use a token.
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    os.environ["HF_HOME"] = str(path / ".cache" / "huggingface")
    os.environ["HF_XET_CACHE"] = str(path / ".cache" / "huggingface" / "xet")
    from huggingface_hub import snapshot_download
    path.mkdir(parents=True, exist_ok=True)
    with FileLock(path / ".install.lock"):
        marker = path / ".verified-revision"
        if marker.is_file() and marker.read_text(encoding="ascii").strip() == REVISION:
            verify(path)
            return
        use_ranges = range_download or (path / ".range-download").is_dir()
        snapshot_download(repo_id=REPO, revision=REVISION, local_dir=path, token=False,
                          max_workers=4, ignore_patterns=list(WEIGHTS) if use_ranges else None)
        verify_sources(path)
        if use_ranges:
            download_ranges(path)
        verify(path)
        marker.write_text(REVISION + "\n", encoding="ascii")
    print(f"Verified pinned Torchcast revision {REVISION}: {path}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--range-download", action="store_true")
    args = parser.parse_args()
    prepare(args.model_dir.resolve(), range_download=args.range_download)
