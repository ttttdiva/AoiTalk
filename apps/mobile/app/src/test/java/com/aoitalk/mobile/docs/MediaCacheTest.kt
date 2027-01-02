package com.aoitalk.mobile.docs

import com.aoitalk.mobile.JsonReply
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.ByteArrayInputStream
import java.io.EOFException
import java.io.File
import java.io.InputStream
import java.lang.reflect.Proxy
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.spec.GCMParameterSpec

class MediaCacheTest {
    @get:Rule
    val temporary = TemporaryFolder(File(requireNotNull(System.getProperty("java.io.tmpdir"))))

    private fun image(id: String, size: Int, video: Boolean = false) = JSONObject()
        .put("id", id).put("node_id", "album").put("asset_id", "asset-$id")
        .put("mime_type", if (video) "video/mp4" else "image/png").put("size_bytes", size)

    private val key = KeyGenerator.getInstance("AES").apply { init(128) }.generateKey()
    private var generation = "original"
    private var streams = 0
    private var bytes = ByteArray(PART_SIZE * 2 + 17) { (it % 239).toByte() }
    private var afterWrite: () -> Unit = {}
    private val local = mutableMapOf<String, JSONObject>()
    private var pages = 0
    private var page: (Map<*, *>) -> JsonReply = { error("unexpected listing") }

    private fun client(scope: String = "user"): MobileClient =
        Proxy.newProxyInstance(javaClass.classLoader, arrayOf(MobileClient::class.java)) { _, method, arguments ->
            val args = arguments ?: emptyArray()
            when (method.name) {
                "getScope" -> scope
                "mediaGeneration" -> generation
                "streamMedia" -> {
                    streams++
                    @Suppress("UNCHECKED_CAST")
                    val consume = args[2] as (InputStream) -> Unit
                    consume(ByteArrayInputStream(bytes))
                    afterWrite()
                }
                "get" -> {
                    pages++
                    page(args[1] as Map<*, *>)
                }
                "readLocal" -> local[args[0]]
                "writeLocal" -> {
                    val value = args[1] as? JSONObject
                    if (value == null) local.remove(args[0]) else local[args[0] as String] = value
                    Unit
                }
                "sealMedia", "openMedia" -> {
                    val cipher = Cipher.getInstance("AES/GCM/NoPadding")
                    val data = args[1] as ByteArray
                    val slot = "$scope:" + args[0]
                    if (method.name == "sealMedia") {
                        cipher.init(Cipher.ENCRYPT_MODE, key)
                        cipher.updateAAD(slot.toByteArray())
                        cipher.iv + cipher.doFinal(data)
                    } else {
                        cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, data, 0, 12))
                        cipher.updateAAD(slot.toByteArray())
                        cipher.doFinal(data, 12, data.size - 12)
                    }
                }
                else -> error(method.name)
            }
        } as MobileClient

    @Test fun settingsAreOptInBoundedAndTypeChecked() {
        assertEquals(5 * GIB, CachePolicy.decode(null).maximum)
        assertFalse(CachePolicy.decode(null).enabled)
        val malformed = JSONObject().put("limitGb", -1).put("autoPhotos", "true").put("autoVideos", 1)
        assertEquals(CachePolicy(), CachePolicy.decode(malformed))
        val selected = CachePolicy(2, photos = true)
        assertEquals(selected, CachePolicy.decode(selected.encode()))
        assertTrue(selected.accepts("image/png"))
        assertFalse(selected.accepts("video/mp4"))
        assertFalse(selected.accepts("application/octet-stream"))
        assertFalse(selected.metered)
        assertEquals(Long.MAX_VALUE, CachePolicy(0).maximum)
        assertFalse(scanDue(100, 100 + INTERVAL - 1))
        assertTrue(scanDue(100, 100 + INTERVAL))
    }

    @Test fun evictionRespectsRecentReadsPinnedFilesAndDiskReserve() {
        val inventory = listOf(EntrySize("playing", 300L, 10L, true),
            EntrySize("recent", 100L, 23L, false), EntrySize("old", 100L, 15L, false))
        assertEquals(listOf("old"), evictions(inventory, 80L, 500L, GIB))
        assertEquals(listOf("old", "recent"), evictions(inventory, 101, GIB, RESERVE))
        assertThrows(CapacityError::class.java) { evictions(inventory, 201, 500, GIB) }
        assertThrows(CapacityError::class.java) { evictions(inventory, 101, 100, GIB) }
        assertThrows(CapacityError::class.java) { evictions(emptyList(), 10, GIB, RESERVE + 9) }
        assertEquals(2L * PART_SIZE + 56, storedLength(2L * PART_SIZE))
        assertEquals(2L * PART_SIZE + 85, storedLength(2L * PART_SIZE + 1))
        assertThrows(ArithmeticException::class.java) { storedLength(Long.MAX_VALUE) }
    }

    @Test fun encryptedSeekChecksLastChunkAndReusesCompletedMediaWithoutAnotherTransfer() = runBlocking {
        val file = albumOriginal(image("a", bytes.size))
        val vault = MediaVault(client(), temporary.root)
        assertEquals(bytes.size.toLong(), vault.fetch(file, generation, GIB))
        assertEquals(0, vault.fetch(file, generation, GIB))
        assertEquals(1, streams)
        val disk = temporary.root.walk().filter { it.isFile }.single()
        assertEquals(storedLength(bytes.size.toLong()), disk.length())
        assertFalse(disk.readBytes().copyOfRange(12, 12 + PART_SIZE).contentEquals(bytes.copyOf(PART_SIZE)))
        requireNotNull(vault.open(file)).use { reader ->
            val result = ByteArray(32)
            assertEquals(17, reader.readAt((2L * PART_SIZE), result, 0, 32))
            assertArrayEquals(bytes.takeLast(17).toByteArray(), result.copyOf(17))
            assertEquals(-1, reader.readAt(file.size, result, 0, 1))
            assertEquals(1, reader.readAt(PART_SIZE - 1L, result, 0, 32))
            reader.rewind()
            assertArrayEquals(bytes, reader.readBytes())
            assertThrows(CapacityError::class.java) { runBlocking { vault.usage(clear = true) } }
        }
        assertEquals(1, vault.usage().count)
        assertEquals(0, vault.usage(clear = true).count)
        assertNull(vault.open(file))
    }

    @Test fun truncatedOrReauthorizedTransferIsNeverPublished() {
        val vault = MediaVault(client(), temporary.root)
        val longer = albumOriginal(image("a", bytes.size + 1))
        // A checked exception from the fake stream consumer is wrapped by java.lang.reflect.Proxy.
        val incomplete = runCatching { runBlocking { vault.fetch(longer, generation, GIB) } }.exceptionOrNull()
        val causes = generateSequence(incomplete) { it.cause }.take(10).toList()
        assertTrue("stream should end early: " + causes.map { it.javaClass.simpleName }, causes.any { it is EOFException })
        val correct = albumOriginal(image("a", bytes.size))
        afterWrite = { generation = "revoked" }
        assertThrows(GrantChanged::class.java) { runBlocking { vault.fetch(correct, generation, GIB) } }
        assertTrue(temporary.root.walk().none { it.isFile })
    }

    @Test fun aNewGrantOrDifferentUserCannotOpenPreviouslySealedBytes() = runBlocking {
        val file = albumOriginal(image("a", bytes.size))
        val first = MediaVault(client(), temporary.root)
        first.fetch(file, generation, GIB)
        val second = MediaVault(client("other"), temporary.root)
        assertNull(second.open(file))
        second.fetch(file, generation, GIB)
        second.usage(clear = true)
        assertEquals(1, first.usage().count)
        val reader = requireNotNull(first.open(file))
        generation = "rotated"
        assertThrows(GrantChanged::class.java) { reader.read() }
        reader.close()
        assertNull(first.open(file))
        assertEquals(0, first.usage().count)
        assertTrue(temporary.root.walk().none { it.isFile })
    }

    @Test fun automaticAcquisitionIsOnePagePerHourAndManualDownloadSkipsExistingFiles() = runBlocking {
        bytes = ByteArray(42) { it.toByte() }
        val client = client()
        val vault = MediaVault(client, temporary.root)
        val policy = CachePolicy(photos = true)
        client.setPolicy(policy, resetScan = true)
        page = { query ->
            assertEquals(PAGE_SIZE, query["limit"])
            val next = if (query["cursor"] == null) "next" else null
            val items = JSONArray().put(image(if (next != null) "one" else "two", bytes.size)).put(image("movie", bytes.size, true))
            JsonReply(JSONObject().put("items", items).put("next_cursor", next ?: JSONObject.NULL))
        }
        val first = client.downloadLibrary(vault, policy, true) {}
        assertEquals(1, first?.completed)
        assertEquals(1, pages)
        assertNull(client.downloadLibrary(vault, policy, true) {})
        assertEquals(1, streams)
        val all = client.downloadLibrary(vault, policy, false) {}
        assertEquals(2, all?.completed)
        assertEquals(1, all?.hits)
        assertEquals(2, streams)
        assertEquals(3, pages)
        assertNull(scanStatus.value)
    }

    @Test fun stalePageCannotResurfaceWhenAConnectionReturns() {
        val client = client()
        val data = JSONObject().put("items", JSONArray().put(image("stale", 1)))
        page = { JsonReply(data) }
        runBlocking { client.mediaPage(MEDIA, emptyMap()) }
        page = { JsonReply(data, offline = true) }
        assertTrue(runBlocking { client.mediaPage(MEDIA, emptyMap()).offline })
        runBlocking { client.newConnection() }
        assertThrows(GrantChanged::class.java) { runBlocking { client.mediaPage(MEDIA, emptyMap()) } }
    }

    @Test fun revocationBlocksEvenAnAlreadyDecryptedChunk() = runBlocking<Unit> {
        val scope = "revoked-actor"
        val vault = MediaVault(client(scope), temporary.root)
        val file = albumOriginal(image("photo", bytes.size))
        vault.fetch(file, generation, GIB)
        requireNotNull(vault.open(file)).use { input ->
            assertEquals(0, input.read())
            invalidateMediaUi(scope)
            assertThrows(GrantChanged::class.java) { input.read() }
        }
    }

    @Test fun cancellationNeverPublishesAPartialFile() {
        val vault = MediaVault(client(), temporary.root)
        val file = albumOriginal(image("photo", bytes.size))
        var checks = 0
        assertThrows(kotlinx.coroutines.CancellationException::class.java) {
            runBlocking {
                vault.fetch(file, generation, GIB) {
                    checks++
                    if (checks >= 2) throw kotlinx.coroutines.CancellationException("cancelled")
                }
            }
        }
        assertTrue(temporary.root.walk().none { it.isFile })
    }

    @Test fun cyclicPaginationAndMeteredChecksStopBeforeUnboundedConsumption() {
        val client = client()
        val vault = MediaVault(client, temporary.root)
        val policy = CachePolicy(videos = true)
        page = { JsonReply(JSONObject().put("items", JSONArray()).put("next_cursor", "same")) }
        assertThrows(MeteredNetwork::class.java) {
            runBlocking { client.downloadLibrary(vault, policy, false) { throw MeteredNetwork() } }
        }
        assertEquals(0, pages)
        assertThrows(ProtocolError::class.java) { runBlocking { client.downloadLibrary(vault, policy, false) {} } }
        assertEquals(2, pages)
        assertNull(scanStatus.value)
    }

    @Test fun previousSettingsRequireExactServerAndActorAndKeepMeteredOptInOff() {
        val key = previousPolicyKey("https://qa.invalid/at", "user-a")
        assertEquals("media-cache-settings-v1-scope-83896e48f249981da12e9dc05588dbed2f367afec28551faed2b75406f4ea51f", key)
        assertNotEquals(key, previousPolicyKey("https://qa.invalid/at", "user-b"))
        val limit = JSONObject().put("limitGb", 10).put("autoVideos", true)
        assertEquals(CachePolicy(10), previousPolicy(limit, null))
        val actor = JSONObject().put("autoPhotos", true).put("metered", true).put("limitGb", 0)
        val imported = previousPolicy(limit, actor)
        assertEquals(CachePolicy(10, photos = true, awaitingConsent = true), imported)
        assertFalse(CachePolicy.decode(imported.encode()).enabled)
        assertTrue(imported.copy(awaitingConsent = false).enabled)
    }
}
