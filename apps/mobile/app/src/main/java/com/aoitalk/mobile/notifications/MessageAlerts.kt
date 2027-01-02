package com.aoitalk.mobile.notifications

import android.annotation.SuppressLint
import android.app.Notification
import android.app.PendingIntent
import android.app.Person
import android.content.Context
import android.content.Intent
import android.os.Bundle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.Attachment
import com.aoitalk.mobile.chat.isAttachmentImage
import com.aoitalk.mobile.chat.threadPath
import com.aoitalk.mobile.chat.timeOf
import com.aoitalk.mobile.chat.transcript
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONArray
import org.json.JSONObject
import java.time.Instant
import java.util.UUID

private const val MESSAGE_TAG = "chat.message."
private const val EXTRA_PUBLIC_SENDER = "aoitalk.public.sender"
private const val MAX_ROOM_PREVIEWS = 8
private const val TITLE_SEPARATOR = " — "
internal val Owner.inboxKey get() = "chat:messages:$scope:$generation:$version"

internal data class MessageAlert(
    val id: String, val room: String, val title: String, val message: String, val created: Long?,
    val messageId: String? = null, val senderName: String? = null, val roomTitle: String? = null,
) {
    val displaySender: String
        get() = senderName?.trim()?.takeIf { it.isNotEmpty() }
            ?: title.substringBefore(TITLE_SEPARATOR).trim().ifBlank { title }

    val displayRoomTitle: String?
        get() = roomTitle?.trim()?.takeIf { it.isNotEmpty() }
            ?: title.substringAfter(TITLE_SEPARATOR, "").trim().ifBlank { null }

    companion object {
        fun event(event: JSONObject): MessageAlert? {
            val data = event.optJSONObject("data") ?: event
            if ((data.stringOrNull("type") ?: event.stringOrNull("type")) != "chat.notify") return null
            val row = data.optJSONObject("notification") ?: return null
            return parse(row, row.stringOrNull("conversation_id"), row)
        }

        fun unread(row: JSONObject): MessageAlert? {
            if (row.opt("notification_type") != "conversation_message") return null
            val payload = row.optJSONObject("payload")
            return parse(row, payload?.stringOrNull("session_id"), payload)?.takeIf { it.created != null }
        }

        private fun parse(row: JSONObject, room: String?, meta: JSONObject?): MessageAlert? {
            val id = row.stringOrNull("id") ?: return null
            if (room == null || runCatching { segment(room); segment(id) }.isFailure) return null
            val messageId = meta?.stringOrNull("message_id") ?: row.stringOrNull("message_id")
            return MessageAlert(
                id = id,
                room = room,
                title = row.stringOrNull("title") ?: return null,
                message = row.stringOrNull("message") ?: return null,
                created = timeOf(row.stringOrNull("created_at") ?: row.stringOrNull("scheduled_for"))?.toEpochMilli(),
                messageId = messageId?.takeIf { runCatching { segment(it) }.isSuccess },
                senderName = meta?.stringOrNull("sender_display_name") ?: row.stringOrNull("sender_display_name"),
                roomTitle = meta?.stringOrNull("session_title") ?: row.stringOrNull("session_title"),
            )
        }
    }
}

/** Build the notification body text from a fetched conversation message, or null to fall back. */
internal fun formatMessagePreview(text: String, attachments: List<Attachment>): String? {
    val body = text.trim()
    if (body.isNotEmpty()) return body.take(400)
    if (attachments.isEmpty()) return null
    val images = attachments.count { isAttachmentImage(it.name, it.type) }
    val files = attachments.filterNot { isAttachmentImage(it.name, it.type) }
    return when {
        files.isEmpty() -> if (images == 1) "画像を送りました" else "画像を${images}枚送りました"
        images == 0 -> files.first().name + if (files.size > 1) " ほか${files.size - 1}件" else ""
        else -> files.first().name + " ほか"
    }
}

internal data class InboxPreview(
    val id: String,
    val sender: String,
    val text: String,
    val timestamp: Long,
    val senderKey: String? = null,
) {
    fun json(): JSONObject = JSONObject()
        .put("id", id)
        .put("sender", sender)
        .put("text", text)
        .put("timestamp", timestamp)
        .apply { if (!senderKey.isNullOrBlank()) put("sender_key", senderKey) }

    companion object {
        fun decode(value: JSONObject): InboxPreview? {
            val id = value.stringOrNull("id") ?: return null
            val sender = value.stringOrNull("sender") ?: return null
            val text = value.stringOrNull("text") ?: return null
            val timestamp = value.optLong("timestamp", -1L).takeIf { it >= 0L } ?: return null
            return InboxPreview(id, sender, text, timestamp, value.stringOrNull("sender_key"))
        }
    }
}

internal enum class AlertAction { Ignore, Read, Post }

/** The first poll can be minutes after enabling notifications. Keep its starting
 * time, and use delivery IDs (not message IDs) across live and polling paths. */
internal class MessageInbox(val json: JSONObject) {
    private fun field(name: String) = json.optJSONObject(name) ?: JSONObject().also { json.put(name, it) }
    private val seen = field("seen")
    private val opened = field("opened")
    private val tokens = field("tokens")
    private val pending = field("read")
    private val recent = field("recent")

    fun markThrough(room: String, now: Long) {
        opened.put(room, maxOf(now, opened.optLong(room)))
    }

    fun enter(room: String, now: Long) {
        markThrough(room, now)
        tokens.remove(room)
        recent.remove(room)
    }

    fun isOpened(room: String, created: Long?): Boolean =
        created != null && created <= opened.optLong(room, -1)

    fun recordRecent(room: String, entry: InboxPreview) {
        val current = recent(room).filterNot { it.id == entry.id } + entry
        val trimmed = current.takeLast(MAX_ROOM_PREVIEWS)
        recent.put(room, JSONArray().apply { trimmed.forEach { put(it.json()) } })
    }

    fun recent(room: String): List<InboxPreview> =
        recent.optJSONArray(room)?.objects()?.mapNotNull(InboxPreview::decode).orEmpty()

    fun forget(room: String, messageId: String): Boolean {
        val current = recent(room)
        val filtered = current.filterNot { it.id == messageId }
        val changed = filtered.size != current.size
        if (changed) {
            if (filtered.isEmpty()) recent.remove(room)
            else recent.put(room, JSONArray().apply { filtered.forEach { put(it.json()) } })
        }
        pending.remove(messageId)
        return changed
    }

    fun token(room: String): String = tokens.stringOrNull(room) ?: UUID.randomUUID().toString().also { tokens.put(room, it) }
    fun resolve(token: String) = tokens.keys().asSequence().firstOrNull { tokens.opt(it) == token }
    fun decide(row: MessageAlert, current: String?, allowed: Boolean): AlertAction {
        if (row.room == current || pending.has(row.id) || isOpened(row.room, row.created)) {
            pending.put(row.id, true)
            seen.put(row.id, true)
            return AlertAction.Read
        }
        if (!allowed || seen.has(row.id) || (row.created != null && row.created < json.getLong("since"))) {
            return AlertAction.Ignore
        }
        seen.put(row.id, true)
        return AlertAction.Post
    }

    fun acknowledged(id: String) { pending.remove(id) }

    // Keep every outstanding delivery and a tail for callbacks already in flight.
    fun compact(unread: Set<String>) {
        val retired = seen.keys().asSequence().filterNot { it in unread || pending.has(it) }.toList()
        retired.dropLast(256).forEach(seen::remove)
    }
}

internal fun Context.clearChats() {
    clearQuestions()
    val manager = notificationManager()
    manager.activeNotifications.filter { it.tag?.startsWith(MESSAGE_TAG) == true }.forEach { manager.cancel(it.tag, it.id) }
}

internal object MessageAlerts {
    private val polling = Mutex()
    @Volatile private var visible: Pair<Owner, String>? = null

    fun initialize(store: MemoryStore, actor: Owner) {
        edit(store, actor) { }
    }

    private fun <T> edit(store: MemoryStore, actor: Owner, action: (MessageInbox) -> T): T =
        store.transaction { db ->
            check(owner(store) == actor)
            val saved = store.load(actor.inboxKey)
            if (saved == null) db.rawQuery("SELECT 1 FROM objects WHERE slot=? LIMIT 1", arrayOf(actor.inboxKey))
                .use { check(!it.moveToFirst()) }
            val old = saved?.toString()
            val box = MessageInbox(saved ?: JSONObject().put("since", System.currentTimeMillis()))
            val result = action(box)
            if (old != box.json.toString()) store.store(actor.inboxKey, box.json)
            result
        }

    suspend fun open(client: AuthenticatedClient, token: String, open: (String) -> Unit): Boolean {
        val revision = client.permissionRevision.value
        val room = withContext(Dispatchers.IO) {
            val actor = owner(client.store)?.takeIf { it.scope == client.scope && it.version == client.account.sessionVersion }
                ?: return@withContext null
            client.store.load(actor.inboxKey)?.let { MessageInbox(it).resolve(token) }
        } ?: return false
        if (client.permissionRevision.value == revision) open("chat/$room")
        return true
    }

    fun dismissDeleted(context: Context, account: ChatAccount, room: String, messageId: String) {
        context.notificationManager().cancel(MESSAGE_TAG + room, 1)
        account.screenScope?.launch(Dispatchers.IO) {
            runCatching { edit(account.client.store, account.actor) { it.forget(room, messageId) } }
        } ?: run {
            runCatching { edit(account.client.store, account.actor) { it.forget(room, messageId) } }
        }
    }

    fun enter(context: Context, account: ChatAccount, room: String) {
        val now = System.currentTimeMillis()
        visible = account.actor to room
        context.notificationManager().cancel(MESSAGE_TAG + room, 1)
        account.screenScope?.launch(Dispatchers.IO) {
            try {
                edit(account.client.store, account.actor) { it.enter(room, now) }
                context.notificationManager().cancel(MESSAGE_TAG + room, 1)
                sync(context, account)
            } catch (_: Exception) {
                ensureActive() // Retry outstanding reads on reconnect or the periodic check.
            }
        }
    }

    fun leave(account: ChatAccount, room: String) {
        if (visible != (account.actor to room)) return
        val now = System.currentTimeMillis()
        visible = null
        account.screenScope?.launch(Dispatchers.IO) {
            runCatching { edit(account.client.store, account.actor) { it.markThrough(room, now) } }
        }
    }

    @SuppressLint("MissingPermission")
    fun visibility(context: Context, hide: Boolean) {
        val manager = context.notificationManager()
        for (item in manager.activeNotifications) {
            if (item.tag?.startsWith(MESSAGE_TAG) != true) continue
            val visibility = if (hide) Notification.VISIBILITY_PRIVATE else Notification.VISIBILITY_PUBLIC
            val needsUpdate = item.notification.visibility != visibility ||
                (hide && item.notification.publicVersion == null) ||
                (!hide && item.notification.publicVersion != null)
            if (!needsUpdate) continue
            val builder = Notification.Builder.recoverBuilder(context, item.notification).setOnlyAlertOnce(true)
            if (hide) {
                val sender = item.notification.extras.getString(EXTRA_PUBLIC_SENDER)
                    ?: item.notification.extras.getCharSequence(Notification.EXTRA_TITLE)?.toString()
                        ?.substringBefore(TITLE_SEPARATOR)?.trim()?.ifBlank { null }
                    ?: "AoiTalk"
                builder.applyLockScreenPrivacy(context, MESSAGES, true, sender, HIDDEN_MESSAGE_TEXT)
            } else {
                builder.applyLockScreenPrivacy(context, MESSAGES, false, "", HIDDEN_MESSAGE_TEXT)
            }
            manager.notify(item.tag, item.id, builder.build())
        }
    }

    suspend fun sync(context: Context, account: ChatAccount) = withContext(Dispatchers.IO) {
        polling.withLock {
            val rows = account.client.get("/api/notifications", mapOf("unread_only" to "true")).array()
                .objects().mapNotNull(MessageAlert::unread)
            deliver(context, account, rows.asReversed(), polling = true)
        }
    }

    suspend fun receive(context: Context, account: ChatAccount, row: MessageAlert) = withContext(Dispatchers.IO) {
        deliver(context, account, listOf(row), polling = false)
    }

    private suspend fun deliver(
        context: Context,
        account: ChatAccount,
        rows: List<MessageAlert>,
        polling: Boolean,
    ) {
        val store = account.client.store
        val (reads, postsByRoom) = edit(store, account.actor) { box ->
            val options = ChatOptions.read(store.load(account.actor.settingsKey))
            val allowed = options.mode != ReceiveMode.Off && context.chatAllowed(MESSAGES)
            val reads = mutableListOf<String>()
            val posts = linkedMapOf<String, MutableList<MessageAlert>>()
            for (row in rows) {
                val room = visible?.takeIf { it.first == account.actor }?.second
                when (box.decide(row, room, allowed)) {
                    AlertAction.Read -> reads.add(row.id)
                    AlertAction.Post -> posts.getOrPut(row.room) { mutableListOf() }.add(row)
                    AlertAction.Ignore -> Unit
                }
            }
            if (polling) box.compact(rows.mapTo(mutableSetOf()) { it.id })
            reads to posts
        }
        if (postsByRoom.isNotEmpty()) {
            val resolved = postsByRoom.mapValues { (room, alerts) ->
                resolvePreviews(account.client, room, alerts)
            }
            edit(store, account.actor) { box ->
                val options = ChatOptions.read(store.load(account.actor.settingsKey))
                if (options.mode != ReceiveMode.Off && context.chatAllowed(MESSAGES)) {
                    for ((room, alerts) in postsByRoom) {
                        if (visible?.takeIf { it.first == account.actor }?.second == room) continue
                        val previews = resolved[room].orEmpty()
                        var added = false
                        var roomTitle: String? = null
                        for ((alert, preview) in alerts.zip(previews)) {
                            if (box.isOpened(room, alert.created)) continue
                            box.recordRecent(room, preview)
                            roomTitle = alert.displayRoomTitle ?: roomTitle
                            added = true
                        }
                        if (added) {
                            val entries = box.recent(room)
                            if (entries.isNotEmpty()) post(context, room, roomTitle, entries, box.token(room), options.hide)
                        }
                    }
                }
            }
        }
        acknowledge(account.client, account.actor, reads)
    }

    private suspend fun resolvePreviews(
        client: AuthenticatedClient,
        room: String,
        alerts: List<MessageAlert>,
    ): List<InboxPreview> {
        val targetIds = alerts.mapNotNullTo(mutableSetOf()) { it.messageId }
        val lines = if (targetIds.isEmpty()) emptyMap() else try {
            val minCreated = alerts.mapNotNull { it.created }.minOrNull()
                ?.takeIf { alerts.all { alert -> alert.created != null } }
            val query = if (minCreated != null) mapOf("since" to Instant.ofEpochMilli(minCreated - 60_000L).toString())
                else emptyMap()
            val first = transcript(client.get(threadPath(room) + "/messages", query).obj(), room).associateBy { it.id }
            if (query.isNotEmpty() && targetIds.any { it !in first }) {
                transcript(client.get(threadPath(room) + "/messages").obj(), room).associateBy { it.id }
            } else first
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (_: Exception) {
            emptyMap()
        }
        val now = System.currentTimeMillis()
        return alerts.map { alert ->
            val line = alert.messageId?.let(lines::get)
            val text = line?.let { formatMessagePreview(it.text, it.attachments) } ?: alert.message
            val sender = line?.author?.trim()?.takeIf { it.isNotEmpty() } ?: alert.displaySender
            InboxPreview(
                id = alert.id,
                sender = sender,
                text = text,
                timestamp = alert.created ?: now,
                senderKey = line?.senderId?.takeIf { it.isNotBlank() },
            )
        }
    }

    private suspend fun acknowledge(client: AuthenticatedClient, actor: Owner, ids: List<String>) {
        if (ids.isEmpty()) return
        val done = mutableListOf<String>()
        for (id in ids) {
            try {
                val reply = client.send("POST", "/api/notifications/" + segment(id) + "/read").obj()
                if (reply.opt("id") == id && reply.stringOrNull("read_at") != null) done.add(id)
            } catch (e: RequestError) {
                if (e.status != 404) throw e
                done.add(id)
            }
        }
        edit(client.store, actor) { box -> done.forEach(box::acknowledged) }
    }

    @SuppressLint("MissingPermission")
    private fun post(
        context: Context,
        room: String,
        roomTitle: String?,
        entries: List<InboxPreview>,
        token: String,
        hide: Boolean,
    ) {
        context.chatChannels()
        val latest = entries.last()
        val me = Person.Builder().setName("あなた").build()
        val style = Notification.MessagingStyle(me)
        if (!roomTitle.isNullOrBlank() && roomTitle != latest.sender) {
            style.setConversationTitle(roomTitle).setGroupConversation(true)
        } else {
            style.setGroupConversation(false)
        }
        for (entry in entries) {
            val person = Person.Builder()
                .setName(entry.sender)
                .apply { setKey(entry.senderKey ?: entry.sender) }
                .build()
            style.addMessage(entry.text, entry.timestamp, person)
        }
        val title = if (!roomTitle.isNullOrBlank()) "${latest.sender}$TITLE_SEPARATOR$roomTitle" else latest.sender
        val intent = Intent(context, MainActivity::class.java).setAction(OPEN_REMINDER + token)
        val message = Notification.Builder(context, MESSAGES)
            .setSmallIcon(R.drawable.ic_task_reminder)
            .setCategory(Notification.CATEGORY_MESSAGE)
            .setContentTitle(title)
            .setContentText(latest.text)
            .setStyle(style)
            .setWhen(latest.timestamp)
            .setShowWhen(true)
            .addExtras(Bundle().apply { putString(EXTRA_PUBLIC_SENDER, latest.sender) })
            .applyLockScreenPrivacy(context, MESSAGES, hide, latest.sender, HIDDEN_MESSAGE_TEXT)
            .setContentIntent(PendingIntent.getActivity(context, 0, intent, PendingIntent.FLAG_IMMUTABLE))
            .setAutoCancel(true)
            .setOnlyAlertOnce(false)
            .build()
        context.notificationManager().notify(MESSAGE_TAG + room, 1, message)
    }
}
