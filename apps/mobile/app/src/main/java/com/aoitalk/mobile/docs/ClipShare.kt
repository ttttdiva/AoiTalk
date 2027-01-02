package com.aoitalk.mobile.docs

internal const val CLIP_ATTACHMENTS = 32

/**
 * Content handed over by the Android share sheet, waiting to be put into the clip form.
 * URIs stay as strings so that the parsing rules run on the JVM.
 */
internal data class SharedClip(val text: String, val uris: List<String>, val skipped: Int = 0) {
    fun merge(next: SharedClip) = SharedClip(joinClipText(text, next.text),
        (uris + next.uris).distinct(), skipped + next.skipped)
}

internal fun joinClipText(current: String, added: String): String = when {
    added.isBlank() -> current
    current.isBlank() -> added
    added == current -> current
    else -> current + "\n\n" + added
}

/**
 * Only streams that another app granted are uploaded: a file:// path or one of
 * this app's own providers would send private app data to the server.
 */
internal fun acceptsShared(scheme: String?, authority: String?, ownPackage: String): Boolean {
    if (scheme != "content") return false
    val host = authority?.substringAfterLast('@').orEmpty()
    return host.isNotBlank() && host != ownPackage && !host.startsWith("$ownPackage.")
}

/** [rejected] counts streams refused by [acceptsShared], so that nothing disappears silently. */
internal fun sharedClip(text: String?, subject: String?, uris: List<String>, rejected: Int = 0): SharedClip? {
    val body = text?.takeIf { it.isNotBlank() }.orEmpty()
    val title = subject?.trim().orEmpty()
    val source = when {
        title.isEmpty() || body.contains(title) -> body
        body.isNotEmpty() -> title + "\n" + body
        uris.isEmpty() && rejected == 0 -> title
        else -> ""
    }
    val files = uris.distinct()
    if (source.isEmpty() && files.isEmpty() && rejected == 0) return null
    return SharedClip(source, files, rejected)
}
