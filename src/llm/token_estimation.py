"""Text-token estimates, separate from provider-measured usage and hard billing bounds."""
from __future__ import annotations

from math import ceil


def model_token_count(text: str, model: str | None) -> int | None:
    """Use the installed tokenizer only when it recognizes the actual model."""
    try:
        import tiktoken
        return len(tiktoken.encoding_for_model(model or "").encode(text, disallowed_special=()))
    except Exception:
        return None


def portable_token_estimate(text: str, *, model: str | None = None) -> int:
    """Conservative text estimate for routing, not a proof of a monetary ceiling.

    Use the larger common encoding for an unknown model, with framing headroom.
    Byte count remains the fail-safe if neither tokenizer is available.
    """
    if not text:
        return 0
    size = len(text.encode("utf-8"))
    count = model_token_count(text, model)
    if count is None:
        try:
            import tiktoken
            counts = []
            for name in ("o200k_base", "cl100k_base"):
                try:
                    counts.append(len(tiktoken.get_encoding(name).encode(text, disallowed_special=())))
                except Exception:
                    continue
            if not counts:
                return size
            count = max(counts)
        except Exception:
            return size
    return min(size, max(ceil(count * 1.5), ceil(size / 3)))
