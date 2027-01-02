package com.aoitalk.mobile

import org.json.JSONObject

/** Server history stores namespace paths. Project endpoints receive only relative paths. */
internal class FileNavigation(val project: String?, actor: String, val admin: Boolean) {
    val projectRoot = project?.let { "_projects/project_$it" }
    private val personalRoot = "_users/user_$actor"
    val home = projectRoot ?: personalRoot

    fun accepts(raw: String): Boolean {
        val path = raw.replace('\\', '/')
        if (path.any { it.isISOControl() } || path.split('/').any { it == "." || it == ".." }) return false
        if (admin) return true
        return path == home || path.startsWith("$home/")
    }

    fun owner(path: String): String? = project?.takeIf {
        path == projectRoot || path.startsWith("$projectRoot/")
    }

    fun apiPath(path: String): String {
        require(accepts(path))
        return if (owner(path) == null) path else path.removePrefix(home).removePrefix("/")
    }

    fun fromApi(at: String, raw: String): String {
        val path = raw.replace('\\', '/')
        val resolved = if (owner(at) == null) path else {
            if (path.startsWith("/") || ':' in path || path.substringBefore('/') in
                setOf("_projects", "_users", "__drives__")) throw ProtocolError()
            if (path.isEmpty()) home else "$home/$path"
        }
        if (!accepts(resolved)) throw ProtocolError()
        return resolved
    }

    fun direct(at: String, input: String): String {
        val value = input.trim().replace('\\', '/')
        if (value.isEmpty()) return home
        val absolute = value.startsWith('/') || ':' in value ||
            value.substringBefore('/') in setOf("_projects", "_users", "__drives__")
        val target = if (absolute) value else if (owner(at) != null || !admin) "$home/$value" else value
        if (!accepts(target)) throw RequestError(403)
        return target
    }

    fun parent(at: String, listing: JSONObject): String? {
        if (!accepts(at) || at == "__drives__" || listing.opt("can_go_up") != true) return null
        val path = (listing.opt("parent_path") as? String)?.replace('\\', '/') ?: return null
        val candidate = if (at == projectRoot) {
            if (!admin || path != "_projects") return null
            path
        } else runCatching { fromApi(at, path) }.getOrNull() ?: return null
        if (!accepts(candidate) || candidate == at) return null
        // Keep the empty string as a real root. Drive roots and physical
        // parents are supplied by the server and cannot be guessed locally.
        return candidate.takeIf { admin || it == parentFolder(at) }
    }

    // A container can accept children without being a mutable entry itself.
    // The active project's actual write/delete rights come from storage-path.
    fun writeAllowed(at: String): Boolean {
        if (!accepts(at) || '\\' in at) return false
        if (owner(at) != null) return true
        val path = at.trimEnd('/')
        return when (path.substringBefore('/').lowercase()) {
            "__drives__", ".aoitalk" -> false
            "_users" -> path == personalRoot || path.startsWith("$personalRoot/")
            "_projects" -> admin && !path.substringAfter('/', "").trimStart('/').startsWith("project_", true)
            else -> true
        }
    }

    fun mutableEntry(path: String): Boolean {
        val entry = path.trimEnd('/')
        return entry.isNotBlank() && writeAllowed(entry) && entry != projectRoot && entry != personalRoot &&
            entry.lowercase() !in managedContainers
    }

    fun mutableFolder(path: String): Boolean = admin && owner(path) == null &&
        !path.startsWith('/') && ':' !in path && mutableEntry(path) &&
        path.substringBefore('/').lowercase().let { it == "_projects" || it !in managedContainers }

    fun acceptsChild(at: String, name: String): Boolean =
        writeAllowed(at) && mutableEntry(if (at.isEmpty()) name else "${at.trimEnd('/')}/$name")

    private companion object {
        val managedContainers = setOf("_projects", "_users", "_apps", "_docs", "_app_artifacts", "_app_instances")
    }
}

internal data class FileAccess(val write: Boolean, val delete: Boolean, val stale: Boolean)

internal fun fileAccess(permissions: JSONObject?, stale: Boolean): FileAccess {
    val read = permissions?.opt("read") == true
    return FileAccess(read && permissions.opt("write") == true, read && permissions.opt("delete") == true, stale)
}
