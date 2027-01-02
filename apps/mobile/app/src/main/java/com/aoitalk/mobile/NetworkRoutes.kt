package com.aoitalk.mobile

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.wifi.WifiManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import okhttp3.HttpUrl
import org.json.JSONObject

internal const val HOME_LAN = "http://192.168.0.1:3000"
internal const val DIRECT_HOST = "at.direct.nk-h01.f5.si"
internal const val DIRECT_AT = "https://$DIRECT_HOST/at"
internal const val DIRECT_DDNS = "https://nk-h01.f5.si"

// The account and its storage keep the login origin. Only the signed HTTP
// destination changes. Never derive a home SSID from an Internet login.
internal fun usesHomeRoutes(origin: HttpUrl): Boolean =
    origin.originName() in setOf(HOME_LAN, SERVICE, DIRECT_DDNS, "$DIRECT_DDNS/at")

internal data class NetworkRules(
    val enabled: Boolean = false,
    val ssid: String = "",
    val wifi: String = "",
    val cellular: String = "",
    val gateway: Boolean = false,
) {
    fun isHomePolicy() = enabled && !gateway && cellular in setOf(DIRECT_DDNS, DIRECT_AT) && wifi == HOME_LAN

    private fun migrate(base: HttpUrl): NetworkRules {
        if (!usesHomeRoutes(base)) return this
        // Custom routes and deliberately disabled profiles belong to their original server.
        if (!enabled && (ssid.isNotEmpty() || wifi.isNotEmpty() || cellular.isNotEmpty())) return this
        if (wifi.isNotEmpty() && wifi != HOME_LAN) return this
        if (cellular.isNotEmpty() && cellular != DIRECT_DDNS) return this
        return NetworkRules(true, ssid, HOME_LAN, DIRECT_DDNS)
    }

    fun choices(primary: HttpUrl, observed: String?, allowAliases: Boolean): List<HttpUrl> {
        if (!allowAliases) return listOf(primary)
        if (!enabled) return listOf(if (gateway) serverUrl(SERVICE) else primary)
        val internet = when {
            gateway -> serverUrl(SERVICE)
            cellular.isNotBlank() -> serverUrl(cellular)
            else -> primary
        }
        val local = wifi.takeIf {
            it.isNotBlank() && ssid.isNotBlank() && observed != null && ssid == observed
        }?.let(::serverUrl)
        // A manually configured server must not acquire a Portal fallback.
        val fallback = if (usesHomeRoutes(primary) && isHomePolicy() && cellular == DIRECT_AT)
            serverUrl(SERVICE) else null
        return listOfNotNull(local, internet, fallback).distinct()
    }

    fun validated(): NetworkRules {
        if (!enabled) return this
        require(ssid.isNotBlank() == wifi.isNotBlank() || (ssid.isEmpty() && isHomePolicy()))
        val address = wifi.takeIf { it.isNotBlank() }?.let(::serverUrl)
        require(address?.originName() !in setOf(SERVICE, DIRECT_AT))
        if (!gateway && cellular.isNotBlank()) require(serverUrl(cellular).originName() != SERVICE)
        return copy(wifi = address?.originName().orEmpty(), cellular = cellular.trim())
    }

    fun json(): JSONObject = JSONObject().put("routeVersion", 2).put("enabled", enabled).put("wifiSsid", ssid)
        .put("wifiApiUrl", wifi).put("cellularApiUrl", cellular)
        .put("mode", if (gateway) "gateway" else "direct")

    companion object {
        fun read(settings: JSONObject?, base: HttpUrl): NetworkRules {
            if (settings == null) return NetworkRules().migrate(base)
            if (settings.opt("mode") == "gateway") {
                val issuer = settings.stringOrNull("portalUrl")?.trimEnd('/') ?: PORTAL
                require(issuer == PORTAL)
            }
            val saved = NetworkRules(
                settings.opt("enabled") == true,
                settings.optString("wifiSsid", ""), settings.label("wifiApiUrl"),
                settings.label("cellularApiUrl"), settings.opt("mode") == "gateway",
            )
            // Migrate pre-419 gateway defaults once. Preserve deliberate changes made later.
            return (if (settings.optInt("routeVersion", 0) < 2) saved.migrate(base) else saved).validated()
        }
    }
}

/** An unavailable or redacted SSID is never evidence of being on the selected Wi-Fi. */
@Suppress("DEPRECATION")
internal fun activeSsid(context: Context): String? {
    if (context.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED)
        return null
    return runCatching {
        val cm = context.getSystemService(ConnectivityManager::class.java)
        val caps = cm.getNetworkCapabilities(cm.activeNetwork) ?: return null
        if (!caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) return null
        val wifi = context.applicationContext.getSystemService(WifiManager::class.java)
        wifi.connectionInfo?.ssid?.removeSurrounding("\"")?.takeIf {
            it.isNotBlank() && it != "<unknown ssid>" && it != "0x"
        }
    }.getOrNull()
}

@Composable
internal fun NetworkSettings(client: AuthenticatedClient) {
    val action = rememberAction()
    val context = LocalContext.current
    Load(client, action.revision, fetch = { client.rules() }) { saved ->
        val automatic = usesHomeRoutes(client.account.origin) && saved.isHomePolicy()
        var enabled by remember(saved) { mutableStateOf(if (automatic) saved.ssid.isNotBlank() else saved.enabled) }
        var ssid by remember(saved) { mutableStateOf(saved.ssid) }
        var wifi by remember(saved) { mutableStateOf(saved.wifi) }
        var direct by remember(saved) { mutableStateOf(saved.cellular) }
        var gateway by remember(saved) { mutableStateOf(saved.gateway) }
        var candidate by remember { mutableStateOf<String?>(null) }
        var capture by remember { mutableStateOf(false) }
        val permissions = arrayOf(Manifest.permission.ACCESS_COARSE_LOCATION, Manifest.permission.ACCESS_FINE_LOCATION)
        val read = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
            val observed = activeSsid(context)
            if (observed == null) action.message = "Wi-Fi 名を取得できません。正確な位置情報の許可と端末の位置情報設定を確認してください。"
            else if (capture) candidate = observed
            else action.message = "Wi-Fi 名を取得できます。"
        }
        candidate?.let { name ->
            Confirm("「$name」は自宅の Wi-Fi ですか？", "入力する", { candidate = null }) {
                ssid = name
                candidate = null
            }
        }
        Sheet {
            ItemRow(client.server, client.currentRoute(), "基本接続先・最後に確認した経路")
            if (!client.canRoute()) {
                Notice("このセッションはログインした接続先だけで利用できます。")
                return@Sheet
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("自宅の Wi-Fi で LAN に切り替える", Modifier.weight(1f))
                Switch(enabled, { enabled = it })
            }
            if (automatic && !gateway && direct in setOf(DIRECT_DDNS, DIRECT_AT)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("外出先で自宅への直結を優先する", Modifier.weight(1f))
                    Switch(direct == DIRECT_AT, { direct = if (it) DIRECT_AT else DIRECT_DDNS })
                }
                if (direct == DIRECT_AT) Notice("直結先に届かないときだけ、連携済みのポータルを試します。")
            }
            if (enabled) {
                Notice("自宅で取得するか、Wi-Fi 名（SSID）を手入力して保存します。判定には正確な位置情報の許可と端末の位置情報が必要です。")
                TextFieldLine("自宅の Wi-Fi 名", ssid, { ssid = it })
                TextButton({
                    capture = true
                    read.launch(permissions)
                }) { Text("現在の Wi-Fi 名を取得") }
                TextButton({ capture = false; read.launch(permissions) }) { Text("名前を変えずに取得権限を確認") }
                TextFieldLine("自宅 LAN の URL", wifi, { wifi = it })
                if (automatic) Notice("名前が一致した時だけ LAN を優先します。")
                OptionPicker("インターネット", if (gateway) "gateway" else "direct",
                    listOf("direct" to "DDNS・Tailscale など", "gateway" to "ポータル（Gateway）")) { gateway = it == "gateway" }
                if (!gateway) TextFieldLine("直接接続先（省略時は基本接続先）", direct, { direct = it })
                Notice("同じ署名のサーバーにだけ接続します。")
                if (wifi.trim().startsWith("http:", true) || (!gateway && direct.trim().startsWith("http:", true)))
                    Notice("HTTP は通信を暗号化しません。信頼できる LAN または Tailscale 内で使ってください。")
            }
            if (automatic && !enabled && direct == DIRECT_DDNS) Notice("Wi-Fi 名を指定するまで DDNS（$DIRECT_DDNS）を使います。")
            ActionStatus(action)
            Button({
                action.run {
                    val rules = runCatching {
                        if (automatic && !enabled) {
                            saved.copy(ssid = "", cellular = if (direct == DIRECT_AT) DIRECT_AT else DIRECT_DDNS)
                        } else if (automatic && (ssid.isBlank() || wifi.isBlank())) {
                            throw IllegalArgumentException()
                        } else NetworkRules(enabled, ssid, wifi, direct, gateway).validated()
                    }
                    if (rules.isFailure) {
                        action.message = "Wi-Fi 名と接続先を確認してください。HTTP は LAN・Tailscale の IP アドレスで使えます。"
                    } else {
                        client.changeNetworkRules(rules.getOrThrow())
                        try {
                            client.get("/api/v2/session", cache = false)
                            action.refresh("保存しました。接続先は ${client.currentRoute()} です。")
                        } catch (_: java.io.IOException) {
                            action.refresh("保存しました。接続先を確認できませんでした。")
                        }
                    }
                }
            }, enabled = !action.busy) { Text("保存") }
        }
    }
}
