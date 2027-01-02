package com.aoitalk.mobile.work

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.objects
import com.aoitalk.mobile.segment
import org.json.JSONObject

private const val ROOT = "/api/aoidots"
private fun query(vararg pairs: Pair<String, Any?>) =
    pairs.mapNotNull { (key, value) -> value?.let { key to it.toString() } }.toMap()

internal class WorkApi(private val client: MobileClient) {
    private fun chat(id: String) = "$ROOT/chats/${segment(id)}"
    private fun madePath(id: String) = "$ROOT/made/${segment(id)}"
    private suspend fun get(path: String, params: Map<String, String> = emptyMap()) = client.get(path, params).obj()
    private suspend fun post(path: String, body: JSONObject? = null) = client.send("POST", path, body).obj()
    private suspend fun gone(path: String, method: String = "DELETE") {
        if (client.send(method, path).obj().opt("ok") != true) throw ProtocolError()
    }

    suspend fun timeline(hours: Int) = Timeline(get("$ROOT/timeline", query("hours" to hours)))
    suspend fun log(chatId: String?, limit: Int) =
        WorkLog(get("$ROOT/log", query("chat_id" to chatId, "limit" to limit)))

    suspend fun limits() = WorkLimits(get("$ROOT/kanban"))
    suspend fun updateLimits(paused: Boolean? = null, concurrent: Int? = null) =
        WorkLimits(client.send("PATCH", "$ROOT/kanban", JSONObject().apply {
            paused?.let { put("paused", it) }
            concurrent?.let { put("max_concurrent", it) }
        }).obj())

    suspend fun canResume() = get("$ROOT/kanban").optBoolean("can_update")
    suspend fun folders(): List<String> {
        val data = get("$ROOT/chats/folders")
        val recent = data.getJSONArray("recent")
        val projects = data.getJSONObject("projects")
        return ((0 until recent.length()).map(recent::getString) + projects.keys().asSequence().map(projects::getString)).distinct()
    }
    suspend fun checkFolder(folder: String) =
        post("$ROOT/chats/folders", JSONObject().put("folder", folder.trim())).getString("folder")

    suspend fun today() = Today(get("$ROOT/today"))
    suspend fun chats(status: String? = null, q: String? = null, projectId: String? = null,
        taskId: String? = null, before: String? = null, limit: Int = 60) =
        ChatList(get("$ROOT/chats", query("status" to status, "q" to q, "project_id" to projectId,
            "task_id" to taskId, "before" to before, "limit" to limit)))
    suspend fun start(input: ChatStart) = ChatDetail(post("$ROOT/chats", input.json()))
    suspend fun choices() = ChatChoices(get("$ROOT/chats/choices"))
    suspend fun detail(id: String) = ChatDetail(get(chat(id)))
    suspend fun graph(id: String, member: String) = get("${chat(id)}/graph",
        if (member.isEmpty()) query("overview" to true) else query("member_id" to member))
    suspend fun editGraph(id: String, action: JSONObject) = post("${chat(id)}/graph", action)
    suspend fun patch(id: String, input: ChatPatch) = ChatDetail(client.send("PATCH", chat(id), input.json()).obj())
    suspend fun messages(id: String, before: String? = null, after: String? = null, around: String? = null, limit: Int = 60) =
        ChatMessages(get("${chat(id)}/messages", query("before" to before, "after" to after, "around" to around, "limit" to limit)))
    suspend fun say(id: String, input: ChatSay) = say(id, input.json())
    internal suspend fun say(id: String, body: JSONObject) = ChatMessage(post("${chat(id)}/messages", body))
    suspend fun withdraw(id: String, messageId: String) = gone("${chat(id)}/messages/${segment(messageId)}")
    suspend fun stop(id: String) = ChatDetail(post("${chat(id)}/stop"))
    suspend fun again(id: String) = ChatDetail(post("${chat(id)}/again"))
    suspend fun invite(id: String, input: MemberIn) = ChatMember(post("${chat(id)}/members", input.json()))
    suspend fun member(id: String, memberId: String, input: MemberPatch) =
        ChatMember(client.send("PATCH", "${chat(id)}/members/${segment(memberId)}", input.json()).obj())
    suspend fun did(id: String, memberId: String? = null, runId: String? = null, before: String? = null, limit: Int = 20) =
        DidList(get("${chat(id)}/did", query("member_id" to memberId, "run_id" to runId, "before" to before, "limit" to limit)))
    suspend fun decide(id: String, input: DecisionIn) = ChatDecision(post("${chat(id)}/decisions", input.json()))
    suspend fun undecide(id: String, decisionId: String) = gone("${chat(id)}/decisions/${segment(decisionId)}")
    suspend fun asks() = client.get("$ROOT/asks").array().objects().map(::Ask)
    suspend fun ask(id: String) = Ask(get("$ROOT/asks/${segment(id)}"))
    suspend fun answer(id: String, input: AskAnswer) = Ask(post("$ROOT/asks/${segment(id)}/answer", input.json()))
    suspend fun reopen(id: String) = Ask(post("$ROOT/asks/${segment(id)}/reopen"))
    suspend fun made(chatId: String? = null, kind: String? = null, q: String? = null, before: String? = null, limit: Int = 60) =
        MadeList(get("$ROOT/made", query("chat_id" to chatId, "kind" to kind, "q" to q, "before" to before, "limit" to limit)))
    suspend fun versions(id: String) = MadeList(get(madePath(id)))
    suspend fun diff(id: String, path: String? = null, since: Int? = null, context: Int = 3) =
        Diff(get("${madePath(id)}/diff", query("path" to path, "since" to since, "context" to context)))
    suspend fun content(id: String, path: String? = null, side: String = "new", maxBytes: Int = 64 * 1024 * 1024) =
        client.mediaBytes("${madePath(id)}/content", maxBytes, query("path" to path, "side" to side))
    suspend fun seen(id: String) = gone("${madePath(id)}/seen", "POST")
    suspend fun undo(id: String) = Made(post("${madePath(id)}/undo"))
    suspend fun redo(id: String) = Made(post("${madePath(id)}/redo"))
    suspend fun diary(before: String? = null, limit: Int = 50) =
        DiaryList(get("$ROOT/diary", query("before" to before, "limit" to limit)))
    suspend fun entry(id: String) = DiaryEntry(get("$ROOT/diary/${segment(id)}"))
    suspend fun undoEntry(id: String) = DiaryEntry(post("$ROOT/diary/${segment(id)}/undo"))
}
