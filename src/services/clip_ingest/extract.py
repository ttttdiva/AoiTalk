"""Deterministic (code-only) extraction for ClipIngest v5 (spec 4.2-1)."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ...utils.url_text import extract_urls
from .contract import (
    key_hash,
    normalize_newlines,
    normalize_prompt,
    normalize_url,
    safe_source_url,
    strip_field_label,
)

logger = logging.getLogger(__name__)

_LORA = re.compile(r"<lora:([^:>]+)(?::([^>]*))?>", re.I)
_METADATA_MIME = {"image/png", "image/jpeg", "image/webp"}
PREVIEW_LIMIT = 4
URL_BODY_LIMIT = 8_000
TEXT_UPLOAD_MAX_BYTES = 512 * 1024
TEXT_UPLOAD_SUFFIXES = {".md", ".markdown", ".txt", ".log", ".rst", ".prompt"}
_CODE_UPLOAD_SUFFIXES = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".yaml", ".yml", ".toml",
    ".sh", ".ps1", ".sql", ".css", ".html", ".xml", ".rs", ".go", ".c",
    ".cpp", ".h", ".hpp", ".java", ".rb", ".ini", ".cfg", ".conf",
}
TEXT_UPLOAD_MIMES = {"text/plain", "text/markdown", "text/x-markdown", "text/x-rst"}
_CODE_UPLOAD_MIMES = {
    "application/json", "application/x-yaml", "text/yaml", "application/toml",
    "text/html", "text/css", "text/javascript", "application/javascript",
    "text/x-python", "application/xml", "text/xml",
}
_TOOL_NAMES = {
    "AUTOMATIC1111": "A1111",
    # edition:personal begin media
    "ComfyUI": "ComfyUI",
    # edition:personal end media
    "NovelAI": "NovelAI",
    "Fooocus": "Fooocus",
    "InvokeAI": "InvokeAI",
}


@dataclass
class Extraction:
    source: str
    urls: list[str] = field(default_factory=list)
    uploads: list[dict[str, Any]] = field(default_factory=list)
    keys: set[tuple[str, str]] = field(default_factory=set)
    previews: list[dict[str, Any]] = field(default_factory=list)

    def upload(self, upload_id: str) -> dict[str, Any] | None:
        return next((item for item in self.uploads if item["upload_id"] == str(upload_id)), None)


def source_urls(source: str) -> list[str]:
    """Input URLs in order, normalized; credential-bearing URLs are dropped."""

    result: list[str] = []
    for raw in extract_urls(normalize_newlines(source)):
        try:
            url = safe_source_url(raw)
        except ValueError:
            continue
        if url not in result:
            result.append(url)
    return result


def _text(value: Any) -> str:
    return str(value or "").strip()


def normalize_generation_metadata(info: Any) -> dict[str, Any]:
    """Map an ``sd_parsers.PromptInfo`` to a small JSON-safe dict."""

    if info is None:
        return {}
    try:
        generator = getattr(getattr(info, "generator", None), "value", "") or ""
        prompt = _text(info.full_prompt)
        negative = _text(info.full_negative_prompt)
        models = [getattr(model, "name", "") for model in (info.models or []) if getattr(model, "name", "")]
        samplers = list(getattr(info, "samplers", []) or [])
        sampler = samplers[0] if samplers else None
        params: dict[str, Any] = {}
        if sampler is not None:
            if getattr(sampler, "name", ""):
                params["sampler"] = str(sampler.name)
            for key, value in (getattr(sampler, "parameters", {}) or {}).items():
                if isinstance(value, (str, int, float)) and str(key):
                    params[str(key)] = value
        metadata = getattr(info, "metadata", {}) or {}
        for key in ("size", "Size", "width", "height"):
            value = metadata.get(key) if isinstance(metadata, dict) else None
            if isinstance(value, (str, int, float)):
                params[key.lower()] = value
    except Exception:  # noqa: BLE001 - metadata extraction is best effort
        return {}
    loras = list(dict.fromkeys(match.group(1).strip() for match in _LORA.finditer(prompt) if match.group(1).strip()))
    if not prompt and not models:
        return {}
    result: dict[str, Any] = {"tool": _TOOL_NAMES.get(str(generator), "")}
    if prompt:
        result["prompt"] = prompt
    if negative:
        result["negative"] = negative
    if models:
        result["model"] = models[0]
    if params:
        result["params"] = json.loads(json.dumps(params, ensure_ascii=False, default=str))
    if loras:
        result["loras"] = loras
    return result


def image_metadata(path: Path, mime_type: str) -> tuple[int | None, int | None, dict[str, Any]]:
    """Pillow dimensions and sd-parsers generation metadata. Failures are ignored."""

    if not str(mime_type or "").startswith("image/"):
        return None, None, {}
    try:
        from PIL import Image

        with Image.open(path) as image:
            width, height = image.size
            metadata: dict[str, Any] = {}
            # edition:personal begin media
            if mime_type in _METADATA_MIME:
                try:
                    from sd_parsers import ParserManager

                    metadata = normalize_generation_metadata(ParserManager().parse(image))
                except Exception:  # noqa: BLE001
                    metadata = {}
            # edition:personal end media
        return int(width), int(height), metadata
    except Exception:  # noqa: BLE001
        return None, None, {}


def video_duration_ms(path: Path) -> int | None:
    executable = shutil.which("ffprobe")
    if not executable:
        return None
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(
            [executable, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
            capture_output=True,
            timeout=10,
            check=False,
            **kwargs,
        )
        duration = float(json.loads(completed.stdout or b"{}").get("format", {}).get("duration"))
    except Exception:  # noqa: BLE001
        return None
    return int(duration * 1000) if duration > 0 else None


_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")


def decode_text_bytes(raw: bytes) -> str | None:
    """Decode text bytes (UTF-16 with BOM, UTF-8 with/without BOM, or CP932).

    Returns ``None`` for empty or binary payloads (NUL bytes without a UTF-16 BOM).
    """

    if not raw:
        return None
    if raw.startswith(_UTF16_BOMS):
        if raw.startswith(b"\xff\xfe\x00\x00"):
            return None
        try:
            decoded = raw.decode("utf-16")
        except UnicodeDecodeError:
            return None
        if "\x00" in decoded:
            return None
        return normalize_newlines(decoded)
    if b"\x00" in raw:
        return None
    for encoding in ("utf-8-sig", "cp932"):
        try:
            return normalize_newlines(raw.decode(encoding))
        except UnicodeDecodeError:
            continue
    return normalize_newlines(raw.decode("utf-8", errors="replace"))


def _classify_upload_text_type(file_name: str, mime_type: str) -> tuple[bool, bool]:
    suffix = Path(file_name or "").suffix.lower()
    base_mime = str(mime_type or "").split(";")[0].strip().lower()
    is_code = suffix in _CODE_UPLOAD_SUFFIXES or base_mime in _CODE_UPLOAD_MIMES
    is_text = (
        suffix in TEXT_UPLOAD_SUFFIXES
        or base_mime in TEXT_UPLOAD_MIMES
        or base_mime.startswith("text/")
    )
    return is_text, is_code


def is_text_upload(file_name: str, mime_type: str) -> bool:
    """Return True when filename suffix or MIME indicates a text/Markdown/code file."""

    is_text, is_code = _classify_upload_text_type(file_name, mime_type)
    return is_text or is_code


def extract_upload_text_with_reason(
    path: Path, file_name: str, mime_type: str
) -> tuple[tuple[str, str] | None, str | None]:
    """Decode an attached text/Markdown/code file, returning ``((text, kind), skip_reason)``."""

    suffix = Path(file_name or "").suffix.lower()
    is_text, is_code = _classify_upload_text_type(file_name, mime_type)
    if not is_code and not is_text:
        return None, None
    try:
        size = path.stat().st_size
        if size <= 0:
            return None, None
        if size > TEXT_UPLOAD_MAX_BYTES:
            return None, "too_large"
        raw = path.read_bytes()
    except OSError:
        return None, "unreadable"
    text = decode_text_bytes(raw)
    if text is None:
        return None, "unreadable"
    if not text.strip():
        return None, None
    if is_code:
        kind = "code"
    elif suffix == ".prompt" or text_prompt_candidates(text):
        kind = "prompt"
    else:
        kind = "quote"
    return (text, kind), None


def media_kind(mime_type: str) -> str:
    mime = str(mime_type or "").lower()
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("video/"):
        return "video"
    return "file"


def upload_info(upload: Any, *, source: str = "clip_ingest", probe_video: bool = True) -> dict[str, Any]:
    path = Path(upload.payload_path)
    mime = str(getattr(upload, "mime_type", "") or "")
    width, height, metadata = image_metadata(path, mime)
    duration = video_duration_ms(path) if probe_video and mime.startswith("video/") else None
    sha = str(getattr(upload, "sha256", "") or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        sha = digest.hexdigest()
    file_name = str(getattr(upload, "file_name", "") or "file")
    kind = media_kind(mime)
    info: dict[str, Any] = {
        "upload_id": str(upload.upload_id),
        "file_name": file_name,
        "mime_type": mime,
        "size_bytes": getattr(upload, "size_bytes", None),
        "sha256": sha,
        "media_kind": kind,
        "is_image": bool(getattr(upload, "is_image", mime.startswith("image/"))),
        "width": width,
        "height": height,
        "duration_ms": duration,
        "generation_metadata": metadata,
        "source": source,
    }
    if kind == "file":
        extracted, skip_reason = extract_upload_text_with_reason(path, file_name, mime)
        if extracted is not None:
            info["text_content"], info["text_kind"] = extracted
        elif skip_reason is not None:
            info["text_extract_skip_reason"] = skip_reason
    return info


def preview_candidates(fetch_results: Iterable[Any]) -> list[dict[str, Any]]:
    """Page card images and images the fetch listed itself only (max 4)."""

    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for fetched in fetch_results:
        if not getattr(fetched, "success", False):
            continue
        for image in getattr(fetched, "preview_images", None) or []:
            if not isinstance(image, dict):
                continue
            try:
                url = normalize_url(str(image.get("url") or ""))
            except ValueError:
                continue
            if url in seen or len(result) >= PREVIEW_LIMIT:
                continue
            seen.add(url)
            metadata = image.get("metadata") if isinstance(image.get("metadata"), dict) else {}
            result.append(
                {
                    "id": f"preview:{len(result)}",
                    "url": url,
                    "kind": str(image.get("kind") or ""),
                    "metadata": metadata,
                }
            )
    return result


def preview_generation_metadata(candidate: dict[str, Any]) -> dict[str, Any]:
    """Civitai image ``meta`` mapped to the upload metadata shape."""

    meta = candidate.get("metadata") if isinstance(candidate.get("metadata"), dict) else {}
    prompt = _text(meta.get("prompt"))
    if not prompt:
        return {}
    result: dict[str, Any] = {"tool": "", "prompt": prompt}
    if _text(meta.get("negativePrompt")):
        result["negative"] = _text(meta["negativePrompt"])
    if _text(meta.get("Model")):
        result["model"] = _text(meta["Model"])
    params = {
        key: meta[key]
        for key in ("sampler", "steps", "cfgScale", "seed", "Size")
        if isinstance(meta.get(key), (str, int, float))
    }
    if params:
        result["params"] = params
    loras = list(dict.fromkeys(match.group(1).strip() for match in _LORA.finditer(prompt)))
    if loras:
        result["loras"] = loras
    return result


def generation_keys(metadata: dict[str, Any]) -> set[tuple[str, str]]:
    prompt = _text(metadata.get("prompt"))
    return {("prompt", key_hash(normalize_prompt(prompt)))} if prompt else set()


_PROMPT_LABEL_LINE = re.compile(r"^[ \t]*(?:prompt|プロンプト)[ \t]*[:：]", re.I)
_NEGATIVE_LINE = re.compile(r"^[ \t]*(?:negative[ \t]*prompt|ネガティブ(?:[ \t]*プロンプト)?)[ \t]*[:：]", re.I)
# Lines that end a prompt block (A1111 "parameters" layout and common labels).
_BLOCK_END_LINE = re.compile(
    r"^[ \t]*(?:negative[ \t]*prompt|ネガティブ|parameters?|パラメータ|steps|sampler|cfg[ \t]*scale|seed|size|model|モデル)[ \t]*[:：]",
    re.I,
)


def _scan_prompt_blocks(source: str) -> list[tuple[str, int, int]]:
    """Scan prompt blocks returning ``(positive_prompt_text, start_line_1based, end_line_with_negative_1based)``."""

    lines = normalize_newlines(source).split("\n")
    found: list[tuple[str, int, int]] = []
    for index, line in enumerate(lines):
        if _PROMPT_LABEL_LINE.match(line):
            pos_end = index
            for offset, following in enumerate(lines[index + 1 :], start=index + 1):
                if _BLOCK_END_LINE.match(following):
                    break
                pos_end = offset
            positive = "\n".join([strip_field_label(line), *lines[index + 1 : pos_end + 1]]).strip()
            if not positive:
                continue
            span_end = pos_end
            # Include an immediately following Negative prompt block so prompt originals stay complete.
            if span_end + 1 < len(lines) and _NEGATIVE_LINE.match(lines[span_end + 1]):
                neg_end = span_end + 1
                for offset, following in enumerate(lines[neg_end + 1 :], start=neg_end + 1):
                    if not following.strip() or _PROMPT_LABEL_LINE.match(following) or _BLOCK_END_LINE.match(following):
                        break
                    neg_end = offset
                span_end = neg_end
            while span_end > index and not lines[span_end].strip():
                span_end -= 1
            found.append((positive, index + 1, span_end + 1))
        elif _NEGATIVE_LINE.match(line):
            start = index
            has_prompt_label = False
            for rev_idx in range(index - 1, -1, -1):
                previous = lines[rev_idx]
                if _PROMPT_LABEL_LINE.match(previous):
                    has_prompt_label = True
                    break
                if not previous.strip() or _BLOCK_END_LINE.match(previous):
                    break
                start = rev_idx
            if not has_prompt_label and start < index:
                positive = "\n".join(lines[start:index]).strip()
                if not positive:
                    continue
                span_end = index
                for offset, following in enumerate(lines[index + 1 :], start=index + 1):
                    if not following.strip() or _PROMPT_LABEL_LINE.match(following) or _BLOCK_END_LINE.match(following):
                        break
                    span_end = offset
                found.append((positive, start + 1, span_end + 1))
    return found


def text_prompt_candidates(source: str) -> list[str]:
    """Prompts written in the input text (same rules as the Mobile local path).

    * A ``Prompt:`` / ``プロンプト:`` labelled line starts a block that runs
      until a negative / parameter label line.
    * A1111 ``parameters`` text without a label: the contiguous lines right
      above ``Negative prompt:`` (up to a blank line) are the prompt.
    """

    return list(dict.fromkeys(positive for positive, _start, _end in _scan_prompt_blocks(source) if positive))


def text_prompt_spans(source: str) -> list[tuple[int, int]]:
    """Return 1-based ``(start_line, end_line)`` spans for prompt blocks in ``source``."""

    deduped: list[tuple[int, int]] = []
    for _positive, start_line, end_line in _scan_prompt_blocks(source):
        if any(existing[0] <= start_line and end_line <= existing[1] for existing in deduped):
            continue
        deduped.append((start_line, end_line))
    return deduped


def prompt_key(value: str) -> tuple[str, str] | None:
    normalized = normalize_prompt(value)
    return ("prompt", key_hash(normalized)) if normalized else None


def normalize_plain_text(value: str) -> str:
    """Normalize plain text clips for exact duplicate detection."""

    collapsed = normalize_newlines(value).strip()
    if not re.sub(r"[\W_]+", "", collapsed):
        return ""
    return collapsed


def plain_text_key(value: str) -> tuple[str, str] | None:
    normalized = normalize_plain_text(value)
    return ("text", key_hash(normalized)) if normalized else None


def extract(
    source: str, uploads: Iterable[Any] = (), fetch_results: Iterable[Any] = (), *, probe_video: bool = True
) -> Extraction:
    text = normalize_newlines(source)
    fetched = list(fetch_results)
    result = Extraction(source=text, urls=source_urls(text))
    result.keys.update(("url", key_hash(url)) for url in result.urls)
    result.keys.update(key for key in map(prompt_key, text_prompt_candidates(text)) if key)
    for item in fetched:
        if getattr(item, "success", False):
            for raw in (getattr(item, "final_url", ""), getattr(item, "requested_url", "")):
                try:
                    result.keys.add(("url", key_hash(safe_source_url(raw))))
                except ValueError:
                    continue
    for upload in uploads:
        info = upload_info(upload, probe_video=probe_video)
        result.uploads.append(info)
        result.keys.add(("sha256", info["sha256"]))
        result.keys.update(generation_keys(info["generation_metadata"]))
        if info.get("text_content"):
            result.keys.update(key for key in map(prompt_key, text_prompt_candidates(info["text_content"])) if key)
    if not result.urls and not result.uploads and not result.keys:
        text_key = plain_text_key(text)
        if text_key is not None:
            result.keys.add(text_key)
    result.previews = preview_candidates(fetched)
    return result
