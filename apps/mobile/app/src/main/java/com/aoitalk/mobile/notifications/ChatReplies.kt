package com.aoitalk.mobile.notifications

import android.content.Context
import com.aoitalk.mobile.*
import com.aoitalk.mobile.work.*
import java.util.UUID
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject

internal enum class ReceiveMode { Off, Periodic, Live }

internal data class ChatOptions(
    val mode: ReceiveMode = ReceiveMode.Off, val hide: Boolean = true, val chosen: Boolean = false,
) {
    fun json() = JSONObject().put("mode", mode.name).put("hide", hide).put("chosen", chosen)

    fun forGroup() = if (!chosen) copy(mode = ReceiveMode.Live) else this

    companion object {
        fun read(json: JSONObject?) = ChatOptions(
            ReceiveMode.entries.find { it.name == json?.optString("mode") } ?: ReceiveMode.Off,
            json?.optBoolean("hide", true) ?: true,
            json?.optBoolean("chosen", json.has("mode")) ?: false,
        )
    }
}

internal val Owner.settingsKey get() = "chat:settings:$scope"
internal val Owner.mailKey get() = "chat:mail:$scope:$generation:$version"

internal fun Ask.inline() = !(place == "desk" && url?.startsWith("/#/operations") == true)
internal fun Ask.canWrite() = inline() && kind != "permission"

internal class Envelope(val json: JSONObject) {
    constructor(ask: Ask) : this(JSONObject().put("ask", ask.json).put("token", UUID.randomUUID().toString()))
    val ask = Ask(json.getJSONObject("ask"))
    val token = json.getString("token")
    val reply get() = json.optJSONObject("reply")?.let {
        AskAnswer(it.getInt("version"), it.opt("choice") as? String, it.getString("text"))
    }
    val attempted get() = json.optBoolean("attempted")
    val posted get() = json.optBoolean("posted")
    fun stage(answer: AskAnswer): Boolean {
        if (reply != null || !ask.inline() || ask.state != "open" || ask.version != answer.version ||
            answer.text.length > 20_000 || answer.attachments.isNotEmpty() ||
            (answer.choice == null && (!ask.canWrite() || answer.text.isBlank())) ||
            (answer.choice != null && ask.choices.none { it.id == answer.choice })) return false
        json.put("reply", answer.json())
        return true
    }

    // A lost HTTP response must not turn our own accepted answer into a conflict.
    fun acceptedBy(current: Ask): Boolean {
        val answer = reply ?: return false
        val label = ask.choices.find { it.id == answer.choice }?.label
        return attempted && current.id == ask.id && current.version == ask.version + 1 &&
            current.state == "answered" && current.choice == answer.choice &&
            current.answer == listOfNotNull(label, answer.text.takeIf { it.isNotEmpty() }).joinToString("\n")
    }
}

internal class ChatMail(val json: JSONObject = JSONObject()) {
    val rows get() = json.keys().asSequence().map { Envelope(json.getJSONObject(it)) }.toList()
    fun find(id: String) = json.optJSONObject(id)?.let(::Envelope)
    fun put(row: Envelope) { json.put(row.ask.id, row.json) }
    fun remove(row: Envelope) { json.remove(row.ask.id) }

    fun stage(ask: Ask, answer: AskAnswer): Boolean {
        val old = find(ask.id)
        if (old != null && (old.ask.version > ask.version || old.reply != null)) return false
        val row = old?.takeIf { it.ask.version == ask.version } ?: Envelope(ask)
        if (!row.stage(answer)) return false
        put(row)
        return true
    }
}

internal data class ReplyState(
    val owner: Owner? = null,
    val waiting: Set<String> = emptySet(),
    val sending: String? = null,
    val answered: List<Ask> = emptyList(),
    val notice: String? = null,
)

internal class ReplyQueue(
    val owner: Owner?,
    val state: MutableStateFlow<ReplyState>,
    val submit: suspend (Ask, AskAnswer) -> Boolean,
    val cancel: suspend (Ask) -> Boolean,
)

internal object ChatReplies {
    val state = MutableStateFlow(ReplyState())
    private val delivery = Mutex()

    @Synchronized
    fun <T> edit(store: MemoryStore, actor: Owner, change: (ChatMail) -> T): T {
        val (result, pending) = store.transaction { db ->
            check(owner(store) == actor)
            val stored = store.load(actor.mailKey)
            // A temporarily unavailable Keystore also returns null. Never replace unreadable mail.
            if (stored == null) db.rawQuery("SELECT 1 FROM objects WHERE slot=? LIMIT 1", arrayOf(actor.mailKey))
                .use { check(!it.moveToFirst()) }
            val before = stored?.toString() ?: "{}"
            val mail = ChatMail(stored ?: JSONObject())
            val result = change(mail)
            if (before != mail.json.toString()) store.store(actor.mailKey, mail.json.takeIf { it.length() > 0 })
            result to mail.rows.filter { it.reply != null }.map { it.ask.id }.toSet()
        }
        state.update { (it.takeIf { old -> old.owner == actor } ?: ReplyState(actor)).copy(waiting = pending) }
        return result
    }

    fun queue(context: Context, account: ChatAccount) = ReplyQueue(account.actor, state,
        submit = { ask, answer ->
            withContext(Dispatchers.IO) {
                val staged = edit(account.client.store, account.actor) { it.stage(ask, answer) }
                if (staged) ChatJobs.request(context)
                staged
            }
        },
        cancel = { ask ->
            withContext(Dispatchers.IO) {
                edit(account.client.store, account.actor) { mail ->
                    val row = mail.find(ask.id) ?: return@edit true
                    if (row.attempted || row.ask.version != ask.version || row.reply == null) return@edit false
                    mail.remove(row)
                    context.dismissChat(row.token)
                    true
                }
            }
        },
    )

    suspend fun sync(context: Context, client: AuthenticatedClient, actor: Owner) = withContext(Dispatchers.IO) {
        delivery.withLock {
            val store = client.store
            check(client.scope == actor.scope && client.account.sessionVersion == actor.version && owner(store) == actor)
            val options = ChatOptions.read(store.load(actor.settingsKey))
            val mailbox = edit(store, actor) { it.rows }
            if (options.mode == ReceiveMode.Off && mailbox.none { it.reply != null }) return@withLock
            if (!allowsWork(client.get("/api/capabilities").obj())) {
                context.clearQuestions()
                edit(store, actor) { mail -> mail.rows.filter { it.reply == null }.forEach(mail::remove) }
                return@withLock
            }
            val api = WorkApi(client)
            val open = api.asks().filter { it.state == "open" }.associateBy { it.id }
            for (row in mailbox) {
                val answer = row.reply ?: continue
                val id = row.ask.id
                val current = open[id]
                if (current?.version != answer.version) {
                    val accepted = if (row.attempted) try {
                        api.ask(id).takeIf(row::acceptedBy)
                    } catch (e: RequestError) {
                        if (e.status != 404) throw e
                        null
                    } else null
                    finish(context, client, actor, row, accepted, "質問が変わったか、先に回答されたため送れませんでした")
                    continue
                }
                val sent = edit(store, actor) { mail ->
                    val item = mail.find(id)?.takeIf { it.token == row.token && it.reply != null }
                    item?.json?.put("attempted", true) != null
                }
                if (!sent) continue
                state.update { if (it.owner == actor) it.copy(sending = id) else it }
                try {
                    val result = api.answer(id, answer)
                    finish(context, client, actor, row, result, "")
                    withContext(Dispatchers.Main) {
                        ChatJobs.active.value?.takeIf { it.actor == actor }?.work?.receive(
                            JSONObject().put("type", "chat.ask").put("ask", result.json))
                    }
                } catch (e: RequestError) {
                    if (e.status !in setOf(400, 404, 409, 422)) throw e
                    finish(context, client, actor, row, null, if (e.status == 409) "返事が間に合いませんでした" else "返事を送れませんでした")
                } finally {
                    state.update { if (it.owner == actor) it.copy(sending = null) else it }
                }
            }
            val answered = mailbox.filter { it.reply != null }.map { it.ask.id to it.ask.version }.toSet()
            edit(store, actor) { mail ->
                val settings = ChatOptions.read(store.load(actor.settingsKey))
                val alerts = settings.mode != ReceiveMode.Off && context.chatAllowed(QUESTIONS)
                for (row in mail.rows) {
                    if (row.reply != null) continue
                    if (!alerts || open[row.ask.id]?.version != row.ask.version) {
                        context.dismissChat(row.token)
                        mail.remove(row)
                    }
                }
                if (alerts) for (ask in open.values) {
                    if ((ask.id to ask.version) in answered) continue
                    val row = mail.find(ask.id) ?: Envelope(ask).also(mail::put)
                    if (!row.posted && row.reply == null) {
                        context.question(row, settings)
                        row.json.put("posted", true)
                    }
                }
            }
            ChatJobs.active.value?.takeIf { it.actor == actor }?.work?.let { work ->
                if (answered.isNotEmpty()) withContext(Dispatchers.Main) { work.refresh() }
            }
        }
    }

    private suspend fun finish(context: Context, client: AuthenticatedClient, actor: Owner, row: Envelope, result: Ask?, error: String) {
        // A queued reply can still be cancelled or rejected. Only an accepted answer retires its draft.
        if (result != null) client.writeLocal("work.draft.ask.${row.ask.id}.${row.ask.version}", null)
        edit(client.store, actor) { mail ->
            if (mail.find(row.ask.id)?.token != row.token) return@edit
            mail.remove(row)
            context.dismissChat(row.token)
            val previous = state.value
            if (result == null) {
                state.value = previous.copy(notice = error)
                if (row.posted) context.failedReply(error)
            } else if (result.canReopen) {
                state.value = previous.copy(answered = previous.answered.filterNot { it.id == result.id } + result)
            }
        }
    }
}
