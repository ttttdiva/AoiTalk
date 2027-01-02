"""
キーワード検出器実装
"""

from ....features import Features

__all__ = []

# edition:personal begin media
if Features.entertainment():
    from .spotify_detector import SpotifyLLMKeywordDetector

    __all__.append("SpotifyLLMKeywordDetector")
# edition:personal end media
