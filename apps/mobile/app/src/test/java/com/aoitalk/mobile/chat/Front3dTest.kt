package com.aoitalk.mobile.chat

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.sha256
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException

class Front3dTest {
    @get:Rule val disk = TemporaryFolder()

    private class Server : MobileClient by SyntheticClient() {
        val records = mutableMapOf<String, String>()
        val asked = mutableListOf<String>()
        var failure: Exception? = null
        val files = mutableMapOf("engine.js" to "engine", "model.js" to "model", "home.js" to "home")
        fun version(name: String) = sha256(files.getValue(name).toByteArray()).take(12)
        var page = page()
        fun page() = "<script src=\"../front/reaction.js\"></script>" +
            files.keys.joinToString("") { "<script src=\"$it?v=${version(it)}\"></script>" }

        override fun mediaGeneration() = "g"
        val sealed = mutableListOf<Int>()
        override fun sealMedia(slot: String, bytes: ByteArray) = bytes.reversedArray().also { sealed += bytes.size }
        override fun openMedia(slot: String, bytes: ByteArray) = bytes.reversedArray()
        override suspend fun readLocal(key: String) = records[key]?.let { org.json.JSONObject(it) }
        override suspend fun writeLocal(key: String, value: org.json.JSONObject?) {
            if (value == null) records.remove(key) else records[key] = value.toString()
        }
        override suspend fun mediaBytes(path: String, maxBytes: Int, query: Map<String, String>): ByteArray {
            failure?.let { throw it }
            val name = path.removePrefix("/api/companion/front3d/").removePrefix("/api/companion/front3d112/")
            asked += name
            return (if (name == "index.html") page else files.getValue(name)).toByteArray()
        }
    }

    private fun stored() = File(disk.root, "front3d").list().orEmpty()

    @Test fun theModelIsReceivedOnceAndOpensOffline() = runBlocking {
        val server = Server()
        val first = loadFront3d(disk.root, server)
        assertEquals(setOf("front3d/index.html", "front3d/engine.js", "front3d/model.js", "front3d/home.js"), first.keys)
        assertEquals(4, server.asked.size)
        loadFront3d(disk.root, server)
        assertEquals(listOf("index.html"), server.asked.drop(4))
        server.failure = IOException()
        assertArrayEquals("model".toByteArray(), loadFront3d(disk.root, server)["front3d/model.js"])
    }

    @Test fun anotherVersionReplacesOnlyTheChangedFile() = runBlocking {
        val server = Server()
        loadFront3d(disk.root, server)
        server.asked.clear()
        server.files["model.js"] = "new model"
        server.page = server.page()
        assertArrayEquals("new model".toByteArray(), loadFront3d(disk.root, server)["front3d/model.js"])
        assertEquals(listOf("index.html", "model.js"), server.asked)
        assertEquals(3, stored().size)
    }

    @Test fun aFileOfAnotherVersionOrADamagedCopyIsNotUsed() {
        val server = Server()
        runBlocking { loadFront3d(disk.root, server) }
        File(disk.root, "front3d").listFiles()!!.forEach { it.writeText("damaged") }
        assertArrayEquals("model".toByteArray(), runBlocking { loadFront3d(disk.root, server) }["front3d/model.js"])
        server.files["model.js"] = "newer than its page"
        File(disk.root, "front3d").deleteRecursively()
        assertThrows(IOException::class.java) { runBlocking { loadFront3d(disk.root, server) } }
    }

    @Test fun aServerWithoutThePageOrARefusalLeavesNothingBehind() {
        val server = Server()
        for (status in listOf(404, 403)) {
            server.failure = null
            runBlocking { loadFront3d(disk.root, server) }
            server.failure = RequestError(status)
            if (status == 404) assertTrue(runBlocking { loadFront3d(disk.root, server) }.isEmpty())
            else assertThrows(RequestError::class.java) { runBlocking { loadFront3d(disk.root, server) } }
            assertEquals(0, stored().size)
            assertTrue(server.records.isEmpty())
        }
    }

    /** The Keystore takes seconds for the model, so only the key of each file may pass through it. */
    @Test fun theKeystoreSealsOnlyAKeyAndTheFilesStayUnreadable() = runBlocking {
        val server = Server()
        server.files["model.js"] = "a model that must not lie on the disk as it is".repeat(100)
        server.page = server.page()
        loadFront3d(disk.root, server)
        assertEquals(listOf(32, 32, 32), server.sealed)
        assertTrue(File(disk.root, "front3d").listFiles()!!.none { "a model" in it.readText(Charsets.ISO_8859_1) })
    }

    @Test fun aRunningPageStaysUntilTheServerChangesOrRefusesIt() = runBlocking {
        val server = Server()
        val page = server.page
        assertTrue(front3dCurrent(server, page))
        server.failure = IOException()
        assertTrue(front3dCurrent(server, page))
        server.failure = RequestError(500)
        assertTrue(front3dCurrent(server, page))
        for (status in listOf(403, 404)) {
            server.failure = RequestError(status)
            assertFalse(front3dCurrent(server, page))
        }
        server.failure = null
        server.files["home.js"] = "new home"
        server.page = server.page()
        assertFalse(front3dCurrent(server, page))
    }

    /** The APK is published, and the model may not be redistributed. */
    @Test fun thePublicPackageCarriesNoModel() {
        val assets = File("src/main/assets")
        assertTrue(File(assets, "front/voice.js").isFile)
        assertTrue(assets.walk().none { it.name == "front3d" || it.name == "model.js" })
    }

    @Test fun theServedPageNamesItsScripts() {
        for (dir in listOf("front3d", "front3d112", "front3d113", "front3db")) {
            val page = File("../../web/public/$dir/index.html")
            if (!page.isFile) continue
            front3dScripts(page.readText()).forEach { (name, version) ->
                assertTrue(name, sha256(File(page.parentFile, name).readBytes()).startsWith(version))
            }
        }
    }

    @Test fun the112ModelIsReceivedUnderItsOwnPage() = runBlocking {
        val server = Server()
        val files = loadFront3d(disk.root, server, "front3d112")
        assertEquals(
            setOf("front3d112/index.html", "front3d112/engine.js", "front3d112/model.js", "front3d112/home.js"),
            files.keys,
        )
        assertTrue(File(disk.root, "front3d112").list().orEmpty().isNotEmpty())
        // The two models keep separate copies: loading 108 does not disturb 112's.
        loadFront3d(disk.root, server)
        assertArrayEquals("model".toByteArray(), loadFront3d(disk.root, server, "front3d112")["front3d112/model.js"])
    }
}
