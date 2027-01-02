"""CLI と使用量を返さない経路で共用するテキスト量の見積もり。"""
from math import ceil


def text_size(text: str) -> tuple[int, int]:
    """Portable estimate for mixed Japanese and JSON. Provider usage is recorded separately."""
    ascii_chars = len(text.encode("ascii", "ignore"))
    return len(text.encode("utf-8", "replace")), ceil(ascii_chars / 3 + (len(text) - ascii_chars) / 1.2)
