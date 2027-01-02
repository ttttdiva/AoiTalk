package com.aoitalk.mobile

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.Rule
import org.junit.rules.TemporaryFolder
import java.io.File

class UpdateTest {
    @get:Rule val folder = TemporaryFolder(File(requireNotNull(System.getProperty("java.io.tmpdir"))))

    @Test fun onlyTheApplicationDownloadDirectoryCanBeReopened() {
        val root = folder.newFolder("updates")
        val downloads = File(root, "Download")
        val path = updateTarget(root, downloads)
        assertEquals(File(downloads, "aoitalk-mobile-update.apk"), path.requested)
        assertEquals(File(root.canonicalFile, "Download/aoitalk-mobile-update.apk"), path.verified)
        for (wrong in listOf(File(root, "Download/../Download"), File(root, "downloads"),
            folder.newFolder("Download"))) {
            assertThrows(IllegalArgumentException::class.java) { updateTarget(root, wrong) }
        }
    }

    @Test fun updateCannotReplaceADirectoryWithAnApk() {
        val root = folder.newFolder("private")
        val downloads = File(root, "Download")
        val path = updateTarget(root, downloads)
        assertTrue(path.verified.mkdirs())
        assertThrows(IllegalArgumentException::class.java) { updateTarget(root, downloads) }
        assertTrue(path.verified.isDirectory)
    }

    private fun data(version: String) = JSONObject().put("mobile", JSONObject()
        .put("version", version).put("notes", "更新内容")
        .put("url", "https://github.com/ttttdiva/AoiTalk/releases/download/v$version/aoitalk-mobile.apk"))

    @Test fun compareVersionsNumericallyAndRequirePublicAsset() {
        assertEquals("0.11.0", parseUpdate("0.9.200", data("0.11.0"))?.version)
        assertNull(parseUpdate("0.1.404", data("0.1.404")))
        assertNull(parseUpdate("1.0.0", data("0.9.999")))
        val redirect = data("1.0.1")
        redirect.getJSONObject("mobile").put("url", "https://example.org/aoitalk-mobile.apk")
        assertThrows(IllegalArgumentException::class.java) { parseUpdate("1.0.0", redirect) }
        assertThrows(IllegalArgumentException::class.java) { parseUpdate("1.0.0", data("1.0.1-beta")) }
    }

    @Test fun installerChecksRecordedVersionAndActualLength() {
        val update = requireNotNull(parseUpdate("1.0.0", data("1.0.1"))).copy(bytes = 123L)
        assertTrue(matchesDownload(update, update.url, "1.0.1", 123L, 123L))
        assertFalse(matchesDownload(update, update.url, "1.0.2", 123L, 123L))
        assertFalse(matchesDownload(update, update.url, "1.0.1", 122L, 123L))
        assertFalse(matchesDownload(update, update.url, "1.0.1", 124L, 124L))
        assertFalse(matchesDownload(update, "https://example.org", "1.0.1", 123L, 123L))
    }

    @Test fun downloadStateRequiresVerifiedInstaller() {
        assertEquals(UpdateDownloadState.None, updateDownloadState(null, false))
        assertEquals(UpdateDownloadState.Running, updateDownloadState(2, false))
        assertEquals(UpdateDownloadState.Ready, updateDownloadState(8, true))
        assertEquals(UpdateDownloadState.Failed, updateDownloadState(8, false))
        assertEquals(UpdateDownloadState.Failed, updateDownloadState(16, true))
    }

    @Test fun progressReportsBytesAndPercentageOnlyWhenTheTotalIsKnown() {
        val known = UpdateProgress(2_500_000L, 5_000_000L)
        assertEquals(0.5f, requireNotNull(known.fraction), 0.001f)
        assertEquals("2.5 MB", formatBytes(known.downloaded))
        assertEquals("5.0 MB", formatBytes(known.total))
        assertEquals("512 B", formatBytes(512L))
        assertEquals("1.5 KB", formatBytes(1_536L))
        assertEquals("1.00 GB", formatBytes(1_000_000_000L))
        assertEquals("不明", formatBytes(-1L))
        assertEquals(1f, requireNotNull(UpdateProgress(9L, 4L).fraction), 0f)
        assertNull(UpdateProgress(9L, 0L).fraction)
        assertNull(UpdateProgress(9L, -1L).fraction)
    }

    @Test fun optionalByteCountNeverHidesValidVersion() {
        val page = data("1.0.1")
        for (value in listOf<Any?>(null, 0, -2, 0.5, "1000", 9007199254740992L)) {
            page.getJSONObject("mobile").put("bytes", value)
            val update = requireNotNull(parseUpdate("1.0.0", page))
            assertNull(update.bytes)
            assertFalse(update.description.contains("MB"))
        }
        page.getJSONObject("mobile").put("bytes", 1000001)
        assertTrue(requireNotNull(parseUpdate("1.0.0", page)).description.contains("約 2 MB"))
    }
}
