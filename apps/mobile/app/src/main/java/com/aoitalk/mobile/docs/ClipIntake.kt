package com.aoitalk.mobile.docs

import com.aoitalk.mobile.*
import org.json.JSONObject
import java.io.IOException

internal const val CLIP_INTAKE = "/api/personal/clip-intake/records"
internal const val INTAKE_LIMIT = 100

/** A route the owner can pick when the automatic one was wrong. */
internal data class IntakeDestination(val value: String, val label: String)

/** A task the router noticed; it is created only when the owner asks for it. */
internal data class IntakeTask(val index: Int, val title: String, val due: String, val createdTaskId: String?)

/** 要確認の理由を、工程・原因・状態・次の対応として読める形にしたもの。技術コードは補足に回す。 */
internal data class ReviewGuide(
    val code: String, val stage: String, val cause: String, val state: String, val next: String,
)

/** サーバーが説明を付けていない古い記録向けの最小限の読み替え。 */
internal fun reviewGuideFor(code: String, status: String, destinationLabel: String): ReviewGuide {
    val (stage, cause, next) = when (code) {
        "llm_compose_failed" -> Triple("Docsの文章を作成する工程", "文章生成を完了できませんでした",
            "再試行してください。解決しない場合は指示を追加するか、AoiDotsに依頼してください。")
        "low_confidence" -> Triple("振り分け工程", "振り分け先を確信を持って決められませんでした",
            "再試行するか、振り分け先を訂正してください。")
        "verification_failed" -> Triple("保存結果の確認工程", "保存先を読み直して確認できませんでした", "再試行してください。")
        "processing_failed" -> Triple("処理工程", "自動処理を完了できませんでした", "再試行してください。")
        "x_fetch_failed" -> Triple("X投稿の本文を取得する工程", "投稿本文を取得できませんでした",
            "URLが開けるか確認して再試行してください。")
        "amount_not_found" -> Triple("金額を読み取る工程", "金額を読み取れませんでした",
            "原本を確認して再試行するか、家計で訂正してください。")
        "amount_unverified" -> Triple("金額を読み取る工程", "読み取った金額を裏付けできませんでした",
            "原本の金額を確認して再試行するか、家計で訂正してください。")
        "person_name_missing" -> Triple("人物を特定する工程", "人物名を読み取れませんでした",
            "人物名を確認して訂正してください。")
        else -> Triple("処理工程", code.takeIf { text -> text.any { it.code > 127 } || " " in text }
            ?: "自動処理を完了できませんでした", "再試行してください。")
    }
    val state = if (destinationLabel.isNotBlank() && destinationLabel != "要確認") {
        "保存先の候補「$destinationLabel」は保存済みですが、確認が必要です。"
    } else {
        "原本は受付台帳に保存済みです。保存先はまだ確定していません。"
    }
    return ReviewGuide(code, stage, cause, state, next)
}

internal data class IntakeRecord(
    val id: String,
    val created: String,
    val status: String,
    val route: String,
    val kind: String,
    val title: String,
    val reason: String,
    val confidence: Int?,
    val corrected: Boolean,
    val destinationName: String,
    val nodeId: String?,
    val link: String?,
    val tasks: List<IntakeTask>,
    val reviewCode: String = "",
    val guide: ReviewGuide? = null,
    val aoidotsChatId: String = "",
    val originalUrl: String = "",
) {
    val needsReview: Boolean get() = status == "needs_review"
    val canRetry: Boolean get() = status == "needs_review" || status == "failed"
}

internal val intakeChoices = listOf("receipt", "person", "contract", "purchase", "docs", "files")
    .map { IntakeDestination(it, intakeLabel(it)) }

/** The server names a route either by its short key or by the store behind it. */
internal fun intakeLabel(route: String): String = when {
    route.endsWith("receipt") -> "家計"
    route == "person" -> "人物"
    route == "contract" -> "契約・サブスク"
    route == "purchase" -> "購入品・家電"
    route == "docs" -> "Docs"
    route == "files" || route == "file" -> "ファイル"
    else -> "未分類"
}

private fun percent(value: Any?): Int? {
    val number = (value as? Number)?.toDouble()?.takeIf { it >= 0.0 && it <= 1.0 } ?: return null
    return Math.round(number * 100).toInt()
}

/** A Docs destination arrives as the Web route "#/docs/<id>", also for rows stored under another route. */
private fun docsNode(row: JSONObject): String? =
    privateId(row.stringOrNull("destination_url")?.takeIf { it.startsWith("#/docs/") }?.removePrefix("#/docs/"))
        ?: privateId(row.stringOrNull("destination_id")).takeIf { row.str("route_kind") == "docs" }

private fun firstLine(value: String?): String? =
    value?.lineSequence()?.firstOrNull { it.isNotBlank() }?.trim()

/** A row without a usable ID cannot be corrected, so it is not shown. */
internal fun parseIntakeRecord(row: JSONObject): IntakeRecord? {
    val id = row.stringOrNull("id") ?: return null
    if (runCatching { segment(id) }.isFailure) return null
    val route = row.str("route_kind")
    val candidates = row.optJSONArray("task_candidates")
    return IntakeRecord(
        id = id,
        created = row.str("created_at"),
        status = row.str("status"),
        route = route,
        kind = when (row.str("sub_kind")) {
            "favorite" -> "お気に入り"
            "sample" -> "作例"
            else -> ""
        },
        title = row.stringOrNull("original_filename") ?: firstLine(row.stringOrNull("source_text"))
            ?: row.str("original_url"),
        reason = row.str("reason"),
        confidence = percent(row.opt("confidence")),
        corrected = row.str("status") == "corrected" || (row.optJSONArray("correction_history")?.length() ?: 0) > 0,
        destinationName = row.str("destination_label"),
        nodeId = docsNode(row),
        // Only absolute web links leave the app; anything else from the server is ignored.
        link = row.stringOrNull("destination_url")
            ?.takeIf { it.startsWith("https://") || it.startsWith("http://") },
        tasks = List(candidates?.length() ?: 0) { index ->
            candidates?.optJSONObject(index)?.let {
                IntakeTask(index, it.str("title"), it.stringOrNull("due_date") ?: it.str("due_hint"),
                    it.stringOrNull("task_id") ?: it.stringOrNull("created_task_id"))
            }
        }.filterNotNull().filter { it.title.isNotBlank() },
        reviewCode = row.str("review_reason"),
        guide = parseReviewGuide(row),
        aoidotsChatId = row.str("aoidots_chat_id").ifBlank {
            row.optJSONObject("destination_meta")?.str("aoidots_chat_id") ?: ""
        },
        originalUrl = row.str("original_url"),
    )
}

private fun parseReviewGuide(row: JSONObject): ReviewGuide? {
    val status = row.str("status")
    if (status != "needs_review" && status != "failed") return null
    val code = row.str("review_reason")
    val raw = row.optJSONObject("review_explanation")
    if (raw != null) {
        return ReviewGuide(
            raw.str("code").ifBlank { code }, raw.str("stage"), raw.str("cause"),
            raw.str("state"), raw.str("next"),
        )
    }
    if (code.isBlank()) return null
    return reviewGuideFor(code, status, row.str("destination_label"))
}

internal fun parseIntakeRecords(body: JSONObject): List<IntakeRecord> =
    (body.optJSONArray("records") ?: throw ProtocolError()).objects().mapNotNull(::parseIntakeRecord)

internal fun correctionBody(route: String, kind: String? = null, note: String = ""): JSONObject =
    JSONObject().put("target_route", route).put("learn_hint", true).also { body ->
        note.trim().takeIf { it.isNotEmpty() }?.let { body.put("note", it) }
    }

/** A 404 means this server does not offer the ledger (or the row is gone): callers get null, not an error. */
private inline fun <T> absent(block: () -> T): T? = try {
    block()
} catch (failure: RequestError) {
    if (failure.status != 404) throw failure
    null
}

internal suspend fun MobileClient.intakeRecords(reviewOnly: Boolean): List<IntakeRecord>? = absent {
    val query = buildMap {
        put("limit", INTAKE_LIMIT.toString())
        if (reviewOnly) put("status", "needs_review")
    }
    val reply = get(CLIP_INTAKE, query)
    if (reply.offline) throw IOException()
    parseIntakeRecords(reply.obj())
}

/** False when the server no longer has the record. */
internal suspend fun MobileClient.correctIntake(id: String, route: String, kind: String? = null, note: String = ""): Boolean =
    absent {
        val reply = send("POST", "$CLIP_INTAKE/" + segment(id) + "/correct", correctionBody(route, kind, note))
        if (reply.offline) throw IOException()
        true
    } ?: false

/** 再試行の追加指示は、原本や訂正学習には混ぜず、この一回だけに付ける。 */
internal fun retryBody(instruction: String = ""): JSONObject =
    JSONObject().put("quality", "high").also { body ->
        instruction.trim().takeIf { it.isNotEmpty() }?.let { body.put("note", it) }
    }

/** False when the server no longer has the record. 保存済みの記録はサーバー側で再処理しない。 */
internal suspend fun MobileClient.retryIntake(id: String, instruction: String = ""): Boolean = absent {
    val reply = send("POST", "$CLIP_INTAKE/" + segment(id) + "/retry", retryBody(instruction),
        idempotencyKey = "clip-intake-retry-$id")
    if (reply.offline) throw IOException()
    true
} ?: false

/** AoiDotsへの依頼チャットID。同じ受付IDではサーバー側でも1件だけに紐付く。 */
internal suspend fun MobileClient.requestIntakeAoidots(id: String, note: String = ""): String? = absent {
    val body = JSONObject().also { out ->
        note.trim().takeIf { it.isNotEmpty() }?.let { out.put("note", it) }
    }
    val reply = send("POST", "$CLIP_INTAKE/" + segment(id) + "/aoidots-request", body,
        idempotencyKey = "clip-intake-aoidots-$id")
    if (reply.offline) throw IOException()
    reply.obj().stringOrNull("chat_id")
}

/** The fixed operation key keeps a repeated tap from asking for a second task. */
internal suspend fun MobileClient.createIntakeTask(id: String, candidate: Int): Boolean = absent {
    val reply = send("POST", "$CLIP_INTAKE/" + segment(id) + "/create-task",
        JSONObject().put("index", candidate), idempotencyKey = "clip-intake-task-$id-$candidate")
    if (reply.offline) throw IOException()
    true
} ?: false
