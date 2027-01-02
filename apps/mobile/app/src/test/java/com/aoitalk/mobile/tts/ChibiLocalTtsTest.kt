package com.aoitalk.mobile.tts

import android.net.Uri
import com.aoitalk.mobile.JsonReply
import com.aoitalk.mobile.MobileClient
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.ByteArrayInputStream
import java.io.File
import java.io.IOException
import java.io.InputStream

class ChibiLocalTtsTest {

    @get:Rule
    val tempFolder = TemporaryFolder()

    @Test
    fun catalogManifestMatchesPinnedV020AndExcludesForbiddenModels() {
        assertEquals("0.6.0", CHIBI_RUNTIME_VERSION)
        assertEquals(3, CHIBI_MODEL_ASSETS.size)
        assertEquals(10_059_030L, CHIBI_TOTAL_BYTES)
        for (asset in CHIBI_MODEL_ASSETS) {
            val lower = (asset.filename + " " + asset.url).lowercase()
            assertFalse(lower.contains("asr"))
            assertFalse(lower.contains("llm"))
            assertFalse(lower.contains("mecari"))
        }
    }

    @Test
    fun trainedVoiceValidationAndEnumMapping() {
        assertEquals(ChibiVoice.MEIKA_HIME, ChibiVoice.fromId("meika-hime"))
        assertTrue(ChibiVoice.MEIKA_HIME.isTrained)
        assertFalse(ChibiVoice.MIO.isTrained)
        assertFalse(ChibiVoice.YAMATO.isTrained)

        assertTrue(isSafeTrainedVoiceId("meika-hime"))
        assertFalse(isSafeTrainedVoiceId("../evil"))
        assertFalse(isSafeTrainedVoiceId(""))

        assertTrue(isSafeTrainedModelFilename("chibi-tts-meika-hime-int4.gguf"))
        assertFalse(isSafeTrainedModelFilename("chibi-tts-int4.gguf"))
        assertFalse(isSafeTrainedModelFilename("../chibi-tts-meika-hime-int4.gguf"))
        assertFalse(isSafeTrainedModelFilename("model.bin"))
    }

    @Test
    fun verifyModelBytesAndFileChecksSizeAndSha256() {
        val sample = "hello chibi-tts".toByteArray(Charsets.UTF_8)
        val expectedHash = sha256Hex(sample)
        val asset = ChibiModelAsset(
            id = "test",
            filename = "sample.bin",
            label = "Sample",
            size = sample.size.toLong(),
            sha256 = expectedHash,
            url = "https://example.invalid/sample.bin",
        )

        val okBytes = verifyModelBytes(asset, sample)
        assertTrue(okBytes is VerifyAssetResult.Ok)

        val badSize = verifyModelBytes(asset, sample + byteArrayOf(0))
        assertTrue(badSize is VerifyAssetResult.Failed)

        val mutated = sample.copyOf().also { it[0] = (it[0].toInt() xor 0xFF).toByte() }
        val badHash = verifyModelBytes(asset, mutated)
        assertTrue(badHash is VerifyAssetResult.Failed)

        val file = tempFolder.newFile("sample.bin")
        file.writeBytes(sample)
        assertTrue(verifyModelFile(asset, file) is VerifyAssetResult.Ok)
        file.writeBytes(mutated)
        assertTrue(verifyModelFile(asset, file) is VerifyAssetResult.Failed)
    }

    @Test
    fun clampSpeedAndCharacterVoiceSeparation() {
        assertEquals(0.7f, clampSpeed(0.2f), 0.001f)
        assertEquals(1.5f, clampSpeed(2.5f), 0.001f)
        assertEquals(1.15f, clampSpeed(1.154f), 0.001f)
        assertEquals(1.0f, clampSpeed(Float.NaN), 0.001f)

        val settings = ChibiLocalTtsSettings(
            voice = ChibiVoice.MIO,
            characterVoices = mapOf("hime" to ChibiVoice.MEIKA_HIME),
        )
        assertEquals(ChibiVoice.MEIKA_HIME, settings.voiceForCharacter("hime"))
        assertEquals(ChibiVoice.MIO, settings.voiceForCharacter("other"))
        assertEquals(ChibiVoice.MIO, settings.voiceForCharacter(null))
    }

    @Test
    fun preprocessStripsMarkdownCodeUrlsEmojisAndSymbols() {
        val md = """
            # 見出しテスト 🎉
            こんにちは、**AoiTalk** です。[公式サイト](https://example.com/docs) や https://example.org/raw も見てね。
            ![画像](https://example.com/a.png)
            `mio` は読まれるけど `src/features/local-tts/worker.ts` や `--force` は飛ばします。
            ```kotlin
            fun secretCode() = 42
            ```
            ★重要★ 次の文です！
        """.trimIndent()

        val cleaned = ChibiPreprocess.preprocessForTts(md)
        assertTrue(cleaned.contains("見出しテスト"))
        assertTrue(cleaned.contains("こんにちは、AoiTalk です。公式サイト や も見てね。"))
        assertTrue(cleaned.contains("mio"))
        assertFalse(cleaned.contains("https://"))
        assertFalse(cleaned.contains("secretCode"))
        assertFalse(cleaned.contains("worker.ts"))
        assertFalse(cleaned.contains("--force"))
        assertFalse(cleaned.contains("🎉"))
        assertFalse(cleaned.contains("★"))
        assertFalse(cleaned.contains("![画像]"))
    }

    @Test
    fun splitSentencesAndStreamingBufferEmitIncrementally() {
        val sentences = ChibiPreprocess.splitSentences("こんにちは！元気ですか？「はい！」とても元気です。")
        assertEquals(listOf("こんにちは！", "元気ですか？", "「はい！」", "とても元気です。"), sentences)

        val buffer = StreamSentenceBuffer(maxChars = 80)
        // Incomplete first sentence should stay buffered
        assertEquals(emptyList<String>(), buffer.push("これはテスト"))
        // Once terminated, first sentence emits immediately
        assertEquals(listOf("これはテストです。"), buffer.push("これはテストです。次の"))
        // Completed sentence before an unclosed fenced code block emits immediately while code block is suppressed
        assertEquals(
            listOf("次の文です。"),
            buffer.push("これはテストです。次の文です。\n```kotlin\nval x = 1"),
        )
        // Once code block closes and text continues, code is skipped and incomplete tail stays buffered
        assertEquals(
            emptyList<String>(),
            buffer.push("これはテストです。次の文です。\n```kotlin\nval x = 1\n```\n最後の文"),
        )
        // Flush emits remaining tail
        assertEquals(
            listOf("最後の文"),
            buffer.flush("これはテストです。次の文です。\n```kotlin\nval x = 1\n```\n最後の文"),
        )
    }

    @Test
    fun modelRepositoryPersistsSettingsAndRejectsUnapprovedStreams() = runBlocking {
        val root = tempFolder.newFolder("chibi-tts")
        val repo = ChibiModelRepository(rootDir = root)

        val initial = repo.status(verifyHash = false)
        assertFalse(initial.installed)
        assertEquals(3, initial.missingOrInvalid.size)
        assertEquals("chibi-tts-int4.gguf", repo.activeTtsFilename())

        val saved = ChibiLocalTtsSettings(
            autoRead = true,
            voice = ChibiVoice.MEIKA_HIME,
            speed = 1.25f,
            backendMode = ChibiBackendMode.SIMD,
            characterVoices = mapOf("hime" to ChibiVoice.MEIKA_HIME),
        )
        repo.saveSettings(saved)
        val loaded = repo.readSettings()
        assertEquals(saved, loaded)

        // Allowlist check: arbitrary or traversal filenames must return null
        assertNull(repo.openModelStream("asr.gguf"))
        assertNull(repo.openModelStream("../settings.json"))

        // Create dummy file with wrong size -> still not installed
        val modelsDir = File(root, "models").apply { mkdirs() }
        File(modelsDir, "words.tsv").writeBytes(ByteArray(10))
        assertFalse(repo.status(verifyHash = false).installed)
        assertNull(repo.openModelStream("words.tsv"))

        // Uninstall cleans up directory
        val afterUninstall = repo.uninstall()
        assertFalse(afterUninstall.installed)
        assertEquals(0L, afterUninstall.totalBytesOnDisk)
        assertNotNull(repo.readSettings())
    }

    @Test
    fun trainedVoiceInstallVerifiesSha256ActivatesModelAndUninstallReverts() = runBlocking {
        val root = tempFolder.newFolder("chibi-tts-trained")
        val repo = ChibiModelRepository(rootDir = root)
        val payload = "fake-gguf-meika-hime-payload".toByteArray(Charsets.UTF_8)
        val sha = sha256Hex(payload)
        val asset = ChibiTrainedVoiceAsset(
            id = "meika-hime",
            displayName = "鳴花ヒメ",
            filename = "chibi-tts-meika-hime-int4.gguf",
            size = payload.size.toLong(),
            sha256 = sha,
            voicesInModel = listOf("yamato", "mio", "meika-hime"),
            downloadPath = "/api/local-tts/voices/meika-hime/model.gguf",
        )

        val fakeClient = FakeStreamClient(mapOf(asset.downloadPath to payload))
        val afterInstall = repo.installTrainedVoice(fakeClient, asset)
        assertEquals(1, afterInstall.installedTrainedVoices.size)
        assertEquals("meika-hime", afterInstall.installedTrainedVoices.first().id)
        assertEquals("chibi-tts-meika-hime-int4.gguf", repo.activeTtsFilename())
        repo.openModelStream("chibi-tts-meika-hime-int4.gguf").use { stream ->
            assertNotNull(stream)
            assertEquals(payload.size, stream!!.readBytes().size)
        }

        // SHA-256 mismatch must fail and not persist
        val badAsset = asset.copy(
            id = "bad-voice",
            filename = "chibi-tts-bad-int4.gguf",
            sha256 = "0".repeat(64),
            downloadPath = "/api/local-tts/voices/bad-voice/model.gguf",
        )
        val badClient = FakeStreamClient(mapOf(badAsset.downloadPath to payload))
        var failed = false
        try {
            repo.installTrainedVoice(badClient, badAsset)
        } catch (_: IOException) {
            failed = true
        }
        assertTrue(failed)
        assertNull(repo.openModelStream("chibi-tts-bad-int4.gguf"))

        // Uninstall trained voice reverts activeTtsFilename to default
        val afterRemove = repo.uninstallTrainedVoice("meika-hime")
        assertTrue(afterRemove.installedTrainedVoices.isEmpty())
        assertEquals("chibi-tts-int4.gguf", repo.activeTtsFilename())
        assertNull(repo.openModelStream("chibi-tts-meika-hime-int4.gguf"))
    }

    private class FakeStreamClient(
        private val files: Map<String, ByteArray>,
    ) : MobileClient {
        override val scope: String = "test"
        override val userId: String = "u1"
        override val username: String = "tester"
        override val role: String = "user"
        override val server: String = "https://example.invalid"
        override val online: StateFlow<Boolean> = MutableStateFlow(true)
        override val permissionRevision: StateFlow<Long> = MutableStateFlow(0L)
        override val events: Flow<JSONObject> = emptyFlow()
        override val projectId: StateFlow<String?> = MutableStateFlow(null)
        override val spaceId: StateFlow<String?> = MutableStateFlow(null)
        override val dotsPending: StateFlow<Boolean> = MutableStateFlow(false)
        override fun setDotsPending(pending: Boolean) {}
        override fun sessionEvents(sessionId: String): Flow<JSONObject> = emptyFlow()
        override fun sendEvent(sessionId: String, payload: JSONObject): Boolean = false
        override suspend fun selectProject(id: String?, spaceId: String?) {}
        override suspend fun localTasks(): List<JSONObject> = emptyList()
        override suspend fun localRows(table: String, limit: Int): List<JSONObject> = emptyList()
        override suspend fun queueEdit(table: String, action: String, entityId: String, patch: JSONObject, baseUpdatedAt: String?): String = ""
        override suspend fun flushEdits() {}
        override suspend fun readSecret(name: String): String? = null
        override suspend fun writeSecret(name: String, value: String?) {}
        override suspend fun readLocal(key: String): JSONObject? = null
        override suspend fun writeLocal(key: String, value: JSONObject?) {}
        override suspend fun get(path: String, query: Map<String, String>, cache: Boolean): JsonReply =
            throw UnsupportedOperationException()
        override suspend fun send(method: String, path: String, body: JSONObject?, query: Map<String, String>, expectedUpdatedAt: String?, idempotencyKey: String?): JsonReply =
            throw UnsupportedOperationException()
        override suspend fun upload(path: String, uri: Uri, field: String, fields: Map<String, String>, query: Map<String, String>): JsonReply =
            throw UnsupportedOperationException()
        override fun mediaGeneration(): String = "0"
        override fun sealMedia(slot: String, bytes: ByteArray): ByteArray = bytes
        override fun openMedia(slot: String, bytes: ByteArray): ByteArray = bytes
        override suspend fun clearHttpCache() {}
        override suspend fun postMediaBytes(path: String, body: JSONObject, maxBytes: Int): ByteArray =
            throw UnsupportedOperationException()
        override suspend fun streamMedia(path: String, query: Map<String, String>, consume: (InputStream) -> Unit) {
            val bytes = files[path] ?: throw IOException("Not found: $path")
            ByteArrayInputStream(bytes).use(consume)
        }
        override suspend fun mediaBytes(path: String, maxBytes: Int, query: Map<String, String>): ByteArray =
            throw UnsupportedOperationException()
        override suspend fun download(path: String, uri: Uri, query: Map<String, String>) {}
    }
}
