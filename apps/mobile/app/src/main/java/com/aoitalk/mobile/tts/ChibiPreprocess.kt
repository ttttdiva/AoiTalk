package com.aoitalk.mobile.tts

/**
 * Speech text preprocessing and streaming sentence segmentation for chibi-tts + chibi-yomi.
 * Unified specification with WebUI (`apps/web/src/features/local-tts/preprocess.ts`).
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
internal object ChibiPreprocess {

    private val FENCED_CODE_RE = Regex("```[\\s\\S]*?```")
    private val INLINE_CODE_RE = Regex("`([^`\\n]+)`")
    private val IMAGE_RE = Regex("!\\[[^\\]]*\\]\\([^)]*\\)")
    private val LINK_RE = Regex("\\[([^\\]]+)\\]\\((?:[^()\\s]+|\\([^)]*\\))*\\)")
    private val RAW_URL_RE = Regex("\\b(?:https?://|www\\.)[^\\s<>()「」『』【】、。]+", RegexOption.IGNORE_CASE)
    private val HTML_TAG_RE = Regex("</?[a-zA-Z][a-zA-Z0-9-]*(?:\\s+[^<>]*)?/?>")
    private val TABLE_SEPARATOR_RE = Regex("^\\s*\\|?(?:\\s*:?-{3,}:?\\s*\\|)+\\s*:?-{3,}:?\\s*\\|?\\s*$", RegexOption.MULTILINE)
    private val HORIZONTAL_RULE_RE = Regex("^\\s*(?:[-*_]\\s*){3,}$", RegexOption.MULTILINE)
    private val HEADING_RE = Regex("^\\s{0,3}#{1,6}\\s+", RegexOption.MULTILINE)
    private val BLOCKQUOTE_RE = Regex("^\\s*>\\s?", RegexOption.MULTILINE)
    private val LIST_MARKER_RE = Regex("^\\s*(?:[-*+•]|\\d+[.)])\\s+", RegexOption.MULTILINE)
    private val EMPHASIS_RE = Regex("(\\*\\*|__|~~|\\*|_)")
    private val CODE_LIKE_RE = Regex("[\\\\/{}()\\[\\]=;:<>$@*#|~]")
    private val FLAG_LIKE_RE = Regex("^--?[a-z0-9]", RegexOption.IGNORE_CASE)
    private val DECORATIVE_SYMBOL_RE = Regex("[★☆♪♫♬◆◇■□●○▲△▼▽◎※†‡§¶→←↑↓⇒⇐⇔↔━─═┃│┌┐└┘├┤┬┴┼╋▀▄█▌▐░▒▓]")
    private val MULTI_SPACE_RE = Regex("[ \\t\\u3000]+")
    private val EDGE_PUNCT_RE = Regex("^[、,\\s]+|[、,\\s]+$")

    private val SENTENCE_END_CHARS = setOf('。', '！', '？', '!', '?')
    private val CLOSING_BRACKET_CHARS = setOf('」', '』', '）', ')', '》', '】', '"', '\'', '’', '”')
    private val SOFT_BREAK_CHARS = setOf('、', ',', ':', '：', ';', '；', ' ', '\t', '\u3000')

    private fun isReadableCodePoint(cp: Int): Boolean {
        if (cp in 'A'.code..'Z'.code || cp in 'a'.code..'z'.code || cp in '0'.code..'9'.code) return true
        if (cp in 0xFF10..0xFF19) return true // Fullwidth ０-９
        val script = Character.UnicodeScript.of(cp)
        return script == Character.UnicodeScript.HIRAGANA ||
            script == Character.UnicodeScript.KATAKANA ||
            script == Character.UnicodeScript.HAN
    }

    internal fun hasReadableChar(text: String): Boolean {
        var i = 0
        while (i < text.length) {
            val cp = text.codePointAt(i)
            if (isReadableCodePoint(cp)) return true
            i += Character.charCount(cp)
        }
        return false
    }

    private fun isEmojiOrVariationCodePoint(cp: Int): Boolean {
        if (cp == 0xFE0F || cp == 0x200D || cp == 0x20E3) return true
        if (cp in 0x1F300..0x1FAFF) return true // Misc Symbols & Pictographs, Emoticons, Transport, Supplemental, etc.
        if (cp in 0x1F000..0x1F2FF) return true // Mahjong, Playing Cards, Enclosed Ideographic Supplement
        if (cp in 0x2600..0x27BF) return true   // Misc Symbols & Dingbats
        if (cp in 0x2300..0x23FF) return true   // Misc Technical (watch, hourglass, keyboard, etc.)
        if (cp in 0x1F1E6..0x1F1FF) return true // Regional Indicator Flags
        return false
    }

    private fun stripEmojis(text: String): String {
        val sb = StringBuilder(text.length)
        var i = 0
        while (i < text.length) {
            val cp = text.codePointAt(i)
            if (!isEmojiOrVariationCodePoint(cp)) {
                sb.appendCodePoint(cp)
            }
            i += Character.charCount(cp)
        }
        return sb.toString()
    }

    private fun cleanInlineCode(match: MatchResult): String {
        val trimmed = match.groupValues[1].trim()
        if (trimmed.isEmpty()) return ""
        if (trimmed.length > 24 || CODE_LIKE_RE.containsMatchIn(trimmed) || FLAG_LIKE_RE.containsMatchIn(trimmed)) {
            return " "
        }
        return trimmed
    }

    fun preprocessForTts(markdown: String): String {
        if (markdown.isEmpty()) return ""
        var text = markdown.replace("\r\n", "\n").replace("\r", "\n")

        // Remove fenced code blocks completely so raw code is never spoken.
        text = FENCED_CODE_RE.replace(text, "\n")
        // Remove Markdown images before unwrapping links.
        text = IMAGE_RE.replace(text, "")
        // Keep link labels, drop URLs.
        text = LINK_RE.replace(text, "$1")
        // Strip raw URLs.
        text = RAW_URL_RE.replace(text, "")
        // Clean inline code spans.
        text = INLINE_CODE_RE.replace(text, ::cleanInlineCode)
        // Strip HTML tags.
        text = HTML_TAG_RE.replace(text, "")
        // Strip Markdown structural syntax.
        text = TABLE_SEPARATOR_RE.replace(text, "\n")
        text = HORIZONTAL_RULE_RE.replace(text, "\n")
        text = HEADING_RE.replace(text, "")
        text = BLOCKQUOTE_RE.replace(text, "")
        text = LIST_MARKER_RE.replace(text, "")
        // Convert table pipes to natural pauses.
        text = text.replace("|", "、")
        // Remove emphasis markers.
        text = EMPHASIS_RE.replace(text, "")
        // Remove emojis and decorative symbols.
        text = stripEmojis(text)
        text = DECORATIVE_SYMBOL_RE.replace(text, " ")

        val lines = text
            .split('\n')
            .map { line ->
                EDGE_PUNCT_RE.replace(MULTI_SPACE_RE.replace(line, " "), "").trim()
            }
            .filter { line -> line.isNotEmpty() && hasReadableChar(line) }

        return lines.joinToString("\n")
    }

    private fun toCodePoints(text: String): List<Int> {
        val list = ArrayList<Int>(text.length)
        var i = 0
        while (i < text.length) {
            val cp = text.codePointAt(i)
            list.add(cp)
            i += Character.charCount(cp)
        }
        return list
    }

    private fun fromCodePoints(cps: List<Int>, start: Int, end: Int): String {
        val sb = StringBuilder(end - start)
        for (i in start until end) sb.appendCodePoint(cps[i])
        return sb.toString()
    }

    private fun splitLongClause(clause: String, maxChars: Int): List<String> {
        val cps = toCodePoints(clause.trim())
        if (cps.isEmpty()) return emptyList()
        if (cps.size <= maxChars) return listOf(fromCodePoints(cps, 0, cps.size))

        val out = mutableListOf<String>()
        var start = 0
        while (start < cps.size) {
            var end = minOf(start + maxChars, cps.size)
            if (end < cps.size) {
                var splitAt = -1
                val minBreak = start + (maxChars * 0.45).toInt()
                for (i in end downTo (minBreak + 1)) {
                    val cp = cps[i - 1]
                    if (cp <= 0xFFFF && cp.toChar() in SOFT_BREAK_CHARS) {
                        splitAt = i
                        break
                    }
                }
                if (splitAt > start) end = splitAt
            }
            val piece = fromCodePoints(cps, start, end).trim()
            if (piece.isNotEmpty() && hasReadableChar(piece)) out.add(piece)
            start = end
        }
        return out
    }

    /**
     * Split preprocessed text into speakable sentence chunks suitable for chibi-tts.
     */
    fun splitSentences(text: String, maxChars: Int = 80): List<String> {
        val normalized = text.replace("\r\n", "\n").replace("\r", "\n").trim()
        if (normalized.isEmpty()) return emptyList()

        val rawSentences = mutableListOf<String>()
        for (line in normalized.split('\n')) {
            val cps = toCodePoints(line.trim())
            if (cps.isEmpty()) continue
            val buf = StringBuilder()
            var i = 0
            while (i < cps.size) {
                val cp = cps[i]
                buf.appendCodePoint(cp)
                if (cp <= 0xFFFF && cp.toChar() in SENTENCE_END_CHARS) {
                    while (i + 1 < cps.size) {
                        val nextCp = cps[i + 1]
                        if (nextCp <= 0xFFFF && (nextCp.toChar() in SENTENCE_END_CHARS || nextCp.toChar() in CLOSING_BRACKET_CHARS)) {
                            buf.appendCodePoint(nextCp)
                            i++
                        } else {
                            break
                        }
                    }
                    val trimmed = buf.toString().trim()
                    if (trimmed.isNotEmpty() && hasReadableChar(trimmed)) rawSentences.add(trimmed)
                    buf.clear()
                }
                i++
            }
            val tail = buf.toString().trim()
            if (tail.isNotEmpty() && hasReadableChar(tail)) rawSentences.add(tail)
        }

        val result = mutableListOf<String>()
        for (sentence in rawSentences) {
            result.addAll(splitLongClause(sentence, maxChars))
        }
        return result
    }

    internal fun isCleanSentenceEnd(cleaned: String, stableRaw: String): Boolean {
        val trimmed = cleaned.trimEnd()
        if (trimmed.isEmpty()) return false
        val lastChar = trimmed.last()
        return lastChar in SENTENCE_END_CHARS ||
            lastChar in CLOSING_BRACKET_CHARS ||
            stableRaw.endsWith("\n\n")
    }
}

/**
 * Streaming sentence buffer for incremental `stream_token` updates.
 * Accepts cumulative raw Markdown text and emits newly completed, preprocessed
 * sentences without waiting for the full response to complete.
 */
internal class StreamSentenceBuffer(private val maxChars: Int = 80) {
    private var emittedCount = 0

    private fun extractStablePrefix(raw: String): String {
        var count = 0
        var idx = raw.indexOf("```")
        var lastIdx = -1
        while (idx >= 0) {
            count++
            lastIdx = idx
            idx = raw.indexOf("```", idx + 3)
        }
        return if (count % 2 == 1 && lastIdx >= 0) raw.substring(0, lastIdx) else raw
    }

    fun push(cumulativeMarkdown: String): List<String> {
        val stable = extractStablePrefix(cumulativeMarkdown)
        val cleaned = ChibiPreprocess.preprocessForTts(stable)
        if (cleaned.isEmpty()) return emptyList()

        val all = ChibiPreprocess.splitSentences(cleaned, maxChars)
        if (all.isEmpty()) return emptyList()

        val endsCleanly = ChibiPreprocess.isCleanSentenceEnd(cleaned, stable)
        val readyCount = if (endsCleanly) all.size else maxOf(0, all.size - 1)
        if (readyCount <= emittedCount) return emptyList()

        val newlyReady = all.subList(emittedCount, readyCount).toList()
        emittedCount = readyCount
        return newlyReady
    }

    fun flush(cumulativeMarkdown: String): List<String> {
        val stable = extractStablePrefix(cumulativeMarkdown)
        val cleaned = ChibiPreprocess.preprocessForTts(stable)
        if (cleaned.isEmpty()) return emptyList()

        val all = ChibiPreprocess.splitSentences(cleaned, maxChars)
        if (all.size <= emittedCount) return emptyList()

        val rest = all.subList(emittedCount, all.size).toList()
        emittedCount = all.size
        return rest
    }

    fun reset() {
        emittedCount = 0
    }
}
