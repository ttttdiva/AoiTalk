"""
Assistant modes for AoiTalk Voice Assistant Framework
"""

from .terminal_mode import TerminalMode
# edition:personal begin voice
from .voice_chat_mode import VoiceChatMode
# edition:personal end voice

__all__ = ['TerminalMode', 'VoiceChatMode']