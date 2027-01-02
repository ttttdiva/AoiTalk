package com.aoitalk.mobile.settings

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.IOException
import java.net.InetAddress
import java.net.Proxy
import java.net.URI
import java.util.concurrent.TimeUnit
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.UUID
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

internal fun powerSignature(key: String, message: String): String =
    Mac.getInstance("HmacSHA256").run {
        init(SecretKeySpec(key.toByteArray(), "HmacSHA256"))
        doFinal(message.toByteArray()).joinToString("") { "%02x".format(it) }
    }

private const val POWER_HOST = "power.aoitalk.invalid"

/** Never resolve a user-supplied DNS name. Only a registered numeric LAN address is eligible. */
private fun privateAddress(host: String): InetAddress {
    if (host.contains(':')) {
        require(host.matches(Regex("[a-f0-9:]+")))
        val ip = InetAddress.getByName(host)
        val bytes = ip.address
        require(bytes.size == 16 && (ip.isLoopbackAddress || ip.isLinkLocalAddress ||
            (bytes[0].toInt() and 0xfe) == 0xfc))
        return ip
    }
    val parts = host.split('.').map { it.toIntOrNull() ?: -1 }
    require(parts.size == 4 && parts.all { it in 0..255 })
    require(parts[0] in setOf(10, 127) || parts[0] == 192 && parts[1] == 168 ||
        parts[0] == 172 && parts[1] in 16..31 || parts[0] == 169 && parts[1] == 254)
    return InetAddress.getByAddress(ByteArray(4) { parts[it].toByte() })
}

internal fun lanEndpoint(url: String): String {
    val raw = URI(url)
    require(raw.rawUserInfo == null && raw.rawPath in setOf("", "/") && raw.rawQuery == null &&
        raw.rawFragment == null && raw.host != null)
    val address = url.toHttpUrl()
    require(address.scheme == "http")
    privateAddress(address.host)
    return address.originName()
}

internal fun powerRoute(config: JSONObject, registration: String): Pair<okhttp3.HttpUrl, okhttp3.OkHttpClient> {
    require(config.text("serverFingerprint") == registration && config.getInt("protocol") == 1)
    require(config.text("key").matches(Regex("[A-Za-z0-9_-]{32,128}")))
    val registered = lanEndpoint(config.text("lan_url")).toHttpUrl()
    val ip = privateAddress(registered.host)
    // Android's manifest cannot express LAN ranges. One reserved non-public host
    // is bound directly to the validated numeric pairing; no system DNS, proxy,
    // application credentials, cookies or redirects participate in this transport.
    val target = registered.newBuilder().host(POWER_HOST).build()
    val transport = secureClient().newBuilder()
        .proxy(Proxy.NO_PROXY)
        .dns(object : okhttp3.Dns {
            override fun lookup(hostname: String): List<InetAddress> {
                require(hostname == POWER_HOST)
                return listOf(ip)
            }
        })
        .addNetworkInterceptor { chain ->
            val req = chain.request()
            require(req.url.host == POWER_HOST && req.url.port == registered.port &&
                req.url.encodedPath in setOf("/power/v1/status", "/power/v1/start", "/power/v1/stop") &&
                req.url.query == null && chain.connection()?.route()?.socketAddress?.address == ip &&
                req.header("Authorization") == null && req.header(GATEWAY_HEADER) == null && req.header("Cookie") == null)
            chain.proceed(req)
        }
        .build()
    return target to transport
}

private suspend fun lan(client: MobileClient, action: String): String {
    val saved = client.readSecret("power.lan") ?: throw ProtocolError()
    return signedPower(JSONObject(saved), client.server, action)
}

internal suspend fun signedPower(config: JSONObject, registration: String, action: String): String = withContext(Dispatchers.IO) {
    val timeout = when (action) {
        "status" -> 8L
        "start" -> 20L
        "stop" -> 35L
        else -> throw ProtocolError()
    }
    val (target, transport) = powerRoute(config, registration)
    val key = config.text("key")
    val path = "/power/v1/$action"
    val method = if (action == "status") "GET" else "POST"
    val time = (System.currentTimeMillis() / 1000L).toString()
    val nonce = ByteArray(16).also { SecureRandom().nextBytes(it) }.joinToString("") { "%02x".format(it) }
    val message = listOf("aoitalk-power-request:v1", method, path, time, nonce, sha256(ByteArray(0))).joinToString("\n")
    val request = Request.Builder().url(target.newBuilder().encodedPath(path).build())
        .header("X-AoiTalk-Power-Time", time).header("X-AoiTalk-Power-Nonce", nonce)
        .header("X-AoiTalk-Power-Signature", powerSignature(key, message))
    if (method == "POST") request.post(ByteArray(0).toRequestBody())
    transport.newBuilder().callTimeout(timeout, TimeUnit.SECONDS).readTimeout(timeout, TimeUnit.SECONDS)
        .build().newCall(request.build()).execute().use {
        if (kotlin.math.abs(System.currentTimeMillis() / 1000 - time.toLong()) > 120L) throw IdentityError()
        val result = it.boundedText(65536)
        val proof = it.header("X-AoiTalk-Power-Signature") ?: throw IdentityError()
        val data = listOf("aoitalk-power-response:v1", nonce, it.code.toString(), sha256(result.toByteArray()))
        val expected = powerSignature(key, data.joinToString("\n"))
        if (!MessageDigest.isEqual(proof.toByteArray(), expected.toByteArray())) throw IdentityError()
        if (!it.isSuccessful) throw RequestError(it.code)
        JSONObject(result).text("state").also { state ->
            if (state !in setOf("running", "starting", "stopping", "stopped", "error")) throw ProtocolError()
        }
    }
}

private suspend fun AuthenticatedClient.powerState(home: Boolean): String = withContext(Dispatchers.IO) {
    if (home) lan(this@powerState, "status") else portal.runtimeStatus()
}

private suspend fun AuthenticatedClient.power(action: String, home: Boolean): String = withContext(Dispatchers.IO) {
    when (action) {
        "status" -> powerState(home)
        "resume" -> { hold(false); "resumed" }
        "start" -> {
            val result = if (home) lan(this@power, "start") else {
                portal.ready(force = true)
                portal.runtimeStatus()
            }
            if (result == "running" || result == "starting") hold(false)
            result
        }
        "stop" -> {
            check(role == "admin")
            val observed = powerState(home)
            if (observed != "running") return@withContext observed
            val boot = if (home) null else get("/api/health").obj().text("boot_id")
            try {
                if (home) {
                    val outcome = lan(this@power, "stop")
                    require(outcome == "stopped" || outcome == "stopping")
                } else {
                    val payload = JSONObject().put("operation_id", UUID.randomUUID().toString()).put("expected_boot_id", boot)
                    if (!send("POST", "/api/admin/shutdown", payload).obj().optBoolean("success")) {
                        throw ProtocolError()
                    }
                }
                hold(true)
            } catch (failure: Exception) {
                if (failure is RequestError && failure.status in setOf(400, 401, 403, 404, 409, 422)) throw failure
                hold(true)
                if (failure is kotlinx.coroutines.CancellationException) throw failure
                return@withContext "uncertain"
            }
            if (!home) delay(30_000)
            val end = System.nanoTime() + 150_000_000_000L
            var last = "uncertain"
            while (System.nanoTime() < end) {
                last = try { powerState(home) } catch (_: IOException) { "uncertain" }
                if (last == "stopped") return@withContext last
                delay(3000)
            }
            if (last == "running") hold(false)
            "uncertain"
        }
        else -> throw ProtocolError()
    }
}

@Composable
internal fun ServerPower(client: AuthenticatedClient) {
    val action = rememberAction()
    var home by remember { mutableStateOf(client.server != SERVICE) }
    var confirm by remember { mutableStateOf<String?>(null) }
    var state by remember { mutableStateOf("") }
    val gateway = client.server == SERVICE
    fun perform(operation: String) {
        action.run {
            state = ""
            state = client.power(operation, home)
        }
    }
    confirm?.let { verb ->
        val title = if (verb == "start") "PC の AoiTalk を起動しますか？" else "PC の AoiTalk を停止しますか？"
        Confirm(title, if (verb == "start") "起動" else "停止", { confirm = null }) { perform(verb) }
    }
    Sheet {
        if (gateway) OptionPicker("接続", if (home) "home" else "gateway",
            listOf("home" to "自宅 LAN", "gateway" to "Gateway")) {
            if (!action.busy) {
                home = it == "home"
                state = ""
            }
        }
        if (home && client.role == "admin") {
            OutlinedButton({
                action.run {
                    val data = client.get("/api/power/lan-control").obj()
                    if (data.opt("enabled") == true && data.optInt("protocol") == 1) {
                        val pairing = data.put("serverFingerprint", client.server)
                        powerRoute(pairing, client.server)
                        client.registerPower(pairing)
                        action.message = "自宅 LAN の設定を登録しました。"
                    } else action.message = "このサーバーでは LAN 連携を利用できません。"
                }
            }, enabled = !action.busy) { Text("自宅 LAN を登録") }
        }
        if (home && client.role != "admin") Notice("自宅 LAN の操作には管理者権限が必要です。")
        val allowed = !action.busy && (!home || client.role == "admin")
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedButton({ perform("status") }, enabled = allowed) { Text("状態確認") }
            Button({ confirm = "start" }, enabled = allowed) { Text("起動") }
            if (client.role == "admin") TextButton({ confirm = "stop" }, enabled = allowed) { Text("停止") }
        }
        ActionStatus(action)
        if (state.isNotEmpty()) {
            Notice(when (state) {
                "running" -> "稼働中です。"
                "starting" -> "起動中です。"
                "stopped" -> "停止を確認しました。"
                "stopping" -> "停止中です。"
                "resumed" -> "この端末の接続を再開しました。"
                else -> "状態を確認できませんでした。"
            })
        }
        TextButton({ perform("resume") }, enabled = !action.busy) { Text("接続を再開") }
    }
}
