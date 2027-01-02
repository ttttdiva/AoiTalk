"""Version routing for the incompatible v5 Irodori checkpoint format."""
from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any


def is_v5_checkpoint(source: str) -> bool:
    """Recognize official v5 repos and custom v5 safetensors by their prefix encoder."""
    if "irodori-tts-v5" in source.casefold().replace("\\", "/"):
        return True
    path = Path(source)
    if not path.is_file() or path.suffix.lower() != ".safetensors":
        return False
    try:
        with path.open("rb") as stream:
            size = struct.unpack("<Q", stream.read(8))[0]
            if not 0 < size <= 64 * 1024 * 1024:
                return False
            metadata = json.loads(stream.read(size)).get("__metadata__", {})
        cfg = json.loads(metadata.get("config_json", "{}"))
        return isinstance(cfg, dict) and "prefix_dim" in cfg
    except (OSError, ValueError, TypeError, struct.error):
        return False


def v5_conditions(*, caption: str | None, voice_caption: str | None,
                  style_caption: str | None, has_reference: bool) -> dict[str, Any]:
    """Map v4 delivery captions to style while keeping voice and reference exclusive."""
    voice = (voice_caption or "").strip() or None
    style = (style_caption if style_caption is not None else caption or "").strip() or None
    if voice and has_reference:
        raise ValueError("Irodori v5: voice_caption and reference audio are mutually exclusive")
    return {"voice_caption": voice, "style_caption": style}
