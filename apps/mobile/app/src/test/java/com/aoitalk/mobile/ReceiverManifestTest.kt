package com.aoitalk.mobile

import java.io.File
import javax.xml.parsers.DocumentBuilderFactory
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element

class ReceiverManifestTest {
    private val android = "http://schemas.android.com/apk/res/android"

    private fun manifest(variant: String): List<Element> {
        val input = File("src/$variant/AndroidManifest.xml")
        assertTrue(input.isFile)
        val factory = DocumentBuilderFactory.newInstance().apply {
            isNamespaceAware = true
            setFeature("http://apache.org/xml/features/disallow-doctype-decl", true)
        }
        val elements = factory.newDocumentBuilder().parse(input).getElementsByTagName("*")
        return List(elements.length) { elements.item(it) as Element }
    }

    @Test fun updateDownloadsNeverRelyOnASystemNotification() {
        val all = manifest("main")
        val receivers = all.filter { it.tagName == "receiver" }.map { it.getAttributeNS(android, "name") }
        assertFalse(receivers.any { it.endsWith("UpdateDownloadReceiver") })
        val actions = all.filter { it.tagName == "action" }.map { it.getAttributeNS(android, "name") }
        assertFalse("android.intent.action.DOWNLOAD_COMPLETE" in actions)
    }

    @Test fun syncKeepsItsConnectionThroughAPrivateDataSyncService() {
        val all = manifest("main")
        val services = all.filter { it.tagName == "service" }
        val service = services.single { it.getAttributeNS(android, "name") == ".SyncService" }
        val receive = services.single { it.getAttributeNS(android, "name") == ".notifications.ChatReceiveService" }
        val check = services.single { it.getAttributeNS(android, "name") == ".notifications.ChatCheckService" }
        assertEquals(3, services.size)
        assertEquals("false", receive.getAttributeNS(android, "exported"))
        assertEquals("remoteMessaging", receive.getAttributeNS(android, "foregroundServiceType"))
        assertEquals("true", check.getAttributeNS(android, "exported"))
        assertEquals("android.permission.BIND_JOB_SERVICE", check.getAttributeNS(android, "permission"))
        val reply = all.single { it.tagName == "receiver" && it.getAttributeNS(android, "name") == ".notifications.ChatActionReceiver" }
        assertEquals("false", reply.getAttributeNS(android, "exported"))
        assertEquals("false", service.getAttributeNS(android, "exported"))
        assertEquals("dataSync", service.getAttributeNS(android, "foregroundServiceType"))
        val permissions = all.filter { it.tagName == "uses-permission" }.map { it.getAttributeNS(android, "name") }
        assertTrue("android.permission.FOREGROUND_SERVICE_REMOTE_MESSAGING" in permissions)
        assertTrue("android.permission.FOREGROUND_SERVICE" in permissions)
        assertTrue("android.permission.FOREGROUND_SERVICE_DATA_SYNC" in permissions)
    }

    @Test fun taskRemindersStayOnThePrivateStaticReceiver() {
        val reminder = manifest("main").single {
            it.tagName == "receiver" && it.getAttributeNS(android, "name") == ".notifications.TaskReminderReceiver"
        }
        assertEquals("false", reminder.getAttributeNS(android, "exported"))
        val actions = reminder.getElementsByTagName("action")
        val names = List(actions.length) { (actions.item(it) as Element).getAttributeNS(android, "name") }
        assertTrue("android.intent.action.MY_PACKAGE_REPLACED" in names)
        assertTrue("android.intent.action.BOOT_COMPLETED" in names)
    }
}
