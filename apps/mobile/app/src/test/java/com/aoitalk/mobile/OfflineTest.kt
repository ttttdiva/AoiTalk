package com.aoitalk.mobile

import com.aoitalk.mobile.settings.lanEndpoint
import com.aoitalk.mobile.settings.powerRoute
import com.aoitalk.mobile.settings.powerSignature
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class OfflineUnitTest {
    @Test fun localFilesStayInVirtualRoot() {
        assertEquals("旅行/写真", localPath("/旅行//写真/"))
        assertEquals("旅行/写真", localPath("旅行\\写真"))
        assertEquals("旅行", parentFolder("旅行/写真"))
        assertEquals("", parentFolder("旅行"))
        for (invalid in listOf("a/../b", "./x", "C:\\test", "a\u0000b", "../other")) {
            assertThrows(IllegalArgumentException::class.java) { localPath(invalid) }
        }
        assertNotEquals(fileKey("a", "notes.txt"), fileKey("b", "notes.txt"))
        assertNotEquals(fileKey(null, "notes.txt"), fileKey("a", "notes.txt"))
    }

    @Test fun lanSettingsRejectPublicOriginsAndPaths() {
        assertEquals("http://192.168.1.2:6197", lanEndpoint("http://192.168.1.2:6197/"))
        for (address in listOf("https://outside.invalid", "https://192.168.1.2/path",
                "https://192.168.1.2?x=1", "http://203.0.113.10", "http://172.32.10.1")) {
            assertThrows(IllegalArgumentException::class.java) { lanEndpoint(address) }
        }
    }

    @Test fun signedLanClientNeverUsesSystemDnsAndRejectsCrossServerPairing() {
        val registration = "https://example.org"
        val data = JSONObject().put("serverFingerprint", registration).put("protocol", 1)
            .put("key", "a".repeat(32)).put("lan_url", "http://192.168.1.20:6197")
        val (target, transport) = powerRoute(data, registration)
        assertEquals("192.168.1.20", transport.dns.lookup(target.host).single().hostAddress)
        assertEquals(java.net.Proxy.NO_PROXY, transport.proxy)
        assertFalse(transport.followRedirects)
        assertThrows(IllegalArgumentException::class.java) { transport.dns.lookup("example.org") }
        assertThrows(IllegalArgumentException::class.java) { powerRoute(data, "https://another.example.org") }
        val first = powerSignature("a".repeat(32), "response 1")
        assertNotEquals(first, powerSignature("a".repeat(32), "response 2"))
    }

    @Test fun nativePowerVectorsMatchTheExistingServerWithoutNetworkTraffic() {
        val nonce = "b".repeat(32)
        val request = listOf("aoitalk-power-request:v1", "GET", "/power/v1/status", "1700000000",
            nonce, sha256(ByteArray(0))).joinToString("\n")
        val response = listOf("aoitalk-power-response:v1", nonce, "200",
            sha256("{\"state\":\"running\"}".toByteArray())).joinToString("\n")
        assertEquals("3fd39d1f1509e5d3666dfcdbf77970e59b60d6acd2abac77a34e78c8e3a8153b",
            powerSignature("a".repeat(32), request))
        assertEquals("d90c095917c5c2b95269524e3535d81943854cbe1c453e4f1e61f5960ed9df45",
            powerSignature("a".repeat(32), response))
    }

    @Test fun projectsKeepNamesakesButDropDuplicatesAndRevokedAccess() {
        val denied = JSONObject().put("permissions", JSONObject().put("read", false))
        fun row(id: String) = JSONObject().put("id", id).put("name", "Inbox").put("owner_id", "other")
        val rows = listOf(row("a"), row("a"), row("b"), row("hidden").put("membership", denied))
        val visible = permittedProjects(rows, "member", "user")
        assertEquals(listOf("a", "b"), visible.map { it.text("id") })
    }
}
