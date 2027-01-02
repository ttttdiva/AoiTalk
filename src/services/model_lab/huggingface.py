"""Hugging Face の GGUF 一覧取得・VRAM 適合選定・ダウンロード・登録。"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from src.runtime_paths import HOME_ROOT

from .runtime import GIB, VRAM_OVERHEAD_GB, LabRuntimeError

logger = logging.getLogger(__name__)

_REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
_SPLIT_RE = re.compile(r"^(.+)-(\d{5})-of-(\d{5})\.gguf$", re.IGNORECASE)
_QUANT_RE = re.compile(
    r"(?:^|[-_.])((?:IQ\d+_[A-Z0-9]+|Q\d+_[A-Z0-9_]+|BF16|F16|F32|FP16|FP32|MXFP4|NVFP4))(?=[-_.]|$)",
    re.IGNORECASE,
)
_HF_HOSTS = {"huggingface.co", "www.huggingface.co", "hf.co", "www.hf.co"}
_PREFERRED_QUANTS = (
    "Q8_0",
    "Q6_K_L",
    "Q6_K",
    "Q5_K_M",
    "Q5_K_S",
    "Q4_K_M",
    "Q4_K_S",
    "Q4_K_L",
    "IQ4_NL",
    "IQ4_XS",
    "Q4_0",
    "Q4_1",
    "Q3_K_L",
    "Q3_K_M",
    "Q3_K_S",
    "IQ3_M",
    "IQ3_XS",
    "Q2_K_L",
    "Q2_K",
    "IQ2_M",
    "IQ2_XS",
    "IQ2_XXS",
    "BF16",
    "F16",
    "FP16",
)


def parse_hf_repo_id(raw: str) -> str | None:
    """Hugging Face URL または owner/repo から repo_id を取り出す。"""
    text = str(raw or "").strip()
    if not text:
        return None
    if text.startswith(("http://", "https://")):
        parsed = urlparse(text)
        if (parsed.hostname or "").lower() not in _HF_HOSTS:
            return None
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 2:
            return None
        candidate = f"{parts[0]}/{parts[1]}"
    else:
        parts = [part for part in text.strip("/").split("/") if part]
        if len(parts) >= 2 and parts[0].lower() in _HF_HOSTS:
            parts = parts[1:]
        if len(parts) < 2:
            return None
        candidate = f"{parts[0]}/{parts[1]}"
    if _REPO_ID_RE.fullmatch(candidate):
        return candidate
    return None


def extract_quant(filename: str) -> str | None:
    stem = Path(filename).stem
    match = _SPLIT_RE.fullmatch(Path(filename).name)
    if match:
        stem = match.group(1)
    found = _QUANT_RE.findall(stem)
    return found[-1].upper() if found else None


def _quant_score(quant: str | None) -> int:
    if not quant:
        return -1
    upper = quant.upper()
    try:
        return len(_PREFERRED_QUANTS) - _PREFERRED_QUANTS.index(upper)
    except ValueError:
        return 0


def _pick_recommended(
    entries: list[dict[str, Any]],
    free_vram_gb: float | None,
) -> str | None:
    if not entries:
        return None
    if free_vram_gb is not None:
        fitting = [item for item in entries if item.get("fits_vram")]
        if fitting:
            best = max(
                fitting,
                key=lambda item: (
                    float(item.get("required_vram_gb") or 0.0),
                    _quant_score(item.get("quant")),
                ),
            )
            return best["filename"]
    # 空きVRAMが不明、またはどれも収まらない場合は Q4_K_M を優先し、無ければ最小サイズを選ぶ。
    q4 = [item for item in entries if (item.get("quant") or "").upper() == "Q4_K_M"]
    if q4 and free_vram_gb is None:
        return q4[0]["filename"]
    smallest = min(entries, key=lambda item: int(item.get("size_bytes") or 0))
    return smallest["filename"]


def _is_mmproj(filename: str) -> bool:
    return "mmproj" in Path(filename).name.lower()


def list_gguf_files(
    repo: str,
    *,
    free_vram_gb: float | None = None,
    api: Any = None,
) -> dict[str, Any]:
    """リポジトリ内の GGUF ファイル一覧を取得し、空きVRAMに載る量子化を推薦する。"""
    repo_id = parse_hf_repo_id(repo)
    if not repo_id:
        raise LabRuntimeError("Hugging Face の URL または owner/repo 形式で入力してください")

    if api is None:
        from huggingface_hub import HfApi

        api = HfApi()

    try:
        info = api.model_info(repo_id, files_metadata=True)
    except Exception as exc:
        raise LabRuntimeError(f"Hugging Face からモデル情報を取得できませんでした: {exc}") from exc

    siblings = getattr(info, "siblings", None) or []
    groups: dict[str, dict[str, Any]] = {}
    for sibling in siblings:
        filename = str(getattr(sibling, "rfilename", "") or "")
        if not filename.lower().endswith(".gguf") or _is_mmproj(filename):
            continue
        size = int(getattr(sibling, "size", None) or 0)
        name = Path(filename).name
        match = _SPLIT_RE.fullmatch(name)
        if match:
            parent = str(Path(filename).parent).replace("\\", "/")
            prefix = f"{parent}/{match.group(1)}" if parent and parent != "." else match.group(1)
            group_key = f"split:{prefix}"
            shard_index = int(match.group(2))
            entry = groups.setdefault(
                group_key,
                {
                    "filename": filename,
                    "first_shard": shard_index,
                    "files": [],
                    "size_bytes": 0,
                    "quant": extract_quant(name),
                },
            )
            entry["files"].append(filename)
            entry["size_bytes"] += size
            if shard_index < entry["first_shard"]:
                entry["first_shard"] = shard_index
                entry["filename"] = filename
        else:
            groups[f"single:{filename}"] = {
                "filename": filename,
                "first_shard": 1,
                "files": [filename],
                "size_bytes": size,
                "quant": extract_quant(name),
            }

    if not groups:
        raise LabRuntimeError(f"{repo_id} に GGUF ファイルが見つかりませんでした")

    items: list[dict[str, Any]] = []
    for entry in groups.values():
        files = sorted(entry["files"])
        size_bytes = int(entry["size_bytes"])
        required_vram_gb = (
            round(size_bytes / GIB + VRAM_OVERHEAD_GB, 2) if size_bytes > 0 else None
        )
        fits_vram = (
            (required_vram_gb <= free_vram_gb)
            if (free_vram_gb is not None and required_vram_gb is not None)
            else None
        )
        items.append({
            "filename": entry["filename"],
            "label": Path(entry["filename"]).stem,
            "files": files,
            "quant": entry["quant"],
            "size_bytes": size_bytes,
            "required_vram_gb": required_vram_gb,
            "fits_vram": fits_vram,
        })

    items.sort(
        key=lambda item: (
            0 if item["fits_vram"] is True else 1 if item["fits_vram"] is None else 2,
            -(item["required_vram_gb"] or 0.0),
            item["filename"],
        )
    )
    recommended = _pick_recommended(items, free_vram_gb)
    return {
        "repo_id": repo_id,
        "free_vram_gb": free_vram_gb,
        "recommended_filename": recommended,
        "files": items,
    }


def _repo_dir_name(repo_id: str) -> str:
    _, _, name = repo_id.partition("/")
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name or repo_id).strip("-.")
    return cleaned or "hf-model"


def registered_models_path(root: Path | None = None) -> Path:
    base = root.parent if root is not None else HOME_ROOT / "data/model_lab"
    return base / "registered_models.json"


def load_registered_models(root: Path | None = None) -> list[dict[str, Any]]:
    path = registered_models_path(root)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        logger.warning("model lab registered_models.json is unreadable", exc_info=True)
        return []


def register_downloaded_model(
    model_path: Path,
    *,
    repo_id: str,
    required_vram_gb: float | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """ダウンロード済み GGUF をモデルラボの登録済み一覧に保存する。"""
    target = registered_models_path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    normalized = os.path.normcase(os.path.normpath(str(model_path.resolve(strict=False))))
    rows = [
        item for item in load_registered_models(root)
        if os.path.normcase(os.path.normpath(str(Path(str(item.get("model_path") or "")).resolve(strict=False))))
        != normalized
    ]
    entry = {
        "label": model_path.stem,
        "model_path": str(model_path),
        "repo_id": repo_id,
        "context_size": None,
        "gpu_layers": None,
        "runtime_profile_id": None,
        "required_vram_gb": required_vram_gb,
        "last_run_id": None,
    }
    rows.insert(0, entry)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, target)
    return entry


def download_gguf(
    repo_id: str,
    files: list[str],
    *,
    config: Any,
    cancel: threading.Event | None = None,
    progress: Callable[[str, str], None] = lambda stage, detail: None,
    downloader: Callable[..., str] | None = None,
) -> Path:
    """現在の llama.cpp モデル保存先へ GGUF（分割含む）をダウンロードする。"""
    from src.services.local_llm_paths import resolve_llama_cpp_model_root

    validated_repo = parse_hf_repo_id(repo_id)
    if not validated_repo:
        raise LabRuntimeError("不正な Hugging Face リポジトリです")
    clean_files = [str(item).strip() for item in files if str(item).strip().lower().endswith(".gguf")]
    if not clean_files:
        raise LabRuntimeError("ダウンロードする GGUF ファイルが指定されていません")

    resolved_root = resolve_llama_cpp_model_root(config, create=True)
    target_dir = resolved_root.path / _repo_dir_name(validated_repo)
    target_dir.mkdir(parents=True, exist_ok=True)

    if downloader is None:
        from huggingface_hub import hf_hub_download

        downloader = hf_hub_download

    downloaded_paths: list[Path] = []
    total = len(clean_files)
    for index, filename in enumerate(clean_files, 1):
        if cancel is not None and cancel.is_set():
            from .conversation import RunCancelled

            raise RunCancelled()
        label = Path(filename).name
        progress(
            "downloading",
            f"{label} ({index}/{total})" if total > 1 else label,
        )
        local_path = downloader(
            repo_id=validated_repo,
            filename=filename,
            local_dir=str(target_dir),
        )
        downloaded_paths.append(Path(local_path))

    return downloaded_paths[0]
