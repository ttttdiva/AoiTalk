package com.aoitalk.mobile.chat

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.stringOrNull
import org.json.JSONObject

/**
 * チャットの「エージェント／キャラクター」モード（Web の features/chat/mode.ts と同じ概念）。
 * エージェントはアシスタント用、キャラクターはロールプレイ用のキャラクターだけを扱う。
 * 最後に使ったモードは利用者ごとに端末の暗号化ストアへ記憶する（既定はエージェント）。
 */
internal enum class ChatMode(val wire: String, val label: String, val kind: String) {
    AGENT("agent", "エージェント", ASSISTANT),
    CHARACTER("character", "キャラクター", ROLEPLAY);

    companion object {
        fun of(raw: String?): ChatMode? = entries.firstOrNull { it.wire == raw }
        fun ofKind(kind: String): ChatMode = if (kind == ROLEPLAY) CHARACTER else AGENT

        /** 利用者IDを含むキー。接続先とアカウントの分離は端末ストア自体が行う。 */
        fun key(user: String) = "chat.mode.v1.$user"
    }
}

internal const val ASSISTANT = "assistant"
internal const val ROLEPLAY = "roleplay"

/** 種別のないキャラクターはサーバーの既定（assistant）として扱う。 */
internal fun characterKind(raw: String?): String = if (raw == ROLEPLAY) ROLEPLAY else ASSISTANT

internal suspend fun storedMode(client: MobileClient): ChatMode {
    if (client.userId.isBlank()) return ChatMode.AGENT
    val raw = runCatching { client.readLocal(ChatMode.key(client.userId)) }.getOrNull()
    return ChatMode.of(raw?.stringOrNull("mode")) ?: ChatMode.AGENT
}

internal suspend fun saveMode(client: MobileClient, mode: ChatMode) {
    if (client.userId.isBlank()) return
    runCatching { client.writeLocal(ChatMode.key(client.userId), JSONObject().put("mode", mode.wire)) }
}

internal fun List<Character>.forMode(mode: ChatMode): List<Character> = filter { it.type == mode.kind }

/**
 * 会話の character_name からキャラクターを引く。サーバーの一覧の絞り込み
 * （roleplay_character_condition）と同じく slug の一致を優先し、slug が
 * 見つからない場合だけ表示名で照合する。
 */
internal fun findCharacter(rows: List<Character>, key: String): Character? {
    if (key.isBlank()) return null
    return rows.firstOrNull { it.slug == key } ?: rows.firstOrNull { it.name == key }
}

/**
 * 会話のモード。サーバーの mode 付き一覧から取得した会話はその判定を使い、
 * 端末だけの会話や判定前の会話はキャラクターの種別から判定する。
 * 不明・削除済みのキャラクターはサーバーと同じくエージェント側に属する。
 */
internal fun modeOf(thread: Thread, characters: List<Character>): ChatMode =
    thread.mode ?: findCharacter(characters, thread.character)?.let { ChatMode.ofKind(it.type) } ?: ChatMode.AGENT

/** 検索結果へのジャンプは通常チャットで読み、本人との個人会話だけを部屋で開く。 */
internal fun opensInRoom(thread: Thread, characters: List<Character>, focus: String? = null): Boolean {
    if (focus != null || thread.group || modeOf(thread, characters) != ChatMode.CHARACTER) return false
    val speaker = findCharacter(characters, thread.character) ?: return false
    return speaker.type == ROLEPLAY && speaker.slug == companionVoiceSlug(characters)
}

/**
 * 新しい会話のキャラクターがモードに合わないとき、合うキャラクターを返す。
 * 合う場合・モードの候補がない場合は null（変更しない）。
 */
internal fun fittingCharacter(
    current: String, mode: ChatMode, characters: List<Character>, remembered: String?, configured: String?,
): String? {
    if (mode == ChatMode.AGENT) return "".takeIf { it != current }
    val options = characters.forMode(mode)
    if (options.isEmpty()) return null
    val found = findCharacter(characters, current)
    if (found != null && found.type == mode.kind) return null
    return resolveCharacter(remembered, configured, options.map { it.slug }).takeIf { it != current }
}
