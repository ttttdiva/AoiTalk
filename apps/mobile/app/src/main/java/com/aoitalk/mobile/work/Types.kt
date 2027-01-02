package com.aoitalk.mobile.work

import com.aoitalk.mobile.modelDisabled
import org.json.JSONArray
import org.json.JSONObject

// Keep the complete wire object for encrypted snapshots and references sent back unchanged.
internal open class Record(val json: JSONObject) {
    protected fun <T> requiredList(key: String, read: (JSONObject) -> T): List<T> =
        json.getJSONArray(key).let { a -> List(a.length()) { read(a.getJSONObject(it)) } }

    protected fun <T> list(key: String, read: (JSONObject) -> T): List<T> =
        json.optJSONArray(key)?.let { a -> List(a.length()) { read(a.getJSONObject(it)) } }.orEmpty()

    protected fun strings(key: String) =
        json.optJSONArray(key)?.let { a -> List(a.length()) { a.getString(it) } }.orEmpty()
}

internal class AoidotsAttachment(json: JSONObject) : Record(json) {
    val name = json.getString("name")
    val path = json.getString("path")
    val size = if (json.isNull("size")) null else json.getLong("size")
    val mimeType = json.opt("mime_type") as? String
}

internal class Ref(json: JSONObject) : Record(json) {
    val label = json.getString("label")
    val quote = json.opt("quote") as? String
    val kind = json.getString("kind")
    val madeId = json.opt("made_id") as? String
    val path = json.opt("path") as? String
    val side = json.opt("side") as? String
    val line = if (json.isNull("line")) null else json.getInt("line")
    val end = if (json.isNull("end")) null else json.getInt("end")
    val nodeId = json.opt("node_id") as? String
    val taskId = json.opt("task_id") as? String
    val area = json.optJSONArray("area")?.let { a -> List(a.length()) { a.getDouble(it) } }
    val own = json.opt("own") as? Boolean
    val route = json.opt("route") as? String
    val component = json.opt("component") as? String
    val source = json.opt("source") as? String
    val selector = json.opt("selector") as? String
    val text = json.opt("text") as? String
    val box = json.optJSONArray("box")?.let { a -> List(a.length()) { a.getDouble(it) } }
    val window = json.optJSONArray("window")?.let { a -> List(a.length()) { a.getDouble(it) } }
    val picture = json.opt("picture") as? String
    val chatId = json.opt("chat_id") as? String
    val messageId = json.opt("message_id") as? String
    val url = json.opt("url") as? String
}

internal class PassedOver(json: JSONObject) : Record(json) {
    val name = json.getString("name")
    val reason = json.getString("reason")
}

internal class ChatMember(json: JSONObject) : Record(json) {
    val id = json.getString("id")
    val handle = json.getString("handle")
    val kind = json.getString("kind")
    val logo = json.optString("logo", "")
    val label = json.getString("label")
    val model = json.opt("model") as? String
    val assignee = json.opt("assignee") as? String
    val wantedModel = json.opt("wanted_model") as? String
    val lead = json.optBoolean("lead", false)
    val purpose = json.optString("purpose", "")
    val state = json.getString("state")
    val runId = json.opt("run_id") as? String
    val doing = json.opt("doing") as? String
    val waitsUntil = json.opt("waits_until") as? String
    val error = json.opt("error") as? String
    val hears = json.optString("hears", "after")
    val turns = json.optInt("turns", 0)
    val unread = json.optInt("unread", 0)
    val named = json.optBoolean("named", false)
    val chosenBy = json.opt("chosen_by") as? String
    val passedOver = list("passed_over", ::PassedOver)
    val folder = json.opt("folder") as? String
    val branch = json.opt("branch") as? String
}

internal class ChatFace(json: JSONObject) : Record(json) {
    val label = json.optString("label", "")
    val handle = json.getString("handle")
    val logo = json.optString("logo", "")
    val state = json.getString("state")
}

internal open class ChatRow(json: JSONObject) : Record(json) {
    val id = json.getString("id")
    val paused = json.optBoolean("paused")
    val unavailable = json.optBoolean("unavailable")
    val cardId = json.getString("card_id")
    val title = json.getString("title")
    val status = json.getString("status")
    val line = json.optString("line", "")
    val members = list("members", ::ChatFace)
    val asks = json.optInt("asks", 0)
    val unread = json.optBoolean("unread", false)
    val pinned = json.optBoolean("pinned", false)
    val priority = json.optInt("priority", 0)
    val source = json.optString("source", "")
    val taskId = json.opt("task_id") as? String
    val projectId = json.opt("project_id") as? String
    val projectName = json.opt("project_name") as? String
    val waitsUntil = json.opt("waits_until") as? String
    val createdAt = json.getString("created_at")
    val updatedAt = json.getString("updated_at")
    val finishedAt = json.opt("finished_at") as? String
}

internal class ChatList(json: JSONObject) : Record(json) {
    val chats = requiredList("chats", ::ChatRow)
    val more = json.optBoolean("more", false)
}

internal class ReplyTo(json: JSONObject) : Record(json) {
    val id = json.getString("id")
    val handle = json.getString("handle")
    val text = json.getString("text")
}

internal class Heard(json: JSONObject) : Record(json) {
    val memberId = json.getString("member_id")
    val state = json.getString("state")
}

internal class ChatMessage(json: JSONObject) : Record(json) {
    val id = json.getString("id")
    val at = json.getString("at")
    val kind = json.optString("kind", "say")
    val by = json.getString("by")
    val handle = json.optString("handle", "")
    val logo = json.optString("logo", "")
    val text = json.getString("text")
    val reads = list("reads", ::Heard)
    val replyTo = json.optJSONObject("reply_to")?.let(::ReplyTo)
    val refs = list("refs", ::Ref)
    val attachments = list("attachments", ::AoidotsAttachment)
    val made = strings("made")
    val askId = json.opt("ask_id") as? String
    val decisionId = json.opt("decision_id") as? String
    val model = json.opt("model") as? String
    val runId = json.opt("run_id") as? String
    val seconds = if (json.isNull("seconds")) null else json.getDouble("seconds")
    val tools = if (json.isNull("tools")) null else json.getInt("tools")
    val clientMessageId = json.opt("client_message_id") as? String
    val canWithdraw = json.optBoolean("can_withdraw", false)
}

internal class ChatMessages(
    val messages: List<ChatMessage>, val moreBefore: Boolean, val moreAfter: Boolean,
) {
    fun json(): JSONObject = JSONObject().put("messages", JSONArray(messages.map { it.json }))
        .put("more_before", moreBefore).put("more_after", moreAfter)

    constructor(json: JSONObject) : this(
        json.getJSONArray("messages").let { a -> List(a.length()) { ChatMessage(a.getJSONObject(it)) } },
        json.optBoolean("more_before", false), json.optBoolean("more_after", false),
    )
}

internal class ChatDecision(json: JSONObject) : Record(json) {
    val id = json.getString("id")
    val text = json.getString("text")
    val by = json.getString("by")
    val handle = json.optString("handle", "")
    val refs = list("refs", ::Ref)
    val at = json.getString("at")
}

internal class AskChoice(json: JSONObject) : Record(json) {
    val id = json.getString("id")
    val label = json.getString("label")
    val detail = json.optString("detail", "")
    val recommended = json.optBoolean("recommended", false)
}

internal class Ask(json: JSONObject) : Record(json) {
    val id = json.getString("id")
    val chatId = json.getString("chat_id")
    val chatTitle = json.getString("chat_title")
    val place = json.optString("place", "chat")
    val memberId = json.opt("member_id") as? String
    val handle = json.optString("handle", "")
    val kind = json.getString("kind")
    val folder = json.opt("folder") as? String
    val question = json.getString("question")
    val about = json.optString("about", "")
    val choices = list("choices", ::AskChoice)
    val url = json.opt("url") as? String
    val refs = list("refs", ::Ref)
    val state = json.getString("state")
    val version = json.getInt("version")
    val answer = json.opt("answer") as? String
    val choice = json.opt("choice") as? String
    val canReopen = json.optBoolean("can_reopen", false)
    val at = json.getString("at")
    val answeredAt = json.opt("answered_at") as? String
}

internal class Landed(json: JSONObject) : Record(json) {
    val branch = json.getString("branch")
    val commit = json.getString("commit")
    val liveAt = json.opt("live_at") as? String
    val error = json.opt("error") as? String
}

internal class Made(json: JSONObject) : Record(json) {
    val id = json.getString("id")
    val chatId = json.getString("chat_id")
    val chatTitle = json.getString("chat_title")
    val memberId = json.opt("member_id") as? String
    val handle = json.optString("handle", "")
    val messageId = json.opt("message_id") as? String
    val kind = json.getString("kind")
    val key = json.getString("key")
    val version = json.getInt("version")
    val versions = json.optInt("versions", 1)
    val title = json.getString("title")
    val summary = json.optString("summary", "")
    val unsure = json.opt("unsure") as? String
    val files = if (json.isNull("files")) null else json.getInt("files")
    val added = if (json.isNull("added")) null else json.getInt("added")
    val removed = if (json.isNull("removed")) null else json.getInt("removed")
    val path = json.opt("path") as? String
    val nodeId = json.opt("node_id") as? String
    val url = json.opt("url") as? String
    val mime = json.opt("mime") as? String
    val size = if (json.isNull("size")) null else json.getLong("size")
    val width = if (json.isNull("width")) null else json.getInt("width")
    val height = if (json.isNull("height")) null else json.getInt("height")
    val landed = json.optJSONObject("landed")?.let(::Landed)
    val undoState = json.opt("undo_state") as? String
    val undoError = json.opt("undo_error") as? String
    val canUndo = json.optBoolean("can_undo", false)
    val seen = json.optBoolean("seen", false)
    val at = json.getString("at")
}

internal class ChatDetail(json: JSONObject) : ChatRow(json) {
    val membersFull = list("members_full", ::ChatMember)
    val decisions = list("decisions", ::ChatDecision)
    val asksOpen = list("asks_open", ::Ask)
    val made = list("made", ::Made)
    val folder = json.opt("folder") as? String
    val branch = json.opt("branch") as? String
    val originId = json.opt("origin_id") as? String
    val local = json.optBoolean("local", false)
    val error = json.opt("error") as? String
    val lastMessageId = json.opt("last_message_id") as? String
}

internal data class ChatStart(
    val text: String = "",
    val clientMessageId: String,
    val title: String? = null,
    val taskId: String? = null,
    val projectId: String? = null,
    val folder: String? = null,
    val refs: List<Ref> = emptyList(),
    val attachments: List<AoidotsAttachment> = emptyList(),
    val assignee: String? = null,
    val model: String? = null,
) {
    fun json() = JSONObject().apply {
        put("text", text)
        put("client_message_id", clientMessageId)
        put("title", title)
        put("task_id", taskId)
        put("project_id", projectId)
        put("folder", folder)
        put("refs", JSONArray(refs.map { it.json }))
        put("attachments", JSONArray(attachments.map { it.json }))
        put("assignee", assignee)
        put("model", model)
    }
}

internal data class ChatPatch(
    val title: String? = null,
    val pinned: Boolean? = null,
    val priority: Int? = null,
    val read: Boolean? = null,
) {
    fun json() = JSONObject().apply {
        put("title", title)
        put("pinned", pinned)
        put("priority", priority)
        put("read", read)
    }
}

internal data class ChatSay(
    val text: String = "",
    val clientMessageId: String,
    val to: List<String> = emptyList(),
    val replyTo: String? = null,
    val refs: List<Ref> = emptyList(),
    val attachments: List<AoidotsAttachment> = emptyList(),
) {
    fun json() = JSONObject().apply {
        put("text", text)
        put("client_message_id", clientMessageId)
        put("to", JSONArray(to))
        put("reply_to", replyTo)
        put("refs", JSONArray(refs.map { it.json }))
        put("attachments", JSONArray(attachments.map { it.json }))
    }
}

internal data class MemberIn(
    val assignee: String,
    val model: String? = null,
    val purpose: String = "",
) {
    fun json() = JSONObject().apply {
        put("assignee", assignee)
        put("model", model)
        put("purpose", purpose)
    }
}

internal data class MemberPatch(
    val assignee: String? = null,
    val model: String? = null,
    val purpose: String? = null,
    val lead: Boolean? = null,
    val state: String? = null,
) {
    fun json() = JSONObject().apply {
        put("assignee", assignee)
        put("model", model)
        put("purpose", purpose)
        put("lead", lead)
        put("state", state)
    }
}

internal class MemberChoice(json: JSONObject) : Record(json) {
    val id = json.getString("id")
    val handle = json.getString("handle")
    val label = json.getString("label")
    val logo = json.optString("logo", "")
    val hears = json.optString("hears", "after")
    val backAt = json.opt("back_at") as? String
    val off = json.opt("off") as? String
    val disabled = json.modelDisabled
}

internal class ChatChoices(json: JSONObject) : Record(json) {
    val members = requiredList("members", ::MemberChoice)
    val models = requiredList("models", ::MemberChoice)
}

internal data class DecisionIn(
    val text: String,
    val refs: List<Ref> = emptyList(),
    val replaces: String? = null,
) {
    fun json() = JSONObject().apply {
        put("text", text)
        put("refs", JSONArray(refs.map { it.json }))
        put("replaces", replaces)
    }
}

internal class DidLine(json: JSONObject) : Record(json) {
    val at = json.opt("at") as? String
    val kind = json.getString("kind")
    val tool = json.optString("tool", "")
    val what = json.optString("what", "")
    val result = json.optString("result", "")
    val ok = json.optBoolean("ok", true)
}

internal class DidTurn(json: JSONObject) : Record(json) {
    val runId = json.getString("run_id")
    val memberId = json.opt("member_id") as? String
    val handle = json.optString("handle", "")
    val model = json.opt("model") as? String
    val state = json.getString("state")
    val reason = json.opt("reason") as? String
    val startedAt = json.getString("started_at")
    val endedAt = json.opt("ended_at") as? String
    val lines = list("lines", ::DidLine)
    val usage = strings("usage")
}

internal class DidMemory(json: JSONObject) : Record(json) {
    val label = listOf("title", "kind", "date").map { json.getString(it) }.filter(String::isNotBlank).joinToString("　")
    val text = json.getString("text")
}

internal class DidList(json: JSONObject) : Record(json) {
    val turns = requiredList("turns", ::DidTurn)
    val more = json.optBoolean("more", false)
    val skills = list("skills") { it.getString("name") }
    val learned = list("learned") { it.getString("name") }
    val memories = list("memories", ::DidMemory)
    val relatedTasks = list("related_tasks") { it.getString("id") to it.getString("title") }
    val lentTools = strings("lent_tools")
    val hasReferences = skills.isNotEmpty() || learned.isNotEmpty() || memories.isNotEmpty() ||
        relatedTasks.isNotEmpty() || lentTools.isNotEmpty()
}

internal class DiffLine(json: JSONObject) : Record(json) {
    val kind = json.getString("kind")
    val old = if (json.isNull("old")) null else json.getInt("old")
    val new = if (json.isNull("new")) null else json.getInt("new")
    val text = json.getString("text")
}

internal class DiffHunk(json: JSONObject) : Record(json) {
    val head = json.getString("head")
    val lines = requiredList("lines", ::DiffLine)
}

internal class DiffFile(json: JSONObject) : Record(json) {
    val path = json.getString("path")
    val oldPath = json.opt("old_path") as? String
    val change = json.getString("change")
    val added = json.optInt("added", 0)
    val removed = json.optInt("removed", 0)
    val binary = json.optBoolean("binary", false)
    val cut = json.optBoolean("cut", false)
    val memberId = json.opt("member_id") as? String
    val handle = json.optString("handle", "")
    val hunks = list("hunks", ::DiffHunk)
}

internal class Diff(json: JSONObject) : Record(json) {
    val madeId = json.getString("made_id")
    val base = json.getString("base")
    val head = json.getString("head")
    val files = requiredList("files", ::DiffFile)
}

internal class MadeList(json: JSONObject) : Record(json) {
    val made = requiredList("made", ::Made)
    val more = json.optBoolean("more", false)
}

internal data class AskAnswer(
    val version: Int,
    val choice: String? = null,
    val text: String = "",
    val attachments: List<AoidotsAttachment> = emptyList(),
) {
    fun json() = JSONObject().apply {
        put("version", version)
        put("choice", choice)
        put("text", text)
        put("attachments", JSONArray(attachments.map { it.json }))
    }
}

internal class DiaryRef(json: JSONObject) : Record(json) {
    val kind = json.getString("kind")
    val id = json.getString("id")
    val label = json.getString("label")
}

internal class DiaryEffect(json: JSONObject) : Record(json) {
    val label = json.getString("label")
    val before = json.opt("before") as? String
    val after = json.opt("after") as? String
    val ref = json.optJSONObject("ref")?.let(::DiaryRef)
    val changedSince = json.optBoolean("changed_since", false)
}

internal class DiaryEntry(json: JSONObject) : Record(json) {
    val id = json.getString("id")
    val at = json.getString("at")
    val kind = json.getString("kind")
    val state = json.getString("state")
    val text = json.getString("text")
    val refs = list("refs", ::DiaryRef)
    val canUndo = json.optBoolean("can_undo", false)
    val effects = list("effects", ::DiaryEffect)
    val error = json.opt("error") as? String
}

internal class DiaryList(json: JSONObject) : Record(json) {
    val entries = requiredList("entries", ::DiaryEntry)
    val more = json.optBoolean("more", false)
}

internal class Look(json: JSONObject) : Record(json) {
    val chatId = json.getString("chat_id")
    val title = json.getString("title")
    val summary = json.getString("summary")
    val unsure = json.opt("unsure") as? String
    val at = json.getString("at")
    val made = requiredList("made", ::Made)
}

internal class Today(json: JSONObject) : Record(json) {
    val asks = requiredList("asks", ::Ask)
    val look = requiredList("look", ::Look)
    val lookMore = json.optInt("look_more", 0)
    val running = requiredList("running", ::ChatRow)
    val queued = requiredList("queued", ::ChatRow)
    val failed = requiredList("failed", ::ChatRow)
    val diary = requiredList("diary", ::DiaryEntry)
    val paused = json.optBoolean("paused", false)
}

internal class ChatEvent(json: JSONObject) : Record(json) {
    val type = json.getString("type")
    val chatId = json.opt("chat_id") as? String
    val chat = json.optJSONObject("chat")?.let(::ChatRow)
    val message = json.optJSONObject("message")?.let(::ChatMessage)
    val messageId = json.opt("message_id") as? String
    val member = json.optJSONObject("member")?.let(::ChatMember)
    val memberId = json.opt("member_id") as? String
    val runId = json.opt("run_id") as? String
    val delta = json.opt("delta") as? String
    val ask = json.optJSONObject("ask")?.let(::Ask)
    val made = json.optJSONObject("made")?.let(::Made)
    val entry = json.optJSONObject("entry")?.let(::DiaryEntry)
}

internal class TimelineRun(json: JSONObject) : Record(json) {
    val runId = json.getString("run_id")
    val model = json.opt("model") as? String
    val state = json.getString("state")
    val reason = json.opt("reason") as? String
    val startedAt = json.getString("started_at")
    val endedAt = json.opt("ended_at") as? String
}

internal class TimelineLane(json: JSONObject, kept: List<TimelineRun>? = null) : Record(json) {
    val memberId = json.opt("member_id") as? String
    val label = json.optString("label", "")
    val logo = json.optString("logo", "")
    val lead = json.optBoolean("lead")
    val runs = kept ?: requiredList("runs", ::TimelineRun)
}

internal class TimelineChat(json: JSONObject, kept: List<TimelineLane>? = null) : Record(json) {
    val chat = ChatRow(json.getJSONObject("chat"))
    val lanes = kept ?: requiredList("lanes") { TimelineLane(it) }
}

internal class Timeline(json: JSONObject) : Record(json) {
    val since = json.getString("since")
    val chats = requiredList("chats") { TimelineChat(it) }
}

internal class LogLine(json: JSONObject) : Record(json) {
    val kind = json.getString("kind")
    val at = json.opt("at") as? String
    val tool = json.optString("tool", "")
    val what = json.optString("what", "")
    val ok = json.optBoolean("ok", true)
    val state = json.opt("state") as? String
    val reason = json.opt("reason") as? String
}

internal class LogGroup(json: JSONObject) : Record(json) {
    val id = json.getString("id")
    val chatId = json.getString("chat_id")
    val title = json.getString("title")
    val label = json.optString("label", "")
    val model = json.opt("model") as? String
    val lines = requiredList("lines", ::LogLine)
}

internal class WorkLog(json: JSONObject) : Record(json) {
    val groups = requiredList("groups", ::LogGroup)
    val more = json.optBoolean("more")
}

internal class WorkLimits(json: JSONObject) : Record(json) {
    val canUpdate = json.getBoolean("can_update")
    val paused = json.getBoolean("paused")
    val concurrent = json.getInt("max_concurrent")
    val limit = json.getInt("max_concurrent_limit")
}
