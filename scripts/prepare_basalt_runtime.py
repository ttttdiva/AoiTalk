"""Explicit Windows Basalt preparation and local serving.

Model weights and native binaries use AoiTalk's existing separate storage roots.
No downloads occur as a side effect of ordinary application startup.
"""
from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
import shutil
import subprocess
import time
import struct
import zlib
from urllib.request import Request, urlopen
from urllib.error import URLError
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.llm.basalt_profile import (
    BASALT_PACKS, BASALT_RELEASE, BASALT_RELEASE_BYTES, BASALT_RELEASE_SHA256,
    BASALT_RELEASE_URL, BASALT_VERSION, DEFAULT_PACK,
    base_url, build_config, configured_basalt_model_path, cuda_environment,
    executable_at, launch_arguments, load_storage_environment, model_path,
    runtime_path, server_python, sha256, verify, verify_model,
)
from src.services.local_llm_paths import resolve_managed_runtime_root

def prepare_runtime(runtime: Path) -> Path:
    runtime.mkdir(parents=True, exist_ok=True)
    archive = runtime / BASALT_RELEASE
    if not archive.is_file() or sha256(archive) != BASALT_RELEASE_SHA256:
        # Resume the existing partial transfer; a completed but invalid archive
        # is rejected and must be repaired explicitly.
        if archive.exists() and archive.stat().st_size >= BASALT_RELEASE_BYTES:
            raise RuntimeError(f"Invalid completed release archive: {archive}")
        subprocess.run(["curl.exe", "--fail", "--location", "--retry", "3",
                        "--continue-at", "-", "--output", str(archive), BASALT_RELEASE_URL], check=True)
    verify(archive, BASALT_RELEASE_SHA256, BASALT_RELEASE_BYTES)
    with zipfile.ZipFile(archive) as pack:
        for item in pack.infolist():
            target = (runtime / item.filename).resolve()
            if not target.is_relative_to(runtime.resolve()):
                raise RuntimeError("Unexpected path in Basalt release archive")
        pack.extractall(runtime)
    exe = executable_at(runtime)
    verify_runtime_executable(exe)
    prepare_server_dependencies(exe)
    return exe

def prepare_server_dependencies(exe: Path) -> None:
    python = server_python(exe)
    distribution = python.parents[2]
    uv = shutil.which("uv")
    if not uv:
        raise RuntimeError("uv is required to install Basalt's pinned server packages.")
    # uv.lock pins every package; --locked refuses to drift from it.
    subprocess.run([uv, "sync", "--locked"], cwd=distribution, check=True)
    subprocess.run([str(exe), "doctor"], cwd=distribution, env=cuda_environment(), check=True)


def verify_runtime_executable(exe: Path) -> None:
    subprocess.run([str(exe), "--help"], cwd=exe.parent, env=cuda_environment(), check=True)

def prepare_model(path: Path, pack: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        if shutil.disk_usage(path.parent).free < pack["bytes"]:
            raise RuntimeError("Insufficient model storage space.")
        hf = shutil.which("hf")
        if not hf:
            raise RuntimeError("Hugging Face CLI (hf) is required.")
        subprocess.run([hf, "download", pack["repository"], pack["filename"],
                        "--revision", pack["revision"], "--local-dir", str(path.parent)], check=True)
    verify_model(path, pack, force=True)

def serve(runtime: Path, path: Path, pack: dict, context: int, gpu: int) -> None:
    argv, cwd, env = launch_arguments(runtime, path, pack, context, gpu)
    subprocess.run(argv, cwd=cwd, env=env, check=True)

def request_json(url: str, payload: dict | None = None, timeout: float = 5) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(url, data=data, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)

def color_test_image() -> str:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    row = bytes([0]) + bytes([255, 0, 0]) * 128 + bytes([0, 0, 255]) * 128
    image = (bytes.fromhex("89504e470d0a1a0a")
             + chunk(b"IHDR", struct.pack(">IIBBBBB", 256, 128, 8, 2, 0, 0, 0))
             + chunk(b"IDAT", zlib.compress(row * 128))
             + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(image).decode("ascii")

def completion(pack: dict, content: str | list, max_tokens: int) -> dict:
    started = time.perf_counter()
    response = request_json(base_url(pack) + "/chat/completions", {
        "model": pack["id"], "messages": [{"role": "user", "content": content}],
        "temperature": 0, "reasoning_effort": "none", "max_tokens": max_tokens,
    }, timeout=600)
    elapsed = time.perf_counter() - started
    answer = response["choices"][0]["message"]["content"]
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("Empty completion")
    usage = response.get("usage") or {}
    tokens = usage.get("completion_tokens")
    return {"answer": answer, "usage": usage, "elapsed_seconds": round(elapsed, 3),
            "end_to_end_completion_tokens_per_second": round(tokens / elapsed, 2) if isinstance(tokens, int) and elapsed else None}

def smoke(runtime: Path, path: Path, pack: dict, context: int, gpu: int, startup_timeout: float) -> None:
    import socket
    # Never adopt or terminate a listener not created by this verification.
    with socket.socket() as sock:
        sock.settimeout(0.5)
        if sock.connect_ex(("127.0.0.1", pack["port"])) == 0:
            raise RuntimeError("Basalt verification port is already occupied.")
    argv, cwd, env = launch_arguments(runtime, path, pack, context, gpu)
    log_dir = ROOT / "logs" / "basalt"
    log_dir.mkdir(parents=True, exist_ok=True)
    with (log_dir / f"smoke-server-{pack['subdir']}.log").open("w", encoding="utf-8") as log:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + startup_timeout
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"Basalt exited with {proc.returncode}; see smoke-server.log")
                try:
                    health = request_json(base_url(pack).removesuffix("/v1") + "/health")
                    models = request_json(base_url(pack) + "/models")
                    if health.get("loaded") and any(x.get("id") == pack["id"] for x in models.get("data", [])):
                        break
                except (URLError, TimeoutError, ValueError):
                    pass
                time.sleep(2)
            else:
                raise RuntimeError("Basalt model did not become ready.")
            text = completion(pack, "Reply with exactly the word ready.", 32)
            if "ready" not in text["answer"].lower():
                raise RuntimeError(f"Text smoke test failed: {text}")
            print(json.dumps({"text_smoke": text}, ensure_ascii=False), flush=True)
            benchmark = completion(pack, "Write a detailed 500-word explanation of how a rainbow forms, with no headings.", 256)
            print(json.dumps({"text_benchmark": benchmark}, ensure_ascii=False), flush=True)
            # Glimmer maps reasoning_effort "none" to low and spends dozens of
            # tokens reasoning first; 64 truncates the visible answer.
            vision = completion(pack, [{"type": "text", "text": "Which color is on the left and which color is on the right? Answer in English."},
                                 {"type": "image_url", "image_url": {"url": color_test_image()}}], 256)
            answer = vision["answer"].lower()
            if not ("red" in answer and "blue" in answer and answer.index("red") < answer.index("blue")):
                raise RuntimeError(f"Vision smoke test failed: {vision}")
            print(json.dumps({"vision_smoke": vision}, ensure_ascii=False), flush=True)
            print("BASALT_SMOKE_PASS", flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("runtime", "model", "prepare", "serve", "smoke"))
    parser.add_argument("--pack", choices=sorted(BASALT_PACKS), default=DEFAULT_PACK,
                        help="Which Basalt model pack to prepare or serve (default: %(default)s).")
    parser.add_argument("--context", type=int, default=32768)
    parser.add_argument("--gpu", type=int, default=0)
    parser.add_argument("--startup-timeout", type=float, default=900)
    args = parser.parse_args()
    # The model's answers contain non-cp932 characters; never fail a run while printing them.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.platform != "win32":
        raise RuntimeError("This pinned Basalt runtime distribution is Windows x64.")
    load_storage_environment()
    runtime = runtime_path(resolve_managed_runtime_root(None, create=True).path)
    pack = BASALT_PACKS[args.pack]
    model = configured_basalt_model_path(pack, create=True)
    if args.action in {"runtime", "prepare"}:
        prepare_runtime(runtime)
    if args.action in {"model", "prepare"}:
        prepare_model(model, pack)
    if args.action == "serve":
        serve(runtime, model, pack, args.context, args.gpu)
    elif args.action == "smoke":
        smoke(runtime, model, pack, args.context, args.gpu, args.startup_timeout)

if __name__ == "__main__":
    main()
