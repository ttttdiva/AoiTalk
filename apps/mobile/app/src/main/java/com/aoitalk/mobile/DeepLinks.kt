package com.aoitalk.mobile

import java.net.URI

private val uuid = Regex("[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")

/** Custom scheme links only select a screen. OAuth always uses the verified HTTPS callback. */
internal fun deepRoute(value: String): String? {
    if (value.length > 2048 || !value.startsWith("aoitalk://")) return null
    val intent = runCatching { URI(value) }.getOrNull() ?: return null
    if (intent.scheme != "aoitalk" || intent.isOpaque || intent.rawUserInfo != null || intent.port != -1 ||
        intent.rawFragment != null || intent.rawPath.contains('%') ||
        intent.rawPath.contains("//") || value.startsWith("aoitalk:////")) return null
    val parts = listOfNotNull(intent.rawAuthority) + intent.rawPath.split('/').filter(String::isNotBlank)
    val query = intent.rawQuery
    if (parts.size == 1 && query == null && !intent.rawPath.endsWith('/')) {
        when (parts.first()) {
            "work" -> return "work"
            "board", "kanban" -> return "board"
        }
    }
    if (parts.firstOrNull() == "work") {
        if (intent.rawPath.endsWith('/') || parts.size !in 2..3 || !uuid.matches(parts[1])) return null
        val message = when {
            query != null && parts.size == 2 && query.substringBefore('=') in setOf("message", "message_id") ->
                query.substringAfter('=', "")
            query != null -> return null
            else -> parts.getOrNull(2)
        }
        if (message != null && !uuid.matches(message)) return null
        return "work/" + parts[1] + (message?.let { "/$it" } ?: "")
    }
    if (query != null) {
        if (parts != listOf("settings", "connection") ||
            value.substringBefore('?') !in setOf("aoitalk://settings/connection", "aoitalk:///settings/connection")) return null
        val values = query.split('&')
        if (values.size !in 1..2 || values[0] !in setOf("google_calendar=connected", "google_calendar=error")) return null
        if (values.size == 2 && (values[0] != "google_calendar=error" ||
            !Regex("message=[A-Za-z0-9._~-]{1,128}").matches(values[1]))) return null
        // A return URI is only a request to read the connected account; never trust status or text.
        return "preferences/calendar"
    }
    if (parts.size == 3 && parts[0] == "operations" && uuid.matches(parts[2]) &&
        !intent.rawPath.endsWith('/')) {
        return when (parts[1]) {
            "kanban" -> "work/" + parts[2]
            "crowdworks" -> "operations/crowdworks/" + parts[2]
            else -> null
        }
    }
    if (parts.size !in 1..2) return null
    if (parts[0] == "kanban" && parts.size == 2 && uuid.matches(parts[1]) && !intent.rawPath.endsWith('/'))
        return "work/" + parts[1]
    val head = when (parts[0]) {
        "today", "chat", "tasks", "calendar", "docs", "projects", "apps", "settings", "operations", "reports" -> parts[0]
        "project" -> "projects"
        "filer", "files" -> "filer"
        "aoidots" -> "dots"
        "personal-finance" -> "finance"
        else -> return null
    }
    if (parts.size == 1) return head
    if (head == "filer" && parts[1] in setOf("photos", "made")) return "filer/" + parts[1]
    if (head == "settings") return when (parts[1]) {
        "memory" -> "memory"
        "appearance", "connection", "about" -> "settings"
        "sync-status", "sync-conflicts", "docs-resync" -> "sync"
        "notifications" -> "preferences/notifications"
        "ai-model" -> "preferences/models"
        "profile", "shared-character" -> "preferences"
        "provider-usage", "mcp", "web-search", "custom-instructions", "audio", "character",
        "media-storage", "remote-servers", "server-power" -> "device"
        else -> null
    }
    if (head == "operations") return when (parts[1]) {
        "automations" -> "automations"
        "kanban" -> "board"
        "agents", "resources" -> "preferences/models"
        "crowdworks" -> "operations"
        else -> null
    }
    if (head !in setOf("tasks", "calendar", "projects", "docs", "chat", "apps") ||
        !uuid.matches(parts[1])) return null
    return head + "/" + parts[1]
}

internal fun workspaceRoute(route: String): String = when {
    route == "operations/agents" || route == "operations/resources" || route == "settings/ai-model" -> "preferences/models"
    route == "kanban" || route == "operations/kanban" -> "board"
    route.startsWith("kanban/") || route.startsWith("operations/kanban/") -> "work/" + route.substringAfter("kanban/")
    else -> route
}

internal fun workspaceTab(route: String): String = when (val root = route.substringBefore('/')) {
    "work", "board", "dots" -> "chat"
    "calendar", "projects", "reports" -> "tasks"
    "memory" -> "docs"
    "operations", "automations", "finance" -> "apps"
    else -> root
}
