"""
Text-to-Speech package

This module provides TTS functionality.
Feature Flag: FEATURE_TTS_OUTPUT controls whether these components are loaded.

The VOICEVOX client packages are optional and belong to one engine only
(``engines/voicevox_engine.py`` fails explicitly when that engine is selected
without them).  Their absence is therefore not a package-level condition: probing
for them here logged a warning in every process that imported ``src.tts`` although
the other engines (Irodori, Gemini, ...) work without them.
"""

from importlib import import_module
import logging

from src.features import Features

__all__ = ["TTSManager"]

_LAZY_IMPORTS = {
    "TTSManager": (".manager", "TTSManager"),
}
_TTS_OUTPUT_ENABLED = Features.tts_output()


def __getattr__(name: str):
    if name not in _LAZY_IMPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if not _TTS_OUTPUT_ENABLED:
        return None

    module_name, attr_name = _LAZY_IMPORTS[name]
    try:
        module = import_module(module_name, __name__)
        value = getattr(module, attr_name)
    except ImportError as exc:
        logger.warning("Optional TTS dependencies are unavailable: %s", exc)
        return None
    globals()[name] = value
    return value


logger = logging.getLogger(__name__)
