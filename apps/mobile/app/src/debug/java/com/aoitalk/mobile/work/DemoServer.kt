package com.aoitalk.mobile.work

import android.net.Uri
import com.aoitalk.mobile.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.lang.reflect.Proxy
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.concurrent.ConcurrentHashMap

private fun obj(vararg entries: Pair<String, Any?>) = JSONObject().apply {
    entries.forEach { (key, value) -> put(key, value) }
}
private fun JSONObject.copyRow() = JSONObject(this, keys().asSequence().toList().toTypedArray())
private fun List<JSONObject>.byId(id: String) = find { it.getString("id") == id } ?: throw RequestError(404)

internal class DemoServer(private val benchmark: Boolean = false) {
    val online = MutableStateFlow(true)
    private val local = ConcurrentHashMap<String, String>()
    private val now = Instant.now()
    private fun ago(minutes: Int) = now.minusSeconds(minutes * 60L).toString()
    private val data = JSONObject(sample)
    private val asks = if (benchmark) emptyList() else data.rows("asks")
    private val diary = if (benchmark) emptyList() else data.rows("diary")
    private val look = if (benchmark) emptyList() else data.rows("look")
    private val chats = mutableListOf<JSONObject>()
    private val history = mutableMapOf<String, MutableList<JSONObject>>()
    private val starts = mutableMapOf<String, JSONObject>()
    private val choices = mapOf("A" to "AoiDots", "C" to "Codex", "G" to "Antigravity", "L" to "Claude Code")
    private val made = mutableListOf<JSONObject>()
    private val previews = ConcurrentHashMap<String, ByteArray>()
    @Volatile var tasks = listOf("議事録アプリの販売ページ", "クリップ取り込みの確認", "音声合成の聞き比べ").mapIndexed { i, title ->
        val detail = listOf("価格と公開先を決める", "スマホで操作を確かめる", "声の違いを記録する")[i]
        obj("id" to "t$i", "title" to title, "description" to detail, "description_excerpt" to detail,
            "status" to if (i == 1) "closed" else "todo", "start_at" to LocalDate.now().atTime(11 + 2 * i, 0).toString())
    }
        private set
    private val docs = listOf(
        obj("id" to "clip", "title" to "クリップ取り込み", "description" to "写真・URL・ファイルの保存先"),
        obj("id" to "plan", "title" to "議事録アプリの公開メモ"),
        obj("id" to "voice", "title" to "音声合成の聞き比べ"),
        obj("id" to "clip1", "parent_id" to "clip", "title" to "共有メニューから取り込む"),
        obj("id" to "clip2", "parent_id" to "clip", "title" to "ファイルを選択して取り込む"),
    )

    private fun member(key: String, lead: Boolean, state: String = "resting"): JSONObject {
        val name = choices.getValue(key)
        return obj("id" to key, "handle" to name, "label" to name, "logo" to name.lowercase().replace(" ", ""),
            "kind" to if (key == "A") "aoidots" else "worker", "state" to state, "lead" to lead,
            "hears" to if (key == "C") "now" else "after")
    }

    private fun chat(title: String, line: String, status: String, people: String, age: Int): JSONObject {
        val id = chats.size.toString()
        val state = when (status) {
            "running" -> "running"
            "queued" -> "waiting"
            "failed" -> "stopped"
            else -> "resting"
        }
        val members = JSONArray(people.mapIndexed { i, key -> member(key.toString(), i == 0, state) })
        val row = obj("id" to id, "card_id" to "card$id", "title" to title, "line" to line,
            "status" to status, "members_full" to members, "members" to members,
            "created_at" to ago(age + 60), "updated_at" to ago(age))
        chats.add(row)
        history[id] = mutableListOf()
        return row
    }

    init {
        if (benchmark) {
            repeat(500) { chat("クリップ取り込みの改善 ${it + 1}", "スマホの表示と取り込みを確認しました", "done", "AC", it) }
            repeat(3000) { i ->
                val mine = i % 2 == 0
                history.getValue("1").add(obj("id" to "m$i", "by" to if (mine) "owner" else "C",
                    "handle" to if (mine) "あなた" else "Codex", "at" to ago(3000 - i),
                    "text" to if (mine) "写真とファイルの取り込みを確認してください。${i + 1}"
                        else "スマホで確認しました。画像とURLを同じ欄で受け取れます。${i + 1}"))
            }
        } else {
            val wait = now.plusSeconds(3600).atZone(ZoneId.systemDefault())
            chat("議事録アプリの販売ページ", "値段が決まれば公開", "blocked", "AC", 1).put("asks", 2)
            chat("クリップ取り込みの入口を1つにする", "本番に入りました", "done", "ACG", 3).put("unread", true)
            chat("音声合成の新しいモデルを試す", "聞き比べを作っています", "running", "AG", 7)
            chat("家計簿にサブスクとレシートを集める", "読み取りの試験 31/40", "running", "AC", 12)
            chat("設定画面の項目を引き直す", wait.format(DateTimeFormatter.ofPattern("HH:mm")) + "に枠が戻ると始まります",
                "queued", "L", 15).put("waits_until", wait.toInstant().toString())
                .rows("members").single().put("waits_until", wait.toInstant().toString()).put("named", true)
            chat("プロジェクトの右クリック設定", "本番に入りました", "done", "ACG", 33)
            chat("壊れたリンクの修正", "接続が切れ、確認できませんでした", "failed", "C", 60)
                .put("error", "接続を確認して、続けてください。")
            tasks.forEachIndexed { i, task -> chats[i].put("task_id", task.getString("id")) }
            asks.forEach { it.put("at", ago(1)).put("member_id", "A").put("handle", "AoiDots") }
            diary.forEachIndexed { i, row -> row.put("at", ago(30 + i * 30)) }
            look.forEachIndexed { i, row -> row.put("at", ago(3 + i * 30)) }
            asks.forEach {
                history.getValue("0").add(obj("id" to it.getString("id"), "at" to it.getString("at"),
                    "by" to "A", "handle" to "AoiDots", "text" to it.getString("question"),
                    "kind" to "ask", "ask_id" to it.getString("id")))
            }
            data.rows("messages").forEachIndexed { i, row -> history.getValue("1").add(row.put("at", ago(45 - i * 7))) }
            history.getValue("2").add(obj("id" to "request", "by" to "owner", "handle" to "あなた", "at" to ago(1440),
                "text" to "同じ文で、新しい声と今の声を聞き比べたい"))
            history.getValue("2").add(obj("id" to "voice", "by" to "G", "handle" to "Antigravity", "at" to ago(8),
                "text" to "二つの声で同じ文を読み上げました。"))
            chats.drop(2).forEach { row ->
                val person = row.rows("members").last()
                history.getValue(row.getString("id")).add(obj("id" to "first", "by" to person.getString("id"),
                    "handle" to person.getString("handle"), "text" to row.getString("line"), "at" to row.getString("updated_at")))
            }
            fun result(id: String, kind: String, title: String): JSONObject {
                val message = history.getValue("1").first { it.optJSONArray("made")?.getString(0) == id }
                return obj("id" to id, "key" to id, "kind" to kind, "version" to 1, "title" to title,
                    "chat_id" to "1", "chat_title" to chats[1].getString("title"), "at" to message.getString("at"),
                    "message_id" to message.getString("id"), "member_id" to message.getString("by"),
                    "handle" to message.getString("handle")).also { made.add(it) }
            }
            result("page", "screen", "作った画面").put("key", "screen").put("version", 2).put("versions", 2)
            result("image", "image", "スマホで確認した画像")
            result("menu", "diff", "ClipMenu.tsx").put("added", 3).put("removed", 1).put("can_undo", true)
            result("before", "screen", "修正前の画面").put("key", "screen").put("versions", 2)
            result("drop", "diff", "ClipDrop.tsx").put("added", 2).put("removed", 2)
            chats[1].put("made", JSONArray(made))
            look.first().put("made", JSONArray(made.take(3)))
        }
    }

    private val unavailable = Proxy.newProxyInstance(javaClass.classLoader, arrayOf(MobileClient::class.java)) { _, method, _ ->
        error("見本では利用できません（" + method.name + "）")
    } as MobileClient

    val client: MobileClient = object : MobileClient by unavailable {
        override val online = this@DemoServer.online
        override val scope = "demo"
        override val userId = "demo"
        override val username = "あなた"
        override val role = "user"
        override val server = "https://demo.invalid"
        override val projectId = MutableStateFlow<String?>(null)
        override val spaceId = MutableStateFlow<String?>(null)
        override val permissionRevision = MutableStateFlow(0L)
        override fun mediaGeneration() = "demo"
        override suspend fun readLocal(key: String) = local[key]?.let(::JSONObject)
        override suspend fun writeLocal(key: String, value: JSONObject?) {
            if (value == null) local.remove(key) else local[key] = value.toString()
        }
        override suspend fun localTasks() = tasks
        override suspend fun localRows(table: String, limit: Int) = when (table) {
            "tasks" -> tasks
            "knowledge_nodes" -> docs
            else -> emptyList()
        }.take(limit)
        override suspend fun cachedGet(path: String, query: Map<String, String>) = null
        override suspend fun get(path: String, query: Map<String, String>, cache: Boolean) =
            read(path.removePrefix("/api/aoidots/"), query)
        override suspend fun send(method: String, path: String, body: JSONObject?, query: Map<String, String>,
            expectedUpdatedAt: String?, idempotencyKey: String?) =
            write(method, path.removePrefix("/api/aoidots/"), body ?: JSONObject())
        override suspend fun mediaBytes(path: String, maxBytes: Int, query: Map<String, String>) =
            withContext(Dispatchers.Default) {
                val id = path.substringBeforeLast('/').substringAfterLast('/')
                previews.computeIfAbsent(id, ::demoPreview).also { if (it.size > maxBytes) throw RequestError(413) }
            }
        override suspend fun upload(path: String, uri: Uri, field: String, fields: Map<String, String>, query: Map<String, String>): JsonReply {
            if (!online.value) throw IOException()
            val name = uri.lastPathSegment?.substringAfterLast('/')?.takeIf { '.' in it } ?: "添付写真.jpg"
            return JsonReply(obj("name" to name, "path" to "demo/$name"))
        }
    }

    @Synchronized
    private fun read(path: String, query: Map<String, String>): JsonReply {
        val id = path.split('/').getOrNull(1).orEmpty()
        val open = asks.filter { it.getString("state") == "open" }
        fun group(status: String) = JSONArray(if (benchmark) emptyList() else chats.filter { it.getString("status") == status })
        return JsonReply(when {
            path == "today" -> obj("asks" to JSONArray(open), "look" to JSONArray(look), "diary" to JSONArray(diary),
                "running" to group("running"), "queued" to group("queued"), "failed" to group("failed"))
            path == "chats" -> obj("chats" to JSONArray(chats.filter { row ->
                listOf("task_id", "project_id", "status").all { query[it] == null || row.optString(it) == query[it] }
            }))
            path == "chats/choices" -> obj("members" to JSONArray(choices.keys.map { member(it, false) }), "models" to JSONArray())
            path == "asks" -> JSONArray(open)
            path.startsWith("asks/") -> asks.byId(id)
            path.endsWith("/messages") -> messages(id, query)
            path.endsWith("/did") -> obj("turns" to JSONArray())
            path.startsWith("chats/") -> chats.byId(id.removePrefix("card")).copyRow().apply {
                put("asks_open", JSONArray(open.filter { it.getString("chat_id") == getString("id") }))
            }
            path == "made" -> obj("made" to JSONArray(made))
            path.endsWith("/diff") -> demoDiff(id, query["context"]?.toInt() ?: 3)
            path.startsWith("made/") -> obj("made" to JSONArray(made.filter { it.getString("key") == made.byId(id).getString("key") }))
            path == "diary" -> obj("entries" to JSONArray(diary))
            path.startsWith("diary/") -> diary.byId(id)
            path == "/api/tasks" -> JSONArray(tasks.filter { it.getString("title").contains(query["search"].orEmpty(), true) })
            path == "/api/task-occurrences" || path == "/api/operations/opportunities" -> JSONArray()
            path == "/api/docs/browse" -> obj("parent" to query["parent_id"]?.let { docs.byId(it) },
                "nodes" to JSONArray(docs.filter { it.stringOrNull("parent_id") == query["parent_id"] }),
                "has_children_ids" to JSONArray(listOf("clip")))
            path == "/api/docs/search" -> obj("results" to JSONArray(docs.filter { it.getString("title").contains(query["q"].orEmpty(), true) }))
            path == "/api/apps" -> obj("apps" to JSONArray().put(obj("id" to "minutes", "name" to "議事録アプリ",
                "description" to "会議の記録と決まったこと", "permission" to "viewer")))
            path == "/api/apps/minutes/runtime" -> obj("app_id" to "minutes", "actions" to JSONArray(),
                "release" to obj("id" to "first", "status" to "published", "version" to "1.0"),
                "availability" to obj("available" to true), "target" to obj("target_key" to "minutes"),
                "latest_runs" to JSONArray(), "ui" to obj("schema_version" to 1,
                    "root" to obj("id" to "minutes", "kind" to "text", "text" to "公開前に、スマホで販売ページの表示を確認する。")))
            path == "/api/apps/repositories/dashboard" -> obj("repos" to JSONArray())
            path == "/api/personal-health/overview" -> obj("today_summary_lines" to JSONArray().put("午前中に散歩を20分"))
            path == "/api/operations/media/brand-portfolio" -> obj("owner_user_id" to client.userId)
            path == "/api/operations/media/stock" -> JSONArray().put(obj("id" to "announcement",
                "owner_user_id" to client.userId, "title" to "議事録アプリの紹介", "brief" to "会議の決定事項をすぐに見返せます。"))
            path == "/api/automations" -> obj("automations" to JSONArray())
            else -> throw RequestError(404)
        }, offline = !online.value)
    }

    private fun messages(id: String, query: Map<String, String>): JSONObject {
        val rows = history[id] ?: throw RequestError(404)
        // The frame benchmark intentionally keeps the entire transcript in the list.
        if (benchmark) return obj("messages" to JSONArray(rows))
        val limit = (query["limit"]?.toInt() ?: 60).coerceIn(1, 300)
        val cursor = query["before"] ?: query["after"] ?: query["around"]
        val index = if (cursor == null) rows.size else rows.indexOfFirst { it.getString("id") == cursor }
        if (index < 0) throw RequestError(404)
        val start = when {
            "after" in query -> index + 1
            "around" in query -> minOf(index - limit / 2, rows.size - limit)
            else -> index - limit
        }.coerceAtLeast(0)
        val end = if ("before" in query) index else minOf(rows.size, start + limit)
        return obj("messages" to JSONArray(rows.subList(start, end)), "more_before" to (start > 0), "more_after" to (end < rows.size))
    }

    private fun answer(id: String, input: JSONObject, reopen: Boolean): JSONObject {
        val ask = asks.byId(id)
        if (reopen) {
            if (!ask.optBoolean("can_reopen")) throw RequestError(409)
        } else if (ask.getInt("version") != input.getInt("version") || ask.getString("state") != "open") {
            throw RequestError(409)
        }
        val chat = chats.byId(ask.getString("chat_id"))
        val label = input.stringOrNull("choice")?.let { ask.rows("choices").byId(it).getString("label") }
        val text = listOfNotNull(label, input.stringOrNull("text")).joinToString("\n")
        ask.put("state", if (reopen) "open" else "answered").put("version", ask.getInt("version") + 1)
            .put("can_reopen", !reopen).put("choice", input.opt("choice")).put("answer", text.takeUnless { reopen })
        val rows = history.getValue(ask.getString("chat_id"))
        rows.removeAll { it.getString("id") == "answer-$id" }
        if (!reopen) rows.add(obj("id" to "answer-$id", "by" to "owner", "at" to Instant.now().toString(),
            "text" to text, "kind" to "answer", "ask_id" to id))
        val pending = asks.filter { it.getString("state") == "open" }
        chat.put("asks", pending.size).put("status", if (pending.isEmpty()) "running" else "blocked")
            .put("line", pending.firstOrNull()?.getString("question") ?: "公開の準備をしています")
        chat.rows("members").first().put("state", if (pending.isEmpty()) "running" else "resting")
        return ask.copyRow()
    }

    private fun say(chat: JSONObject, input: JSONObject): JSONObject {
        val key = input.getString("client_message_id")
        val rows = history.getValue(chat.getString("id"))
        rows.find { it.optString("client_message_id") == key }?.let { return it }
        val reply = input.stringOrNull("reply_to")?.let { rows.byId(it) }
        val members = chat.rows("members_full")
        val makers = input.rows("refs").mapNotNull { ref ->
            made.find { it.getString("id") == ref.stringOrNull("made_id") }?.getString("member_id")
        }
        val to = input.optJSONArray("to")
        val reading = Rules.readers("owner", input.getString("text"), members.map { Who(ChatMember(it)) },
            List(to?.length() ?: 0) { requireNotNull(to).getString(it) }, reply?.getString("by"), makers)
        val stamp = Instant.now().toString()
        val message = input.copyRow().put("id", key).put("by", "owner").put("handle", "あなた").put("at", stamp)
            .put("reply_to", reply?.let { obj("id" to it.getString("id"), "handle" to it.optString("handle", "あなた"),
                "text" to it.getString("text").take(200)) })
            .put("reads", JSONArray(members.map { obj("member_id" to it.getString("id"),
                "state" to if (it.getString("id") in reading.now) "now" else "later") }))
        rows.add(message)
        members.filter { it.getString("id") in reading.now }.forEach {
            it.put("state", "running").remove("waits_until")
        }
        chat.put("updated_at", stamp).put("status", "running").put("line", input.getString("text").ifBlank { "添付を確認中" })
        chat.remove("error")
        chat.remove("waits_until")
        return message
    }

    @Synchronized
    private fun write(method: String, path: String, input: JSONObject): JsonReply {
        if (!online.value) throw IOException()
        val parts = path.split('/')
        val id = parts.getOrNull(1).orEmpty()
        val op = parts.getOrNull(2)
        val ok = obj("ok" to true)
        if (path == "chats") {
            val key = input.getString("client_message_id")
            val created = starts.getOrPut(key) {
                val title = input.stringOrNull("title") ?: input.stringOrNull("text")?.take(40)
                    ?: input.rows("refs").firstOrNull()?.stringOrNull("label") ?: "添付を確認する"
                val row = chat(title, "", "running", input.stringOrNull("assignee") ?: "C", 0)
                for (field in listOf("project_id", "folder")) row.put(field, input.opt(field))
                val taskId = input.stringOrNull("task_id") ?: "t${tasks.size}".also {
                    tasks = listOf(obj("id" to it, "title" to title, "description" to "チャットで依頼",
                        "status" to "todo", "start_at" to java.time.LocalDateTime.now().toString())) + tasks
                }
                row.put("task_id", taskId)
                row.rows("members").single().put("model", input.opt("model"))
                say(row, input)
                row
            }
            return JsonReply(created)
        }
        if (parts.first() == "asks") return JsonReply(answer(id, input, op == "reopen"))
        if (parts.first() == "diary") return JsonReply(diary.byId(id).put("state", "undone").put("can_undo", false))
        if (parts.first() == "made") {
            val item = made.byId(id)
            if (op == "seen") { item.put("seen", true); return JsonReply(ok) }
            item.put("undo_state", "undone".takeIf { op == "undo" }).put("can_undo", op == "redo")
            return JsonReply(item)
        }
        if (parts.first() != "chats") throw RequestError(404)
        val row = chats.byId(id)
        val members = row.rows("members_full")
        return JsonReply(when (op) {
            null -> {
                for (field in listOf("title", "pinned", "priority")) if (input.has(field)) row.put(field, input.get(field))
                if (input.optBoolean("read")) row.put("unread", false)
                row
            }
            "stop", "again" -> {
                val stop = op == "stop"
                members.filter { stop || it.optBoolean("lead") }.forEach { it.put("state", if (stop) "stopped" else "running") }
                row.remove("error")
                row.put("status", if (stop) "cancelled" else "running").put("line", if (stop) "停止しました" else "続きから進めています")
            }
            "messages" -> if (method == "DELETE") {
                history.getValue(id).removeAll { it.getString("id") == parts.last() }
                ok
            } else say(row, input)
            "members" -> {
                val previous = parts.getOrNull(3)?.let { members.byId(it) }
                val who = input.stringOrNull("assignee")
                if (who != null && members.any { it !== previous && it.getString("id") == who }) throw RequestError(409)
                val current = if (previous != null) previous else member(requireNotNull(who), false).also { row.getJSONArray("members").put(it) }
                if (who != null) {
                    val next = member(who, current.optBoolean("lead"))
                    for (field in listOf("handle", "logo", "label", "kind")) current.put(field, next.get(field))
                }
                if (input.optBoolean("lead")) members.forEach { it.put("lead", it === current) }
                for (field in listOf("state", "purpose", "model")) if (input.has(field)) current.put(field, input.get(field))
                current
            }
            "decisions" -> {
                val remove = if (method == "DELETE") parts.last() else input.stringOrNull("replaces")
                val decisions = JSONArray(row.rows("decisions").filterNot { it.getString("id") == remove })
                row.put("decisions", decisions)
                if (method == "DELETE") ok else input.copyRow().put("by", "owner")
                    .put("id", java.util.UUID.randomUUID().toString()).put("at", Instant.now().toString())
                    .also { decisions.put(it) }
            }
            else -> throw RequestError(404)
        })
    }
}
