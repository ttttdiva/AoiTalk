package com.aoitalk.mobile

import okhttp3.Cookie
import okhttp3.HttpUrl
import okhttp3.Response
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CancellationException

/**
 * One installation session owns the encrypted credential slot. Generation checks
 * and the corresponding write/delete are made in the same SQLite transaction.
 * Revocation never takes the HTTP lock, even while another request is in flight.
 */
internal class CredentialFence(initial: JSONObject?) {
    private val generation = UUID.randomUUID().toString()
    private val accepting = AtomicBoolean(true)
    @Volatile private var expected = stamp(initial)
    val live: Boolean get() = accepting.get()

    fun retire() { accepting.set(false) }

    fun owns(current: JSONObject?): Boolean = expected == stamp(current)

    fun replacement(current: JSONObject?, value: JSONObject): JSONObject {
        if (!live || !owns(current)) throw CancellationException("device session changed")
        return value.put(GENERATION, generation)
    }

    fun committed() { expected = generation }

    private companion object {
        const val GENERATION = "device_session"

        fun stamp(value: JSONObject?): String? {
            if (value == null) return null
            // Upgrade an already stored pre-generation credential in place.
            return value.stringOrNull(GENERATION) ?: "previous:" + sha256(value.toString().toByteArray())
        }
    }
}

/** No token or password is carried by the Compose state. */
internal class InitialPasswordRequired(val actor: Account) : Exception()
internal class PasswordChangeUnconfirmed : Exception()

internal fun passwordIssue(password: String, repeat: String): String? = when {
    password.codePointCount(0, password.length) < 6 -> "6文字以上で入力してください。"
    password.length > 72 || !Charsets.UTF_8.newEncoder().canEncode(password) ||
        password.toByteArray(Charsets.UTF_8).size > 72 -> "UTF-8で72バイト以内にしてください。"
    password != repeat -> "新しいパスワードが一致しません。"
    else -> null
}

internal fun authorizedTicket(base: HttpUrl, mobile: Boolean, data: JSONObject, reply: Response): Ticket {
    if (mobile) {
        if (!data.optString("token_type", "bearer").equals("bearer", true)) throw ProtocolError()
        val lifetime = data.getLong("expires_in")
        if (lifetime !in 1..31536000) throw ProtocolError()
        return Ticket(data.text("access_token"), System.currentTimeMillis() / 1000 + lifetime, true)
    }
    val cookie = Cookie.parseAll(base, reply.headers).singleOrNull {
        it.httpOnly && it.matches(base) && it.expiresAt > System.currentTimeMillis()
    } ?: throw RequestError(401)
    return Ticket(cookie.value, cookie.expiresAt / 1000, false, cookie.name)
}

internal fun afterPasswordChange(before: Account, reply: JSONObject): Account {
    val version = when (val raw = reply.opt("session_version")) {
        is Long -> raw
        is Int -> raw.toLong()
        else -> throw PasswordChangeUnconfirmed()
    }
    if (reply.opt("success") != true || before.sessionVersion !in 1 until Long.MAX_VALUE ||
        version != before.sessionVersion + 1) throw PasswordChangeUnconfirmed()
    return Account(before.origin, before.fingerprint, before.userId, before.username, before.role, version)
}

internal fun confirmPasswordSubject(actor: Account, user: JSONObject, pending: Boolean) {
    val version = user.opt("session_version")
    if (user.opt("id") != actor.userId || user.opt("username") != actor.username || user.opt("role") != actor.role ||
        user.opt("auth_source") != CredentialSource.Local.wireValue ||
        user.opt("password_reset_required") != pending ||
        (version !is Long && version !is Int) || (version as Number).toLong() != actor.sessionVersion
    ) throw RequestError(401)
}
