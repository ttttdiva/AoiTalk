package com.aoitalk.mobile.chat

internal enum class CommandKind { CAPABILITY, LITERAL, TOGGLE }

/** Built-in slash commands aligned with Web chat semantics (capability / literal / toggle). */
internal enum class ComposerCommand(
    val token: String,
    val label: String,
    val kind: CommandKind,
    val capability: String? = null,
) {
    HELP("/help", "AoiTalkの使い方", CommandKind.CAPABILITY, "aoitalk_help"),
    INBOX("/inbox", "問い合わせ・依頼を整理", CommandKind.CAPABILITY, "work_intake"),
    MASKING("/masking", "機密情報をマスキング", CommandKind.LITERAL),
    DOCUMENT("/document", "XLSX手順書を作成・更新", CommandKind.LITERAL),
    TEMPLATE("/template", "資料からテンプレートを作成", CommandKind.LITERAL),
    APP("/app", "Appを作成", CommandKind.LITERAL),
    MACRO("/macro", "マクロを作成", CommandKind.LITERAL),
    SEARCH("/search", "Web検索", CommandKind.CAPABILITY, "web_search"),
    IMAGE("/image", "画像生成", CommandKind.CAPABILITY, "image_generation"),
    DATABASE("/db", "案件情報Docsの更新", CommandKind.CAPABILITY, "project_db_update"),
    PROGRESS("/progress", "案件進捗を調査", CommandKind.CAPABILITY, "project_progress_review"),
    TASKS("/tasks", "タスクを更新", CommandKind.CAPABILITY, "task_update"),
    WBS("/wbs", "WBSの同期", CommandKind.CAPABILITY, "wbs_sync"),
    PROJECT("/project", "プロジェクトの文脈を切り替え", CommandKind.TOGGLE),
    RESEARCH("/research", "Deep Researchを切り替え", CommandKind.TOGGLE),
}

internal fun composerCommand(text: String): ComposerCommand? {
    val command = text.trimStart().takeWhile { !it.isWhitespace() }
    return ComposerCommand.entries.firstOrNull { it.token.equals(command, ignoreCase = true) }
}

internal fun isMaskingText(text: String): Boolean {
    val command = text.trimStart().takeWhile { !it.isWhitespace() }
    return command.equals("/masking", ignoreCase = true)
}

/**
 * Detects an active leading slash-command token at the current collapsed cursor position.
 * Works even while Android IME holds a composing span on ASCII slash input.
 */
internal fun detectSlashPrefix(text: String, cursor: Int): String? {
    val safeCursor = cursor.coerceIn(0, text.length)
    val leadingSpaces = text.indexOfFirst { !it.isWhitespace() }.let { if (it < 0) text.length else it }
    if (safeCursor <= leadingSpaces) return null
    val trimmed = text.substring(leadingSpaces)
    if (!trimmed.startsWith('/')) return null
    val firstSpace = trimmed.indexOfFirst { it.isWhitespace() }
    val tokenEnd = if (firstSpace < 0) text.length else leadingSpaces + firstSpace
    if (safeCursor > tokenEnd) return null
    val token = text.substring(leadingSpaces, tokenEnd)
    return if (token.length >= 1 && token.indexOf('/', startIndex = 1) < 0) token else null
}

internal data class CommandHint(val token: String, val label: String)

internal val builtInHints = ComposerCommand.entries.map { CommandHint(it.token, it.label) } +
    referenceCommands.map { (token, kind) -> CommandHint(token, "${kind.label}を参照") }
internal val deskExtraHints = listOf(CommandHint("/lean", "Lean 4 形式仕様の策定・検証"))

internal fun skillHints(rows: List<org.json.JSONObject>, extraTokens: Set<String> = emptySet()): List<CommandHint> {
    val seen = builtInHints.mapTo(mutableSetOf()) { it.token.lowercase() }
    seen.addAll(extraTokens.map { it.lowercase() })
    seen.addAll(listOf("/weather_check", "/weekly_report"))
    return rows.mapNotNull { row ->
        val name = row.textValue("name").trim().trimStart('/')
        val token = "/$name"
        if (row.textValue("trigger_mode") == "auto" || name.isBlank() ||
            name.any { it.isWhitespace() || it.isISOControl() || it == '/' } ||
            !seen.add(token.lowercase())
        ) null
        else CommandHint(token, row.textValue("description").ifBlank { "スキル" })
    }
}
