package com.aoitalk.mobile.work

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.chat.Accepted
import com.aoitalk.mobile.chat.Action
import com.aoitalk.mobile.chat.Pending
import org.json.JSONObject

/** Reuse ChatOutbox's ordered, recoverable ledger. Never put work in the desk ledger. */
internal class WorkDelivery(
    private val client: MobileClient,
    override val online: kotlinx.coroutines.flow.StateFlow<Boolean>,
    private val api: WorkApi,
    private val received: (String, ChatMessage) -> Unit,
) : MobileClient by client {
    override suspend fun readLocal(key: String) = client.readLocal("work.$key")
    override suspend fun writeLocal(key: String, value: JSONObject?) = client.writeLocal("work.$key", value)

    suspend fun deliver(item: Pending): Accepted {
        if (item.op != Action.DOTS || item.body.getString("client_message_id") != item.request) throw ProtocolError()
        val message = api.say(item.session, item.body)
        if (message.by != "owner" || message.clientMessageId != item.request) throw ProtocolError()
        received(item.session, message)
        return Accepted(item)
    }
}
