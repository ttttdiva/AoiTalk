package com.aoitalk.mobile.docs

import android.net.Uri
import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.time.LocalDate

internal const val PERSONAL_DOCUMENTS = "/api/personal-documents"
internal const val DOCUMENT_FILES = 32
internal const val RECEIPT_LIMIT = 50

internal data class DocumentDrive(
    val configured: Boolean, val connected: Boolean, val email: String?, val folder: String?,
    val archiveId: String?, val enabled: Boolean, val lastSync: String?, val syncStatus: String,
    val stored: Int, val failed: Int, val waiting: Int, val excluded: Int, val trashed: Int,
)

internal data class DocumentReceipt(
    val id: String, val name: String, val status: String, val replacement: Boolean, val duplicate: Boolean,
    val error: String?, val topicId: String?, val preserved: Boolean, val ocrStatus: String?,
    val unreadPages: List<Int>, val trashStatus: String, val trashReason: String?, val updated: String,
) {
    val canImport: Boolean get() = status in setOf("failed", "missing", "excluded")
}

internal data class DocumentReceipts(val items: List<DocumentReceipt>, val more: Boolean)

internal data class DocumentFollowup(
    val id: String, val topicId: String, val title: String, val name: String, val kind: String,
    val fieldLabel: String, val suggestedDate: String, val printedDate: String, val page: Int,
    val basis: String, val action: String, val status: String,
) {
    /** A date printed on the document is never presented as AoiTalk's own suggestion, or the reverse. */
    val kindLabel: String get() = if (kind == "printed_deadline") "書類に記載の期限" else "再確認の提案"
}

private fun JSONObject.flag(key: String): Boolean = opt(key) as? Boolean ?: throw ProtocolError()
private fun JSONObject.count(key: String): Int = (opt(key) as? Number)?.toInt()?.takeIf { it >= 0 } ?: throw ProtocolError()
private fun JSONObject.required(key: String): String = opt(key) as? String ?: throw ProtocolError()
private fun JSONObject.optional(key: String): String? = if (isNull(key)) null else required(key)
private fun JSONObject.identifier(key: String): String = privateId(required(key)) ?: throw ProtocolError()
private fun JSONObject.day(key: String): String =
    required(key).also { if (runCatching { LocalDate.parse(it) }.isFailure) throw ProtocolError() }

internal fun parseDrive(data: JSONObject) = DocumentDrive(
    data.flag("configured"), data.flag("connected"), data.optional("email"), data.optional("folder_name"),
    if (data.isNull("archive_node_id")) null else data.identifier("archive_node_id"),
    data.flag("enabled"), data.optional("last_sync_at"), data.required("sync_status"),
    data.count("stored"), data.count("failed"), data.count("waiting"), data.count("excluded"), data.count("trashed"),
)

internal fun parseDocumentReceipt(row: JSONObject): DocumentReceipt {
    val unread = row.optJSONArray("unread_pages") ?: throw ProtocolError()
    return DocumentReceipt(
        row.identifier("id"), row.required("name"), row.required("status"), row.flag("replacement"),
        row.flag("duplicate"), row.optional("error_message"),
        if (row.isNull("topic_node_id")) null else row.identifier("topic_node_id"),
        row.flag("preserved"), row.optional("ocr_status"), List(unread.length()) { unread.getInt(it) },
        row.required("trash_status"), row.optional("trash_reason"), row.required("updated_at"),
    )
}

internal fun parseDocumentFollowup(row: JSONObject): DocumentFollowup {
    val kind = row.required("kind")
    if (kind != "printed_deadline" && kind != "suggested_recheck") throw ProtocolError()
    return DocumentFollowup(
        row.identifier("id"), row.identifier("topic_node_id"), row.required("document_title"),
        row.required("document_name"), kind, row.required("field_label"), row.day("suggested_date"),
        row.day("printed_date"), row.count("page_index"), row.required("basis"), row.required("action"),
        row.required("status"),
    )
}

internal fun driveSyncLabel(status: String): String = when (status) {
    "idle", "ok" -> ""
    "partial" -> "一部の書類を取り込めていません。"
    "reauthorization_required" -> "Driveの接続が失効しています。"
    "drive_permission_or_api_disabled" -> "Driveの権限またはAPI設定を確認してください。"
    else -> "前回の同期はDriveに接続できませんでした。"
}

internal fun receiptStatusLabel(status: String): String = when (status) {
    "excluded" -> "対象外（取込開始前からあったファイル）"
    "pending" -> "取込待ち"
    "importing" -> "取込中"
    "stored" -> "保存済み"
    "failed" -> "失敗"
    "missing" -> "Driveで変更・削除"
    else -> status
}

/** Page preservation and text reading are separate facts; one never implies the other. */
internal fun preservationLabel(receipt: DocumentReceipt): String =
    if (receipt.preserved) "全ページ保全：確認済み" else "全ページ保全：未確認"

internal fun readingLabel(receipt: DocumentReceipt): String {
    val pages = receipt.unreadPages.joinToString("・")
    val suffix = if (pages.isEmpty()) "" else "（未読 " + pages + "頁）"
    return "文字の読取：" + when (receipt.ocrStatus) {
        "complete" -> if (pages.isEmpty()) "全ページ" else "一部$suffix"
        "partial" -> "一部$suffix"
        "none" -> "読み取れていません$suffix"
        "unsupported" -> "していません"
        null -> "未実施"
        else -> "未確認$suffix"
    }
}

internal fun trashLabel(receipt: DocumentReceipt): String? {
    val reason = when (receipt.trashReason) {
        null -> ""
        "trash_scope_required" -> "削除の許可がありません"
        "not_stored" -> "保存が完了していません"
        "preexisting_file" -> "取り込み開始前からあったファイル"
        "stored_copy_ambiguous" -> "保存先を1つに特定できません"
        "docs_unreadable" -> "Docsから開けません"
        "ocr_incomplete" -> "文字の読取が不完全です"
        "stored_copy_mismatch" -> "保存物が原本と一致しません"
        "drive_file_missing" -> "Drive側にありません"
        "drive_file_changed" -> "Drive側で内容が変わりました"
        "drive_file_moved" -> "Drive側で移動されました"
        "drive_cannot_trash" -> "このファイルは削除できません"
        "precondition_unsupported" -> "競合を防げないため中止しました"
        "trash_not_applied" -> "移動を確認できません"
        "already_trashed" -> "先にゴミ箱に入っていました"
        else -> "条件を確認できません"
    }
    val state = when (receipt.trashStatus) {
        "none" -> return null
        "pending" -> "移動待ち"
        "trashing" -> "移動を確認中"
        "trashed" -> "移動済み"
        "blocked" -> "移動していません"
        else -> receipt.trashStatus
    }
    return "Driveのゴミ箱：" + state + if (reason.isEmpty()) "" else "（$reason）"
}

internal fun documentFailure(error: Throwable): String = when ((error as? RequestError)?.detail) {
    "not_connected", "reauthorization_required" -> "Driveに接続されていません。"
    "receipt_other_folder" -> "現在の取込フォルダの記録ではありません。"
    "receipt_not_found" -> "記録が見つかりません。"
    "drive_unavailable", "drive_download_failed" -> "Driveに接続できませんでした。"
    "drive_permission_or_api_disabled" -> "Driveの権限またはAPI設定を確認してください。"
    else -> (error as? RequestError)?.detail?.takeIf { detail -> detail.any { it.code > 0x3000 } }
        ?: failureMessage(error)
}

/** The ordinary clip request for one document: the uploads are its pages, in the chosen order. */
internal fun documentRequest(uploads: List<String>, archiveId: String, skipRecognition: Boolean): JSONObject =
    JSONObject().put("source", "").put("upload_ids", JSONArray(uploads)).put("target_node_id", archiveId)
        .put("skip_image_recognition", skipRecognition).put("enable_external_research", false)
        .put("quality", "auto").put("detail_level", "brief")

/**
 * The signed-in account's scanned documents. Every response stays in memory;
 * nothing is cached, queued or written to the device except the existing clip
 * receipt ticket that lets an unconfirmed upload be checked with the same ID.
 */
internal class PersonalDocuments(private val client: MobileClient, private val journal: ClipJournal) {
    private val actor = client.userId
    private val server = client.server
    private val permission = client.permissionRevision.value

    private fun checkAccess() {
        if (actor.isBlank() || client.userId != actor || client.server != server ||
            client.permissionRevision.value != permission) throw RequestError(403)
        if (!client.online.value) throw IOException()
    }

    private suspend fun read(path: String, query: Map<String, String> = emptyMap()): JSONObject {
        checkAccess()
        val reply = client.get(path, query)
        checkAccess()
        if (reply.offline) throw IOException()
        return reply.obj()
    }

    private suspend fun post(path: String, body: JSONObject? = null): JSONObject {
        checkAccess()
        val reply = client.send("POST", path, body)
        checkAccess()
        if (reply.offline) throw ProtocolError()
        return reply.obj()
    }

    suspend fun drive(): DocumentDrive = parseDrive(read("$PERSONAL_DOCUMENTS/drive/settings"))

    suspend fun followups(): List<DocumentFollowup> =
        read("$PERSONAL_DOCUMENTS/followups", mapOf("status" to "open"))
            .getJSONArray("items").objects().map(::parseDocumentFollowup)

    suspend fun receipts(offset: Int): DocumentReceipts {
        val page = read("$PERSONAL_DOCUMENTS/drive/receipts",
            mapOf("limit" to RECEIPT_LIMIT.toString(), "offset" to offset.toString()))
        return DocumentReceipts(page.getJSONArray("items").objects().map(::parseDocumentReceipt), page.flag("has_more"))
    }

    /** Creates the task only for this explicit decision; the server returns the same task on a repeat. */
    suspend fun accept(followup: DocumentFollowup, date: LocalDate) {
        val saved = parseDocumentFollowup(post("$PERSONAL_DOCUMENTS/followups/" + segment(followup.id) + "/accept",
            JSONObject().put("on_date", date.toString())))
        if (saved.id != followup.id || saved.status != "accepted") throw ProtocolError()
    }

    suspend fun dismiss(followup: DocumentFollowup) {
        val saved = parseDocumentFollowup(post("$PERSONAL_DOCUMENTS/followups/" + segment(followup.id) + "/dismiss"))
        if (saved.id != followup.id || saved.status != "dismissed") throw ProtocolError()
    }

    suspend fun retry(receipt: DocumentReceipt): DocumentReceipt {
        val saved = parseDocumentReceipt(post("$PERSONAL_DOCUMENTS/drive/receipts/" + segment(receipt.id) + "/retry"))
        if (saved.id != receipt.id) throw ProtocolError()
        return saved
    }

    /**
     * One selection is one document, in this order. It goes through the same
     * upload and clip job path as Docs, targeting the owner's document archive.
     */
    suspend fun prepare(files: List<Uri>, archiveId: String, skipRecognition: Boolean): ClipDraft {
        require(files.size in 1..DOCUMENT_FILES)
        checkAccess()
        client.requireLegacyActor()
        val page = client.browse(archiveId, null)
        if (page.offline || page.parent?.add != true) throw RequestError(403)
        val uploads = files.map { uri ->
            checkAccess()
            val file = client.upload("$DOCS/ingest/uploads", uri, "files").rows("uploads").single()
            privateId(file.stringOrNull("upload_id")) ?: throw ProtocolError()
        }
        checkAccess()
        val data = documentRequest(uploads, archiveId, skipRecognition)
        return ClipDraft(ticketFor(newId(), actor, server, data, null, null), data)
    }

    suspend fun submit(draft: ClipDraft): Receipt = journal.submit(draft)

    /** Unconfirmed uploads of documents only; other clip drafts stay in Docs. */
    suspend fun unconfirmed(archiveId: String): List<ClipTicket> = journal.pending().filter { it.target == archiveId }
}
