"""Assistant package with compatibility-preserving lazy public exports.

The concrete assistant modes pull in the LLM, memory, and optional audio
subsystems.  Importing the package itself should not eagerly initialize every
mode when a caller only needs a lower-level assistant helper.  Keep the
historic ``from src.assistant import ...`` API through PEP 562 attribute
resolution while leaving direct submodule imports unchanged.
"""

from __future__ import annotations

__all__ = [
    "BaseAssistant",
    # edition:personal begin voice
    "VoiceHandler",
    # edition:personal end voice
    "ResponseHandler",
    "TerminalMode",
    # edition:personal begin voice
    "VoiceChatMode",
    # edition:personal end voice
]


def __getattr__(name: str):
    """Resolve historic package exports on first access and cache them."""

    # import は静的に書く。配布物の import 閉包の検査が追えるようにするため。
    if name == "BaseAssistant":
        from .base import BaseAssistant as value
    # edition:personal begin voice
    elif name == "VoiceHandler":
        from .voice_handler import VoiceHandler as value
    # edition:personal end voice
    elif name == "ResponseHandler":
        from .response_handler import ResponseHandler as value
    elif name == "TerminalMode":
        from .modes.terminal_mode import TerminalMode as value
    # edition:personal begin voice
    elif name == "VoiceChatMode":
        from .modes.voice_chat_mode import VoiceChatMode as value
    # edition:personal end voice
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """Expose lazy compatibility names to introspection without importing."""

    return sorted(set(globals()) | set(__all__))
