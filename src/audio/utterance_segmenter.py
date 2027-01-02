"""Semantic utterance segmentation for streaming LLM text → TTS."""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass


_CJK_SENTENCE_END_RE = re.compile(r"[。．！？!?]+")
_EN_SENTENCE_END_RE = re.compile(r"(?<=[^\d])\.(?=\s|$)")
_MAX_BUFFER_CHARS = 4096
_MAX_UNCLOSED_TAG_CHARS = _MAX_BUFFER_CHARS
_TAG_CLOSERS = {"<": ">", "[": "]"}
# Drama-3-Japanese-v2 scoped tags require matching closing tags; never split
# inside an open or closed scoped tag span.
_SCOPED_TAG_NAMES = frozenset(
    {"soft", "whisper", "slow", "fast", "forceful", "emphasis", "stress"}
)
_SCOPED_OPEN_RE = re.compile(r"^<([a-zA-Z]+)>$")
_SCOPED_CLOSE_RE = re.compile(r"^</([a-zA-Z]+)>$")


@dataclass(frozen=True)
class Utterance:
    id: str
    text: str


@dataclass(frozen=True)
class _TagAnalysis:
    spans: list[tuple[int, int]]
    span_kinds: list[tuple[int, int, str]]
    unclosed_start: int | None
    has_body_text: bool


class UtteranceSegmenter:
    """Buffer text deltas and emit speakable utterance segments."""

    def __init__(
        self,
        *,
        max_chars: int = 180,
        max_wait_ms: int = 450,
        tag_aware: bool = False,
    ) -> None:
        self.max_chars = max(1, int(max_chars))
        self.max_wait_ms = max(50, int(max_wait_ms))
        # Keep the legacy path unchanged for engines that do not have inline
        # controls.  Drama3 opts into this mode so incremental ``<...>``,
        # ``[...]`` and scoped ``<whisper>...</whisper>`` spans remain atomic.
        self._tag_aware = bool(tag_aware)
        self._buffer = ""
        self._last_push_at: float | None = None
        self._generation_token = 0

    def reset(self) -> None:
        self._buffer = ""
        self._last_push_at = None
        self._generation_token += 1

    def set_tag_aware(self, enabled: bool) -> None:
        """Enable or disable inline-tag aware segmentation for future pushes."""

        self._tag_aware = bool(enabled)

    @property
    def tag_aware(self) -> bool:
        return self._tag_aware

    def push(self, delta: str, now: float | None = None) -> list[Utterance]:
        if not delta:
            return []
        current_now = now if now is not None else time.monotonic()
        utterances: list[Utterance] = []
        if (
            self._buffer.strip()
            and self._last_push_at is not None
            and (current_now - self._last_push_at) * 1000.0 >= self.max_wait_ms
        ):
            # A timeout is not the response's final flush.  Keep an incomplete
            # inline or scoped tag buffered until its closing delimiter arrives.
            utterances.extend(self._drain(force=True, now=current_now, final=False))
        if not self._tag_aware and len(self._buffer) + len(delta) > _MAX_BUFFER_CHARS:
            self._buffer = self._buffer[-_MAX_BUFFER_CHARS // 2 :]
        self._buffer += delta
        self._last_push_at = current_now
        utterances.extend(self._drain(force=False, now=current_now, final=False))
        return utterances

    def flush(self, *, final: bool = True) -> list[Utterance]:
        """Drain buffered text.

        ``final=False`` is used by the max-wait timer.  It emits any complete
        prefix but leaves a trailing incomplete inline/scoped tag buffered.
        The default final flush emits that trailing text as-is so
        response_done, cancellation and shutdown cannot lose text or stall
        forever.
        """

        return self._drain(force=True, now=time.monotonic(), final=final)

    def pending_chars(self) -> int:
        return len(self._buffer)

    def has_unclosed_tag(self) -> bool:
        """Return whether the buffered suffix is an incomplete inline/scoped tag."""

        if not self._tag_aware or not self._buffer:
            return False
        return self._analyze_tags().unclosed_start is not None

    def has_only_tags(self) -> bool:
        """Return whether the pending buffer contains tags but no body text."""

        return self._buffer_is_tag_only()

    def _drain(self, *, force: bool, now: float, final: bool) -> list[Utterance]:
        utterances: list[Utterance] = []
        while self._buffer:
            # A leading control tag has no speech on its own.  Keep a tag-only
            # delta attached to the body that follows it, even when a timer or
            # max_chars threshold fires in between the two deltas.  Final
            # flush intentionally falls through and emits it unchanged.
            if self._tag_aware and self._buffer_is_tag_only() and not final:
                break
            emitted = self._try_emit_sentence_boundary()
            if emitted is not None:
                utterances.append(emitted)
                continue
            if len(self._buffer) >= self.max_chars:
                end = self._safe_chunk_end(self.max_chars)
                if end is None:
                    # A tag starts before the normal cut and is still open.
                    # Keep it intact while reasonably bounded.  Once the guard
                    # is reached, emit the retained text as a fallback rather
                    # than silently dropping it or spinning forever.
                    if (
                        self._tag_aware
                        and self._has_unclosed_tag()
                        and len(self._buffer) < _MAX_UNCLOSED_TAG_CHARS
                    ):
                        break
                    end = len(self._buffer)
                leading_tags_end = self._leading_tags_end()
                if (
                    leading_tags_end is not None
                    and end <= leading_tags_end
                    and self._buffer[leading_tags_end:].strip()
                ):
                    # Do not turn a long tag into a standalone utterance once
                    # its body is available.  Include at least one body
                    # character, then extend over any following tag boundary.
                    end = max(end, leading_tags_end + 1)
                    end = self._safe_chunk_end_at_or_after(end)
                chunk = self._buffer[:end]
                self._buffer = self._buffer[end:]
                chunk = chunk.strip()
                if chunk:
                    utterances.append(Utterance(id=self._new_id(), text=chunk))
                continue
            if (
                force
                or (
                    self._last_push_at is not None
                    and (now - self._last_push_at) * 1000.0 >= self.max_wait_ms
                    and self._buffer.strip()
                )
            ):
                if self._tag_aware and self._has_unclosed_tag() and not final:
                    # A complete prefix can still be spoken while the tag
                    # suffix waits for its closing delimiter.  If there is no
                    # prefix, leave the whole tag untouched until final flush
                    # or the bounded fallback above.
                    prefix_end = self._unclosed_tag_start()
                    if prefix_end is not None and prefix_end > 0:
                        chunk = self._buffer[:prefix_end].strip()
                        self._buffer = self._buffer[prefix_end:]
                        if chunk:
                            utterances.append(Utterance(id=self._new_id(), text=chunk))
                            continue
                    if len(self._buffer) >= _MAX_UNCLOSED_TAG_CHARS:
                        chunk = self._buffer.strip()
                        self._buffer = ""
                        if chunk:
                            utterances.append(Utterance(id=self._new_id(), text=chunk))
                    break
                chunk = self._buffer.strip()
                self._buffer = ""
                if chunk:
                    utterances.append(Utterance(id=self._new_id(), text=chunk))
                break
            break
        return utterances

    def _scoped_span_ends_with_sentence(self, start: int, end: int) -> bool:
        """Check whether a closed scoped tag's inner text ends at sentence punctuation."""

        span_text = self._buffer[start:end]
        open_end = span_text.find(">")
        close_start = span_text.rfind("</")
        if open_end < 0 or close_start <= open_end:
            return False
        inner = span_text[open_end + 1 : close_start].rstrip()
        if not inner:
            return False
        # Strip trailing nested closing tags like ``</slow>`` so
        # ``<soft><slow>静かに。</slow></soft>`` still recognizes sentence end.
        while inner.endswith(">"):
            nested_close = inner.rfind("</")
            if nested_close < 0 or not _SCOPED_CLOSE_RE.match(inner[nested_close:]):
                break
            inner = inner[:nested_close].rstrip()
        if not inner:
            return False
        for pattern in (_CJK_SENTENCE_END_RE, _EN_SENTENCE_END_RE):
            last_match: re.Match[str] | None = None
            for match in pattern.finditer(inner):
                last_match = match
            if last_match is not None and last_match.end() == len(inner):
                return True
        return False

    def _try_emit_sentence_boundary(self) -> Utterance | None:
        earliest_end: int | None = None
        analysis = self._analyze_tags()
        tag_spans = analysis.spans
        for pattern in (_EN_SENTENCE_END_RE, _CJK_SENTENCE_END_RE):
            match = pattern.search(self._buffer)
            while match is not None and self._position_in_tag(match.start(), tag_spans):
                match = pattern.search(self._buffer, match.end())
            if match is not None and (earliest_end is None or match.end() < earliest_end):
                earliest_end = match.end()
        if self._tag_aware:
            for start, end, kind in analysis.span_kinds:
                if kind == "scoped" and self._scoped_span_ends_with_sentence(start, end):
                    if earliest_end is None or end < earliest_end:
                        earliest_end = end
        if earliest_end is None:
            return None
        chunk = self._buffer[:earliest_end].strip()
        self._buffer = self._buffer[earliest_end:]
        if not chunk:
            return None
        return Utterance(id=self._new_id(), text=chunk)

    def _analyze_tags(self) -> _TagAnalysis:
        """Return protected tag spans (inline + scoped), unclosed start and body presence."""

        if not self._tag_aware or not self._buffer:
            return _TagAnalysis(
                spans=[],
                span_kinds=[],
                unclosed_start=None,
                has_body_text=bool(self._buffer.strip()),
            )
        buf = self._buffer
        length = len(buf)
        scoped_stack: list[tuple[str, int]] = []
        span_kinds: list[tuple[int, int, str]] = []
        unclosed_start: int | None = None
        has_body = False
        index = 0
        while index < length:
            ch = buf[index]
            closer = _TAG_CLOSERS.get(ch)
            if closer is not None:
                close_idx = buf.find(closer, index + 1)
                if close_idx == -1:
                    if not scoped_stack:
                        unclosed_start = index
                        span_kinds.append((index, length, "unclosed"))
                    break
                tag_end = close_idx + 1
                token = buf[index:tag_end]
                if ch == "<":
                    open_match = _SCOPED_OPEN_RE.match(token)
                    if open_match is not None and open_match.group(1).lower() in _SCOPED_TAG_NAMES:
                        scoped_stack.append((open_match.group(1).lower(), index))
                        index = tag_end
                        continue
                    close_match = _SCOPED_CLOSE_RE.match(token)
                    if close_match is not None and close_match.group(1).lower() in _SCOPED_TAG_NAMES:
                        target_name = close_match.group(1).lower()
                        match_pos = next(
                            (
                                pos
                                for pos in range(len(scoped_stack) - 1, -1, -1)
                                if scoped_stack[pos][0] == target_name
                            ),
                            None,
                        )
                        if match_pos is not None:
                            outer_start = scoped_stack[0][1]
                            del scoped_stack[match_pos:]
                            if not scoped_stack:
                                span_kinds.append((outer_start, tag_end, "scoped"))
                            index = tag_end
                            continue
                if not scoped_stack:
                    span_kinds.append((index, tag_end, "inline"))
                index = tag_end
                continue
            if not ch.isspace():
                has_body = True
            index += 1

        if scoped_stack:
            outer_start = scoped_stack[0][1]
            unclosed_start = outer_start
            span_kinds.append((outer_start, length, "unclosed"))

        spans = [(start, end) for start, end, _ in span_kinds]
        return _TagAnalysis(
            spans=spans,
            span_kinds=span_kinds,
            unclosed_start=unclosed_start,
            has_body_text=has_body,
        )

    def _tag_spans(self) -> tuple[list[tuple[int, int]], int | None]:
        """Return closed and currently-open inline/scoped-tag spans in the buffer."""

        analysis = self._analyze_tags()
        return analysis.spans, analysis.unclosed_start

    @staticmethod
    def _position_in_tag(position: int, spans: list[tuple[int, int]]) -> bool:
        return any(start <= position < end for start, end in spans)

    def _unclosed_tag_start(self) -> int | None:
        return self._analyze_tags().unclosed_start

    def _has_unclosed_tag(self) -> bool:
        return self._unclosed_tag_start() is not None

    def _buffer_is_tag_only(self) -> bool:
        if not self._tag_aware or not self._buffer:
            return False
        analysis = self._analyze_tags()
        if not analysis.spans or analysis.unclosed_start is not None:
            return False
        return not analysis.has_body_text

    def _leading_tags_end(self) -> int | None:
        """Return the end of leading complete inline tags and intervening whitespace."""

        if not self._tag_aware:
            return None
        analysis = self._analyze_tags()
        if not analysis.span_kinds or analysis.unclosed_start is not None:
            return None
        cursor = 0
        saw_tag = False
        for start, end, kind in analysis.span_kinds:
            if kind != "inline":
                break
            while cursor < len(self._buffer) and self._buffer[cursor].isspace():
                cursor += 1
            if start != cursor:
                break
            cursor = end
            saw_tag = True
        return cursor if saw_tag else None

    def _safe_chunk_end(self, limit: int) -> int | None:
        """Find a max_chars cut that does not bisect an inline or scoped tag."""

        if not self._tag_aware:
            return limit
        spans, unclosed_start = self._tag_spans()
        for start, end in spans:
            if start < limit <= end:
                if unclosed_start == start:
                    return None
                # A closed tag or scoped span may exceed max_chars as one atomic token.
                return end
        return limit

    def _safe_chunk_end_at_or_after(self, limit: int) -> int:
        """Extend a candidate cut to the end of any tag it would bisect."""

        if not self._tag_aware:
            return min(limit, len(self._buffer))
        end = min(limit, len(self._buffer))
        spans, unclosed_start = self._tag_spans()
        for start, span_end in spans:
            if start < end < span_end:
                if unclosed_start == start:
                    return start
                end = span_end
        return end

    def _new_id(self) -> str:
        return f"utt_{uuid.uuid4().hex[:12]}"


__all__ = ["Utterance", "UtteranceSegmenter"]
