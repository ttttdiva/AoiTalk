package com.aoitalk.mobile

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.security.KeyPairGenerator
import java.security.Signature
import java.util.Base64

class WorkspaceTest {
    private val item = Entry("id", "朝の予定", "紅茶", "active", "now", "manual", 1)
    private val page = Page(listOf(item), false)

    @Test fun selectedAuthenticationSourceIsAlwaysExplicit() {
        assertEquals("local", loginBody("x", "p", CredentialSource.Local).text("credential_source"))
        assertEquals("active_directory", loginBody("x", "p", CredentialSource.Directory).text("credential_source"))
    }

    @Test fun rejectRemoteHttpAndCredentials() {
        assertEquals("127.0.0.1", serverUrl("http://127.0.0.1:31000").host)
        listOf("http://example.org", "https://u:p@example.org", "https://example.org/?q=1",
            "https://example.org/prefix").forEach { assertTrue(runCatching { serverUrl(it) }.isFailure) }
    }

    @Test fun verifySignedServerIdentityAndRejectReplayOrChangedPin() {
        val root = DIRECT_AT
        val key = KeyPairGenerator.getInstance("Ed25519").generateKeyPair()
        val publicKey = key.public.encoded.takeLast(32).toByteArray()
        val fingerprint = sha256(publicKey)
        val nonce = "01234567890123456789"
        val signer = Signature.getInstance("Ed25519").apply {
            initSign(key.private)
            update("AoiTalk-Mobile-Server-Identity/v2\u0000$fingerprint\u0000$nonce\u0000$root".toByteArray())
        }
        val encoder = Base64.getUrlEncoder().withoutPadding()
        val json = JSONObject().put("protocol_version", 2).put("algorithm", "Ed25519")
            .put("nonce", nonce).put("target_namespace", root).put("server_id", fingerprint)
            .put("signature", encoder.encodeToString(signer.sign()))
            .put("public_key", encoder.encodeToString(publicKey))
        assertEquals(fingerprint, verifyProof(json, nonce, root, null))
        assertEquals(fingerprint, verifyProof(json, nonce, root, fingerprint))
        assertTrue(runCatching { verifyProof(json, nonce, root, "old") }.isFailure)
        assertTrue(runCatching { verifyProof(json, nonce + "a", root, null) }.isFailure)
        assertTrue(runCatching { verifyProof(json, nonce, root + "/other", null) }.isFailure)
        for (alias in listOf(SERVICE, DIRECT_DDNS, "https://$DIRECT_HOST")) {
            assertTrue(runCatching { verifyProof(json, nonce, alias, fingerprint) }.isFailure)
            assertTrue(runCatching {
                verifyProof(JSONObject(json.toString()).put("target_namespace", alias), nonce, alias, fingerprint)
            }.isFailure)
        }
        json.put("signature", encoder.encodeToString(ByteArray(64)))
        assertTrue(runCatching { verifyProof(json, nonce, root, null) }.isFailure)
    }

    @Test fun rejectInvalidVersionsAndDuplicateRows() {
        fun parse(vararg rows: Entry): Page {
            val array = org.json.JSONArray()
            rows.forEach { array.put(it.json()) }
            return parsePage(JSONObject().put("has_more", false).put("items", array))
        }
        assertEquals(page, parse(item))
        assertNull(parse(item.copy(version = null)).items.single().version)
        assertTrue(runCatching { parse(item.copy(version = 0)) }.isFailure)
        assertTrue(runCatching { parse(item, item) }.isFailure)
    }

    @Test fun offlineSearchUsesOnlyPersonalSnapshot() {
        assertEquals(page, filterCache(page, "紅茶"))
        assertEquals(page, filterCache(page, "予定"))
        assertTrue(filterCache(page, "別の項目").items.isEmpty())
    }

    @Test fun correctionsOnlyApplyToEditableMemories() {
        val state = Screen(signedIn = true, page = page, detail = item, draft = "コーヒー")
        assertTrue(state.canSubmit())
        assertFalse(state.copy(draft = " ").canSubmit())
        assertFalse(state.copy(draft = item.body).canSubmit())
        assertFalse(state.copy(busy = true).canSubmit())
        assertFalse(state.copy(detail = item.copy(version = null)).canSubmit())
        assertFalse(state.copy(signedIn = false).canSubmit())
        assertFalse(state.copy(pending = Correction("id", 1, "x", true)).canSubmit())
    }

    @Test fun savedNoticeDoesNotFollowSelectionToAnotherMemory() {
        val saved = Screen(signedIn = true, page = page, detail = item, message = "保存")
        assertNull(saved.selecting(null).selecting(item.copy(id = "other")).message)
        val offline = saved.copy(offline = true, message = "オフライン")
        assertEquals("オフライン", offline.selecting(null).message)
    }

    @Test fun refreshSelectsOnlyTheReplacementAndDropsOldDraft() {
        val replacement = item.copy(id = "other", version = 2)
        val state = Screen(signedIn = true, page = page, detail = item, draft = "コーヒー")
        val result = state.afterLoad("", Page(listOf(replacement), false), false, null, "other")
        assertEquals(replacement, result.detail)
        assertNull(result.draft)
        assertNull(state.afterLoad("", null, false, null).detail)
    }
}
