package com.aoitalk.mobile

import android.app.DownloadManager
import android.app.NotificationManager
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Environment
import android.os.SystemClock
import android.system.Os
import androidx.core.content.FileProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.net.InetAddress
import java.net.ServerSocket
import java.nio.file.Files
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit

@RunWith(AndroidJUnit4::class)
class UpdaterDeviceTest {
    private val context get() = InstrumentationRegistry.getInstrumentation().targetContext

    @Test fun aliasMayPrecedeTheRootButNotReplaceADownloadOrFile() {
        val root = Files.createTempDirectory(context.cacheDir.toPath(), "updater").toFile()
        val actual = File(root, "real")
        val alias = File(root, "alias")
        val downloads = File(actual, "Download")
        val path = File(alias, "Download")
        val target = File(downloads, "aoitalk-mobile-update.apk")
        try {
            check(actual.mkdir())
            Os.symlink(actual.path, alias.path)
            val resolved = updateTarget(alias, path)
            assertEquals(target.canonicalFile, resolved.verified)
            assertTrue(resolved.matches(Uri.fromFile(resolved.verified).toString()))
            assertTrue(resolved.matches(Uri.fromFile(resolved.requested).toString()))
            assertFalse(resolved.matches(Uri.fromFile(File(root, target.name)).toString()))
            assertFalse(resolved.matches(Uri.fromFile(resolved.requested).toString() + "?file=1"))
            Os.symlink(root.path, downloads.path)
            assertThrows(IllegalArgumentException::class.java) { updateTarget(alias, path) }
            Files.delete(downloads.toPath())
            check(downloads.mkdir())
            Os.symlink(File(root, "missing").path, target.path)
            assertThrows(IllegalArgumentException::class.java) { updateTarget(alias, path) }
        } finally {
            if (Files.isSymbolicLink(downloads.toPath())) Files.delete(downloads.toPath())
            if (Files.isSymbolicLink(target.toPath())) Files.delete(target.toPath())
            if (Files.isSymbolicLink(alias.toPath())) Files.delete(alias.toPath())
            downloads.delete()
            actual.delete()
            root.delete()
        }
    }

    /** Exercise the real OS receipt, package parser and FileProvider on the disposable
     * debug installation. Nothing is fetched from a public endpoint or installed. */
    @Suppress("DEPRECATION")
    @Test fun downloadReceiptAndApkAreCheckedOnDeviceBeforeHandoff() {
        check(BuildConfig.DEBUG && context.packageName == "com.aoitalk.mobile.workspace")
        val updater = MobileUpdater(context)
        val downloads = context.getSystemService(DownloadManager::class.java)
        val target = updater.target()
        check(!target.verified.exists())
        val original = File(context.packageCodePath)
        val length = original.length()
        assertTrue(length > 0)
        ServerSocket(0, 1, InetAddress.getByName("127.0.0.1")).use { source ->
            source.soTimeout = 40_000
            val reply = FutureTask {
                source.accept().use { socket ->
                    socket.soTimeout = 10_000
                    val reader = socket.getInputStream().bufferedReader(Charsets.US_ASCII)
                    check(reader.readLine().startsWith("GET /update.apk "))
                    while (!reader.readLine().isNullOrBlank()) Unit
                    socket.getOutputStream().buffered().use { output ->
                        output.write(("HTTP/1.1 200 OK\r\nContent-Type: application/vnd.android.package-archive\r\n" +
                            "Content-Length: $length\r\nConnection: close\r\n\r\n").toByteArray(Charsets.US_ASCII))
                        original.inputStream().use { it.copyTo(output) }
                    }
                }
            }
            val url = "http://127.0.0.1:" + source.localPort + "/update.apk"
            val thread = Thread(reply, "Local-updater-test").apply { start() }
            var id = -1L
            try {
                val request = DownloadManager.Request(Uri.parse(url))
                    .setDestinationInExternalFilesDir(context, Environment.DIRECTORY_DOWNLOADS, target.requested.name)
                id = downloads.enqueue(request)
                check(id > 0)
                val deadline = SystemClock.elapsedRealtime() + 55_000
                var bytes: Long? = null
                while (bytes == null && SystemClock.elapsedRealtime() < deadline) {
                    bytes = updater.receivedBytes(id, url, target)
                    if (bytes == null) SystemClock.sleep(150)
                }
                reply.get(10, TimeUnit.SECONDS)
                assertEquals(length, bytes)
                assertNull(updater.receivedBytes(id, url + ".other", target))
                assertNull(updater.receivedBytes(-1L, url, target))
                assertEquals(length, target.verified.length())
                val provider = FileProvider.getUriForFile(context, context.packageName + ".updates", target.verified)
                assertEquals("content", provider.scheme)
                context.contentResolver.openFileDescriptor(provider, "r")!!.use { assertEquals(length, it.statSize) }
                val archive = context.packageManager.getPackageArchiveInfo(target.verified.path,
                    PackageManager.GET_SIGNING_CERTIFICATES)!!
                assertEquals(context.packageName, archive.packageName)
                val certificate = requireNotNull(archive.signingInfo?.apkContentsSigners?.singleOrNull())
                assertNotEquals(BuildConfig.SIGNER_SHA256, sha256(certificate.toByteArray()))
                assertNull(runBlocking { updater.installer() })
            } finally {
                source.close()
                if (id > 0) downloads.remove(id)
                thread.join(5000)
                if (target.verified.isFile && updater.target().verified == target.verified) target.verified.delete()
            }
        }
    }

    /** The whole download must be visible and controllable inside the app: progress
     * comes straight from the OS receipt, survives re-entering the screen, and no
     * notification is posted at any point. Nothing is installed. */
    @Suppress("DEPRECATION")
    @Test fun inAppProgressIsReadFromTheReceiptWithoutAnyNotification() {
        check(BuildConfig.DEBUG && context.packageName == "com.aoitalk.mobile.workspace")
        val downloads = context.getSystemService(DownloadManager::class.java)
        val manager = context.getSystemService(NotificationManager::class.java)
        val target = updaterTargetForTest()
        val original = File(context.packageCodePath)
        val length = original.length()
        ServerSocket(0, 1, InetAddress.getByName("127.0.0.1")).use { source ->
            source.soTimeout = 40_000
            val reply = FutureTask {
                source.accept().use { socket ->
                    socket.soTimeout = 10_000
                    val reader = socket.getInputStream().bufferedReader(Charsets.US_ASCII)
                    check(reader.readLine().startsWith("GET /update.apk "))
                    while (!reader.readLine().isNullOrBlank()) Unit
                    socket.getOutputStream().buffered().use { output ->
                        output.write(("HTTP/1.1 200 OK\r\nContent-Type: application/vnd.android.package-archive\r\n" +
                            "Content-Length: $length\r\nConnection: close\r\n\r\n").toByteArray(Charsets.US_ASCII))
                        original.inputStream().use { it.copyTo(output) }
                    }
                }
            }
            val url = "http://127.0.0.1:" + source.localPort + "/update.apk"
            val thread = Thread(reply, "Local-updater-progress-test").apply { start() }
            var id = -1L
            val record = context.getSharedPreferences("workspace.update", Context.MODE_PRIVATE)
            try {
                val request = DownloadManager.Request(Uri.parse(url))
                    .setDestinationInExternalFilesDir(context, Environment.DIRECTORY_DOWNLOADS, target.requested.name)
                id = downloads.enqueue(request)
                check(id > 0)
                check(record.edit().clear().putLong("id", id).putString("version", "0.1.999")
                    .putString("url", "https://github.com/ttttdiva/AoiTalk/releases/download/v0.1.999/aoitalk-mobile.apk")
                    .putLong("bytes", length).commit())
                val updater = MobileUpdater(context)
                val deadline = SystemClock.elapsedRealtime() + 55_000
                var progress: UpdateProgress? = null
                var state: UpdateDownloadState? = null
                while (SystemClock.elapsedRealtime() < deadline) {
                    progress = updater.progress(id)
                    state = runBlocking { updater.downloadState() }?.second
                    if (state != UpdateDownloadState.Running) break
                    SystemClock.sleep(150)
                }
                reply.get(10, TimeUnit.SECONDS)
                assertNotEquals(UpdateDownloadState.Running, state)
                assertEquals(length, requireNotNull(progress).downloaded)
                assertEquals(length, progress.total)
                assertEquals(1f, requireNotNull(progress.fraction), 0.001f)
                assertEquals(length, target.verified.length())
                assertTrue("no update notification", manager.activeNotifications.none { it.id == 1001 })
                // Leaving and re-entering the screen reads the same receipt back.
                assertEquals(length, requireNotNull(MobileUpdater(context).progress()).downloaded)
                runBlocking { updater.cancel() }
                assertNull(updater.progress())
                assertFalse(target.verified.exists())
            } finally {
                source.close()
                if (id > 0) downloads.remove(id)
                record.edit().clear().commit()
                thread.join(5000)
                if (target.verified.isFile) target.verified.delete()
            }
        }
    }

    private fun updaterTargetForTest() = MobileUpdater(context).target()
}
