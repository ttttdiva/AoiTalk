package com.aoitalk.mobile.notifications

import android.app.KeyguardManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalContext
import androidx.core.content.ContextCompat
import com.aoitalk.mobile.failureMessage
import com.aoitalk.mobile.work.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.json.JSONObject

/** Same answer validation as the account mailbox, scoped to this in-memory demo. */
internal class DemoQuestions(val store: WorkStore) {
    private val mail = ChatMail()
    private val state = MutableStateFlow(ReplyState())
    val queue = ReplyQueue(null, state,
        submit = { ask, answer ->
            val staged = state.value.answered.none { it.id == ask.id && it.version > ask.version } &&
                mail.stage(ask, answer)
            if (staged) state.update { it.copy(waiting = it.waiting + ask.id) }
            staged
        },
        cancel = { ask ->
            val row = mail.find(ask.id)
            if (row == null || row.ask.version != ask.version || state.value.sending == ask.id) false
            else {
                remove(row)
                true
            }
        },
    )

    private fun remove(row: Envelope) {
        mail.remove(row)
        state.update { it.copy(waiting = it.waiting - row.ask.id) }
    }

    suspend fun run() {
        combine(store.online, state) { online, replies ->
            if (online) replies.waiting else emptySet()
        }.collect { pending ->
            for (id in pending) {
                if (!store.online.value) break
                val row = mail.find(id) ?: continue
                val answer = row.reply ?: continue
                state.update { it.copy(sending = id) }
                try {
                    val result = store.api.answer(id, answer)
                    if (result.canReopen) state.update { s ->
                        s.copy(answered = s.answered.filterNot { it.id == id } + result)
                    }
                    store.receive(JSONObject().put("type", "chat.ask").put("ask", result.json))
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (!store.online.value) break
                    state.update { it.copy(notice = failureMessage(e)) }
                    store.refresh()
                } finally {
                    state.update { it.copy(sending = null) }
                }
                remove(row)
            }
        }
    }
}

@Composable
internal fun rememberDemoQuestions(demo: DemoQuestions): ReplyQueue {
    LaunchedEffect(demo) { demo.run() }
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val home by demo.store.state.collectAsState()
    val replies by demo.queue.state.collectAsState()
    for (ask in home.asks) key(ask.id, ask.version) {
        val row = remember { Envelope(ask) }
        val waiting = ask.id in replies.waiting
        DisposableEffect(row) {
            val receiver = object : BroadcastReceiver() {
                override fun onReceive(context: Context, intent: Intent) {
                    if (context.getSystemService(KeyguardManager::class.java).isDeviceLocked) return
                    val answer = intent.notificationAnswer(ask) ?: return
                    scope.launch { demo.queue.submit(ask, answer) }
                }
            }
            val filter = IntentFilter().apply {
                for (index in -1..1) addAction("${row.token}/$index")
            }
            ContextCompat.registerReceiver(context, receiver, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
            onDispose {
                context.unregisterReceiver(receiver)
                context.dismissChat(row.token)
            }
        }
        LaunchedEffect(row, waiting) {
            context.question(row, ChatOptions(), if (waiting) "つながったら送ります" else null,
                open = Intent(context, WorkDemo::class.java).setAction("demo.questions").addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
                receiver = Intent().setPackage(context.packageName))
        }
    }
    return demo.queue
}
