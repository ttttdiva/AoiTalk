/**
 * Speech text preprocessing and streaming sentence segmentation for chibi-tts + chibi-yomi.
 *
 * Responsibility split:
 * - Handled here (preprocess):
 *   - Remove fenced code blocks (```...```) and Markdown images (![alt](url)).
 *   - Unwrap Markdown links ([label](url) -> label) and strip raw URLs (https?://..., www....).
 *   - Strip inline code spans that look like paths/commands/code; unwrap short plain inline terms.
 *   - Strip Markdown syntax (headings, list bullets, blockquotes, emphasis markers, horizontal rules, table borders).
 *   - Strip HTML tags, Unicode emojis, and decorative symbols (★☆♪◆■→ etc.).
 * - Delegated to chibi-yomi:
 *   - Kanji readings, Japanese pitch accent, numbers/counters/dates, English words via words.tsv,
 *     and natural prosody around Japanese punctuation (、。！？).
 */

const FENCED_CODE_RE = /```[\s\S]*?```/g;
const INLINE_CODE_RE = /`([^`\n]+)`/g;
const IMAGE_RE = /!\[[^\]]*\]\([^)]*\)/g;
const LINK_RE = /\[([^\]]+)\]\((?:[^()\s]+|\([^)]*\))*\)/g;
const RAW_URL_RE = /\b(?:https?:\/\/|www\.)[^\s<>()「」『』【】、。]+/gi;
const HTML_TAG_RE = /<\/?[a-zA-Z][a-zA-Z0-9-]*(?:\s+[^<>]*)?\/?>/g;
const TABLE_SEPARATOR_RE = /^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$/gm;
const HORIZONTAL_RULE_RE = /^\s*(?:[-*_]\s*){3,}$/gm;
const HEADING_RE = /^\s{0,3}#{1,6}\s+/gm;
const BLOCKQUOTE_RE = /^\s*>\s?/gm;
const LIST_MARKER_RE = /^\s*(?:[-*+•]|\d+[.)])\s+/gm;
const EMPHASIS_RE = /(\*\*|__|~~|\*|_)/g;
const EMOJI_RE = /(?:\p{Extended_Pictographic}|\uFE0F|\u200D|\u20E3)/gu;
const DECORATIVE_SYMBOL_RE = /[★☆♪♫♬◆◇■□●○▲△▼▽◎※†‡§¶→←↑↓⇒⇐⇔↔━─═┃│┌┐└┘├┤┬┴┼╋▀▄█▌▐░▒▓]/g;
const READABLE_CHAR_RE = /[\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Han}A-Za-z0-9０-９]/u;

function cleanInlineCode(_match: string, inner: string): string {
  const trimmed = inner.trim();
  if (!trimmed) return '';
  // Skip code-like expressions, paths, flags, or long identifiers.
  if (trimmed.length > 24 || /[\\/{}()[\]=;:<>$@*#|~]/.test(trimmed) || /^--?[a-z0-9]/i.test(trimmed)) {
    return ' ';
  }
  return trimmed;
}

export function preprocessForTts(markdown: string): string {
  if (!markdown) return '';
  let text = markdown.replace(/\r\n?/g, '\n');

  // Remove fenced code blocks completely so raw code is never spoken.
  text = text.replace(FENCED_CODE_RE, '\n');
  // Remove Markdown images before unwrapping links.
  text = text.replace(IMAGE_RE, '');
  // Keep link labels, drop URLs.
  text = text.replace(LINK_RE, '$1');
  // Strip raw URLs.
  text = text.replace(RAW_URL_RE, '');
  // Clean inline code spans.
  text = text.replace(INLINE_CODE_RE, cleanInlineCode);
  // Strip HTML tags.
  text = text.replace(HTML_TAG_RE, '');
  // Strip Markdown structural syntax.
  text = text.replace(TABLE_SEPARATOR_RE, '\n');
  text = text.replace(HORIZONTAL_RULE_RE, '\n');
  text = text.replace(HEADING_RE, '');
  text = text.replace(BLOCKQUOTE_RE, '');
  text = text.replace(LIST_MARKER_RE, '');
  // Convert table pipes to natural pauses.
  text = text.replace(/\|/g, '、');
  // Remove emphasis markers.
  text = text.replace(EMPHASIS_RE, '');
  // Remove emojis and decorative symbols.
  text = text.replace(EMOJI_RE, '');
  text = text.replace(DECORATIVE_SYMBOL_RE, ' ');

  // Normalize per-line whitespace and collapse excessive punctuation/blank lines.
  const lines = text
    .split('\n')
    .map(line => line.replace(/[ \t\u3000]+/g, ' ').replace(/^[、,\s]+|[、,\s]+$/g, '').trim())
    .filter(line => line.length > 0 && READABLE_CHAR_RE.test(line));

  return lines.join('\n');
}

const SENTENCE_END_RE = /[。！？!?]/;
const CLOSING_BRACKET_RE = /[」』）)》】"'’”]/;
const SOFT_BREAK_RE = /[、,:：;；\s]/;

function splitLongClause(clause: string, maxChars: number): string[] {
  const chars = Array.from(clause.trim());
  if (chars.length === 0) return [];
  if (chars.length <= maxChars) return [chars.join('')];

  const out: string[] = [];
  let start = 0;
  while (start < chars.length) {
    let end = Math.min(start + maxChars, chars.length);
    if (end < chars.length) {
      let splitAt = -1;
      const minBreak = start + Math.floor(maxChars * 0.45);
      for (let i = end; i > minBreak; i--) {
        if (SOFT_BREAK_RE.test(chars[i - 1]!)) {
          splitAt = i;
          break;
        }
      }
      if (splitAt > start) end = splitAt;
    }
    const piece = chars.slice(start, end).join('').trim();
    if (piece && READABLE_CHAR_RE.test(piece)) out.push(piece);
    start = end;
  }
  return out;
}

/**
 * Split preprocessed text into speakable sentence chunks suitable for chibi-tts.
 */
export function splitSentences(text: string, maxChars = 80): string[] {
  const normalized = text.replace(/\r\n?/g, '\n').trim();
  if (!normalized) return [];

  const rawSentences: string[] = [];
  for (const line of normalized.split('\n')) {
    const chars = Array.from(line.trim());
    if (!chars.length) continue;
    let buf = '';
    for (let i = 0; i < chars.length; i++) {
      const ch = chars[i]!;
      buf += ch;
      if (SENTENCE_END_RE.test(ch)) {
        // Consume consecutive terminators and closing brackets (e.g., "！？」「").
        while (i + 1 < chars.length && (SENTENCE_END_RE.test(chars[i + 1]!) || CLOSING_BRACKET_RE.test(chars[i + 1]!))) {
          buf += chars[++i]!;
        }
        const trimmed = buf.trim();
        if (trimmed && READABLE_CHAR_RE.test(trimmed)) rawSentences.push(trimmed);
        buf = '';
      }
    }
    const tail = buf.trim();
    if (tail && READABLE_CHAR_RE.test(tail)) rawSentences.push(tail);
  }

  const result: string[] = [];
  for (const sentence of rawSentences) {
    for (const part of splitLongClause(sentence, maxChars)) {
      result.push(part);
    }
  }
  return result;
}

/**
 * Streaming sentence buffer for incremental `stream_token` updates.
 * Accepts cumulative raw Markdown text and emits newly completed, preprocessed
 * sentences without waiting for the full response to complete.
 */
export interface StreamSentenceBuffer {
  push(cumulativeMarkdown: string): string[];
  flush(cumulativeMarkdown: string): string[];
  reset(): void;
}

export function createStreamSentenceBuffer(maxChars = 80): StreamSentenceBuffer {
  let emittedCount = 0;

  function extractStablePrefix(raw: string): string {
    // If an unclosed fenced code block is currently streaming, ignore it until closed.
    const fenceMatches = raw.match(/```/g);
    if (fenceMatches && fenceMatches.length % 2 === 1) {
      const lastFence = raw.lastIndexOf('```');
      return raw.slice(0, lastFence);
    }
    return raw;
  }

  return {
    push(cumulativeMarkdown: string): string[] {
      const stable = extractStablePrefix(cumulativeMarkdown);
      const cleaned = preprocessForTts(stable);
      if (!cleaned) return [];

      const all = splitSentences(cleaned, maxChars);
      if (all.length === 0) return [];

      // Keep the last segment buffered unless it ends with an explicit terminator or newline,
      // because more tokens may still be appended to that sentence.
      const lastChar = Array.from(cleaned.trimEnd()).at(-1) ?? '';
      const endsCleanly =
        SENTENCE_END_RE.test(lastChar) ||
        CLOSING_BRACKET_RE.test(lastChar) ||
        stable.endsWith('\n\n');
      const readyCount = endsCleanly ? all.length : Math.max(0, all.length - 1);

      if (readyCount <= emittedCount) return [];
      const newlyReady = all.slice(emittedCount, readyCount);
      emittedCount = readyCount;
      return newlyReady;
    },

    flush(cumulativeMarkdown: string): string[] {
      const stable = extractStablePrefix(cumulativeMarkdown);
      const cleaned = preprocessForTts(stable);
      if (!cleaned) return [];

      const all = splitSentences(cleaned, maxChars);
      if (all.length <= emittedCount) return [];
      const rest = all.slice(emittedCount);
      emittedCount = all.length;
      return rest;
    },

    reset(): void {
      emittedCount = 0;
    },
  };
}
