package com.aoitalk.mobile

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class NetworkRulesTest {
    @Test fun directIsOptInAndRequiresAnExactHomeAccountAndSsid() {
        for (login in listOf(SERVICE, HOME_LAN, DIRECT_DDNS, "$DIRECT_DDNS/at")) {
            val base = serverUrl(login)
            val default = NetworkRules.read(null, base)
            val selected = default.copy(cellular = DIRECT_AT, ssid = "Home")
            val route = NetworkRules.read(selected.json(), base)
            fun locations(name: String?) = route.choices(base, name, true).map { it.originName() }
            assertEquals(listOf(HOME_LAN, DIRECT_AT, SERVICE), locations("Home"))
            for (ssid in listOf(null, "", "Home ", "mobile"))
                assertEquals(listOf(DIRECT_AT, SERVICE), locations(ssid))
            assertEquals(listOf(base), route.choices(base, "Home", false))
            assertEquals(listOf(DIRECT_DDNS), paths(default, null))
            assertEquals(listOf(DIRECT_AT), paths(route, null))
        }
    }

    @Test fun onlyReachabilityFailuresPermitAnotherProbe() {
        assertTrue(java.net.UnknownHostException().routeUnavailable())
        assertTrue(java.net.NoRouteToHostException().routeUnavailable())
        assertTrue(java.net.SocketTimeoutException().routeUnavailable())
        assertTrue(java.net.ConnectException().routeUnavailable())
        assertFalse(java.io.IOException("cancelled").routeUnavailable())
        assertFalse(javax.net.ssl.SSLPeerUnverifiedException("pin").routeUnavailable())
        assertFalse(javax.net.ssl.SSLHandshakeException("certificate").routeUnavailable())
        assertFalse(java.net.ConnectException().apply {
            initCause(javax.net.ssl.SSLHandshakeException("TLS"))
        }.routeUnavailable())
    }

    @Test fun directUsesOneSignedNamespaceForFilesWsAndIdentity() {
        val direct = serverUrl(DIRECT_AT)
        for (path in listOf("/api/mobile/server-identity/challenge", "/api/files", "/ws"))
            assertEquals(DIRECT_AT + path, direct.resource(path).toString())
        for (url in listOf("https://$DIRECT_HOST", "https://$DIRECT_HOST:8443/at",
                "https://$DIRECT_HOST./at", "http://$DIRECT_HOST/at", "$DIRECT_AT/other"))
            assertThrows(IllegalArgumentException::class.java) { serverUrl(url) }
    }

    @Test fun defaultAndRestoredRoutesRequireExactExplicitSsidAndAllowAliases() {
        for (origin in listOf(HOME_LAN, SERVICE, DIRECT_DDNS)) {
            val base = serverUrl(origin)
            val defaults = NetworkRules.read(null, base)
            assertEquals("", defaults.ssid)
            assertEquals(listOf(DIRECT_DDNS), paths(defaults, "public"))
            val saved = NetworkRules.read(defaults.copy(ssid = " Home ").json(), base)
            assertEquals(listOf(HOME_LAN, DIRECT_DDNS), paths(saved, " Home "))
            for (ssid in listOf(null, "", "Home", " Home", "public", "<unknown ssid>"))
                assertEquals(listOf(DIRECT_DDNS), paths(saved, ssid))
            assertEquals(listOf(base), saved.choices(base, " Home ", false))
        }
    }

    @Test fun migrateLegacyHomeDefaultsButKeepManualOrDisabledProfiles() {
        val portal = serverUrl(SERVICE)
        val old = NetworkRules(true, "Test WiFi", HOME_LAN, gateway = true)
        fun legacy(value: NetworkRules) = value.json().apply { remove("routeVersion") }
        val migrated = NetworkRules.read(legacy(old), portal)
        assertEquals(listOf(HOME_LAN, DIRECT_DDNS), paths(migrated, old.ssid))
        assertEquals(listOf(DIRECT_DDNS), paths(migrated, null))
        assertEquals(old, NetworkRules.read(old.json(), portal))
        for (manual in listOf(rules, old.copy(enabled = false), old.copy(wifi = rules.wifi),
            old.copy(gateway = false, cellular = "http://100.100.2.3:3000"))) {
            assertEquals(manual, NetworkRules.read(legacy(manual), portal))
        }
        assertEquals(old, NetworkRules.read(legacy(old), primary))
        assertEquals(NetworkRules(), NetworkRules.read(null, primary))
    }

    @Test fun shareOnlyHomePreferencesOfTheSameSignedUser() {
        fun owner(url: String, user: String = "a", key: String = "f") =
            Account(serverUrl(url), key.repeat(64), user, "test", "user", 1)
        val local = owner(HOME_LAN)
        assertNotEquals(local.scope, owner(SERVICE).scope)
        assertEquals(local.homeSettingsKey(), owner(SERVICE).homeSettingsKey())
        assertNotEquals(local.homeSettingsKey(), owner(SERVICE, "b").homeSettingsKey())
        assertNotEquals(local.homeSettingsKey(), owner(SERVICE, key = "e").homeSettingsKey())
    }

    private val primary = serverUrl("https://main.example.org")
    private val rules = NetworkRules(true, "My WiFi", "https://home.example.org", "https://other.example.org")
    private fun paths(config: NetworkRules, ssid: String?, aliases: Boolean = true) =
        config.choices(primary, ssid, aliases).map { it.originName() }

    @Test fun onlyExactWifiMatchesAndNeverAnUnavailableSsid() {
        val fallback = listOf("https://other.example.org")
        for (ssid in listOf(null, "", "my wifi", "public")) assertEquals(fallback, paths(rules, ssid))
        assertEquals(listOf("https://home.example.org", "https://other.example.org"), paths(rules, "My WiFi"))
    }

    @Test fun gatewayDoesNotFallBackToTheDirectEndpoint() {
        val gateway = rules.copy(gateway = true)
        assertEquals(listOf(SERVICE), paths(gateway, null))
        assertEquals(listOf("https://home.example.org", SERVICE), paths(gateway, "My WiFi"))
        assertEquals(listOf(SERVICE), paths(gateway.copy(enabled = false), "My WiFi"))
        assertEquals(listOf(primary.originName()), paths(gateway, "My WiFi", aliases = false))
    }

    @Test fun importLanAndTailnetAndKeepGatewaySeparate() {
        val local = "http://192.168.1.20:8000"
        val tail = "http://100.100.2.3:3000"
        val imported = NetworkRules.read(rules.copy(wifi = local, cellular = tail).json(), primary)
        assertEquals(listOf(local, tail), paths(imported, "My WiFi"))
        assertEquals(listOf(tail), paths(imported, null))
        assertEquals(listOf(local, SERVICE), paths(imported.copy(gateway = true), "My WiFi"))
        assertEquals(listOf("https://my.ddns.example"), paths(imported.copy(cellular = "https://my.ddns.example"), null))
    }

    @Test fun scopedHttpTransportUsesOriginalAuthorityAndNoProxy() {
        val client = secureClient().withLocalRoutes()
        for (ip in listOf("10.0.0.2", "172.16.0.1", "172.31.255.254", "192.168.1.1", "100.64.0.1", "100.127.255.254")) {
            val url = serverUrl("http://$ip:8000")
            val probe = client.newBuilder().addInterceptor { chain ->
                val request = chain.request()
                assertEquals("$ip:8000", request.header("Host"))
                assertEquals(ip, client.dns.lookup(request.url.host).single().hostAddress)
                assertEquals(listOf(java.net.Proxy.NO_PROXY), client.proxySelector.select(request.url.toUri()))
                okhttp3.Response.Builder().request(request).protocol(okhttp3.Protocol.HTTP_1_1)
                    .code(200).message("OK").body(okhttp3.ResponseBody.create(null, "")).build()
            }.build()
            probe.newCall(okhttp3.Request.Builder().url(url).build()).execute().use { assertEquals(url, it.request.url) }
        }
        for (host in listOf("100.63.255.255", "100.128.0.0", "172.15.0.1", "172.32.0.1",
                "192.169.1.1", "10.0.0.1.example", "169.254.169.254", "az-vnetspace.com/at"))
            assertThrows(IllegalArgumentException::class.java) { serverUrl("http://$host") }
    }

    @Test fun configurationDoesNotAcceptSilentDowngradesOrRedirects() {
        assertEquals(rules, NetworkRules.read(rules.json(), primary))
        assertThrows(IllegalArgumentException::class.java) { rules.copy(wifi = "http://example.org").validated() }
        assertThrows(IllegalArgumentException::class.java) { rules.copy(wifi = SERVICE).validated() }
        assertThrows(IllegalArgumentException::class.java) { rules.copy(ssid = " ").validated() }
        val other = JSONObject().put("mode", "gateway").put("portalUrl", "https://wrong.example.org")
        assertThrows(IllegalArgumentException::class.java) { NetworkRules.read(other, primary) }
    }
}
