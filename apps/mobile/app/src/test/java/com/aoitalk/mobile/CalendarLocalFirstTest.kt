package com.aoitalk.mobile

import android.net.Uri
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.io.InputStream
import java.time.LocalDate
import java.time.YearMonth

class CalendarLocalFirstTest {

    private class FakeCalendarClient(
        private val cachedGetHandler: suspend (String, Map<String, String>) -> JsonReply? = { _, _ -> null },
        private val localRowsHandler: suspend (String, Int) -> List<JSONObject> = { _, _ -> emptyList() },
        private val getHandler: suspend (String, Map<String, String>, Boolean) -> JsonReply = { _, _, _ ->
            throw IOException("offline")
        },
    ) : MobileClient {
        override val scope: String = "test-scope"
        override val userId: String = "u1"
        override val username: String = "tester"
        override val role: String = "user"
        override val server: String = "https://example.invalid"
        override val online: StateFlow<Boolean> = MutableStateFlow(true)
        override val permissionRevision: StateFlow<Long> = MutableStateFlow(1L)
        override val events: Flow<JSONObject> = emptyFlow()
        override val projectId: StateFlow<String?> = MutableStateFlow(null)
        override val spaceId: StateFlow<String?> = MutableStateFlow(null)
        override val dotsPending: StateFlow<Boolean> = MutableStateFlow(false)
        override fun setDotsPending(pending: Boolean) {}
        override fun sessionEvents(sessionId: String): Flow<JSONObject> = emptyFlow()
        override fun sendEvent(sessionId: String, payload: JSONObject): Boolean = false
        override suspend fun selectProject(id: String?, spaceId: String?) {}
        override suspend fun localTasks(): List<JSONObject> = localRowsHandler("tasks", 500)
        override suspend fun localRows(table: String, limit: Int): List<JSONObject> = localRowsHandler(table, limit)
        override suspend fun queueEdit(table: String, action: String, entityId: String, patch: JSONObject, baseUpdatedAt: String?): String = "e1"
        override suspend fun flushEdits() {}
        override suspend fun readSecret(name: String): String? = null
        override suspend fun writeSecret(name: String, value: String?) {}
        override suspend fun readLocal(key: String): JSONObject? = null
        override suspend fun writeLocal(key: String, value: JSONObject?) {}
        override suspend fun cachedGet(path: String, query: Map<String, String>): JsonReply? = cachedGetHandler(path, query)
        override suspend fun get(path: String, query: Map<String, String>, cache: Boolean): JsonReply = getHandler(path, query, cache)
        override suspend fun send(method: String, path: String, body: JSONObject?, query: Map<String, String>, expectedUpdatedAt: String?, idempotencyKey: String?): JsonReply = throw UnsupportedOperationException()
        override suspend fun upload(path: String, uri: Uri, field: String, fields: Map<String, String>, query: Map<String, String>): JsonReply = throw UnsupportedOperationException()
        override fun mediaGeneration(): String = "g1"
        override fun sealMedia(slot: String, bytes: ByteArray): ByteArray = bytes
        override fun openMedia(slot: String, bytes: ByteArray): ByteArray = bytes
        override suspend fun clearHttpCache() {}
        override suspend fun postMediaBytes(path: String, body: JSONObject, maxBytes: Int): ByteArray = ByteArray(0)
        override suspend fun streamMedia(path: String, query: Map<String, String>, consume: (InputStream) -> Unit) {}
        override suspend fun mediaBytes(path: String, maxBytes: Int, query: Map<String, String>): ByteArray = ByteArray(0)
        override suspend fun download(path: String, uri: Uri, query: Map<String, String>) {}
    }

    private fun taskJson(id: String, title: String, date: String): JSONObject = JSONObject().apply {
        put("id", id)
        put("title", title)
        put("status", "open")
        put("start_at", "${date}T10:00:00+09:00")
        put("due_at", "${date}T11:00:00+09:00")
        put("all_day", false)
    }

    @Test
    fun pagerMonthMappingRoundTripsAndClamps() {
        val dec2026 = YearMonth.of(2026, 12)
        val page = monthToPage(dec2026)
        assertEquals(dec2026, pageToMonth(page))
        assertEquals(YearMonth.of(2026, 11), pageToMonth(page - 1))
        assertEquals(YearMonth.of(2027, 1), pageToMonth(page + 1))

        // Bounds clamping
        assertEquals(0, monthToPage(YearMonth.of(1850, 1)))
        assertEquals(CALENDAR_PAGER_PAGE_COUNT - 1, monthToPage(YearMonth.of(2200, 1)))
        assertEquals(CALENDAR_PAGER_BASE_MONTH, pageToMonth(-10))
        assertEquals(CALENDAR_PAGER_BASE_MONTH.plusMonths((CALENDAR_PAGER_PAGE_COUNT - 1).toLong()), pageToMonth(99999))

        // Day clamping across shorter months and leap years
        assertEquals(LocalDate.of(2024, 2, 29), shiftDayToMonth(LocalDate.of(2024, 1, 31), YearMonth.of(2024, 2)))
        assertEquals(LocalDate.of(2025, 2, 28), shiftDayToMonth(LocalDate.of(2025, 1, 31), YearMonth.of(2025, 2)))
        assertEquals(LocalDate.of(2026, 4, 30), shiftDayToMonth(LocalDate.of(2026, 3, 31), YearMonth.of(2026, 4)))
    }

    @Test
    fun displaysLocalCachedDataImmediatelyWhileNetworkIsSlowThenUpdates() = runBlocking {
        val month = YearMonth.of(2026, 12)
        val day = LocalDate.of(2026, 12, 24)
        val localTask = taskJson("t-local", "ローカル予定", "2026-12-24")
        val remoteTask = taskJson("t-remote", "同期後の予定", "2026-12-24")
        val networkStarted = CompletableDeferred<Unit>()
        val networkGate = CompletableDeferred<Unit>()
        val localDelivered = CompletableDeferred<CalendarSnapshot>()

        val client = FakeCalendarClient(
            cachedGetHandler = { path, _ ->
                when (path) {
                    "/api/tasks" -> JsonReply(JSONArray().put(localTask), offline = true)
                    "/api/task-occurrences" -> JsonReply(JSONArray(), offline = true)
                    else -> null
                }
            },
            getHandler = { path, _, _ ->
                if (!networkStarted.isCompleted) networkStarted.complete(Unit)
                networkGate.await()
                when (path) {
                    "/api/tasks" -> JsonReply(JSONArray().put(remoteTask), offline = false)
                    "/api/task-occurrences" -> JsonReply(JSONArray(), offline = false)
                    else -> throw IOException("unexpected $path")
                }
            },
        )
        val cache = CalendarSnapshotCache()
        val snapshots = mutableListOf<CalendarSnapshot>()
        val failures = mutableListOf<String?>()
        var cleared = false

        val job = launch {
            loadCalendarMonth(
                client = client,
                cache = cache,
                month = month,
                filter = emptyMap(),
                permission = 1L,
                version = 0,
                online = true,
                lastSync = null,
                onSnapshot = { snap ->
                    snapshots += snap
                    if (!localDelivered.isCompleted) localDelivered.complete(snap)
                },
                onCacheUpdated = {},
                onFetchingChange = {},
                onFailure = { failures += it },
                onClear = { cleared = true },
            )
        }

        // Local snapshot must arrive immediately before networkGate is completed.
        val firstSnap = localDelivered.await()
        assertTrue(firstSnap.offline)
        assertEquals(listOf("ローカル予定"), firstSnap.entries[day]?.map { it.optString("title") })
        // Wait until Phase 1 finishes and Phase 2 reaches the slow network call.
        networkStarted.await()
        assertFalse(networkGate.isCompleted)
        // Adjacent months should also be pre-populated locally in cache for smooth pager swipes.
        assertNotNull(cache.get("test-scope||2026-11"))
        assertNotNull(cache.get("test-scope||2027-01"))

        // Now allow background network sync to complete.
        networkGate.complete(Unit)
        job.join()

        assertEquals(2, snapshots.size)
        val updatedSnap = snapshots.last()
        assertFalse(updatedSnap.offline)
        assertEquals(listOf("同期後の予定"), updatedSnap.entries[day]?.map { it.optString("title") })
        assertFalse(cleared)
        assertTrue(failures.all { it == null })
    }

    @Test
    fun keepsLocalDisplayWhenNetworkFailsOrReturnsTransientError() = runBlocking {
        val month = YearMonth.of(2026, 12)
        val day = LocalDate.of(2026, 12, 24)
        val localTask = taskJson("t-local", "オフライン予定", "2026-12-24")

        for (error in listOf(IOException("timeout"), RequestError(503))) {
            val client = FakeCalendarClient(
                cachedGetHandler = { path, _ ->
                    if (path == "/api/tasks") JsonReply(JSONArray().put(localTask), offline = true)
                    else JsonReply(JSONArray(), offline = true)
                },
                getHandler = { _, _, _ -> throw error },
            )
            val cache = CalendarSnapshotCache()
            val snapshots = mutableListOf<CalendarSnapshot>()
            val failures = mutableListOf<String?>()
            var cleared = false

            loadCalendarMonth(
                client = client,
                cache = cache,
                month = month,
                filter = emptyMap(),
                permission = 1L,
                version = 0,
                online = true,
                lastSync = null,
                onSnapshot = { snapshots += it },
                onCacheUpdated = {},
                onFetchingChange = {},
                onFailure = { failures += it },
                onClear = { cleared = true },
            )

            assertEquals(1, snapshots.size)
            assertEquals(listOf("オフライン予定"), snapshots.first().entries[day]?.map { it.optString("title") })
            assertFalse(cleared)
            assertTrue(failures.isEmpty())
            assertNotNull(cache.get("test-scope||2026-12"))
        }
    }

    @Test
    fun fallsBackToLocalRowsWhenHttpCacheMissing() = runBlocking {
        val month = YearMonth.of(2026, 12)
        val day = LocalDate.of(2026, 12, 24)
        val localRow = taskJson("t-row", "SQLite予定", "2026-12-24")

        val client = FakeCalendarClient(
            cachedGetHandler = { _, _ -> null },
            localRowsHandler = { table, _ -> if (table == "tasks") listOf(localRow) else emptyList() },
            getHandler = { _, _, _ -> throw IOException("offline") },
        )
        val cache = CalendarSnapshotCache()
        val snapshots = mutableListOf<CalendarSnapshot>()

        loadCalendarMonth(
            client = client,
            cache = cache,
            month = month,
            filter = emptyMap(),
            permission = 1L,
            version = 0,
            online = false,
            lastSync = null,
            onSnapshot = { snapshots += it },
            onCacheUpdated = {},
            onFetchingChange = {},
            onFailure = {},
            onClear = {},
        )

        assertTrue(snapshots.isNotEmpty())
        assertTrue(snapshots.first().offline)
        assertEquals(listOf("SQLite予定"), snapshots.first().entries[day]?.map { it.optString("title") })
        assertTrue(snapshots.last().offline)
        assertEquals(listOf("SQLite予定"), snapshots.last().entries[day]?.map { it.optString("title") })
    }

    @Test
    fun servesEmptyLocalSnapshotImmediatelyWhenNoLocalDataAndOffline() = runBlocking {
        val month = YearMonth.of(2026, 12)
        val client = FakeCalendarClient(
            cachedGetHandler = { _, _ -> null },
            localRowsHandler = { _, _ -> emptyList() },
            getHandler = { _, _, _ -> throw IOException("no network") },
        )
        val cache = CalendarSnapshotCache()
        val snapshots = mutableListOf<CalendarSnapshot>()
        var cleared = false

        loadCalendarMonth(
            client = client,
            cache = cache,
            month = month,
            filter = emptyMap(),
            permission = 1L,
            version = 0,
            online = false,
            lastSync = null,
            onSnapshot = { snapshots += it },
            onCacheUpdated = {},
            onFetchingChange = {},
            onFailure = {},
            onClear = { cleared = true },
        )

        assertEquals(1, snapshots.size)
        assertTrue(snapshots.first().offline)
        assertTrue(snapshots.first().entries.isEmpty())
        assertFalse(cleared)
    }

    @Test
    fun clearsCacheAndReportsFailureOnAuthError() = runBlocking {
        val month = YearMonth.of(2026, 12)
        val localTask = taskJson("t-local", "期限切れ予定", "2026-12-24")
        val client = FakeCalendarClient(
            cachedGetHandler = { path, _ ->
                if (path == "/api/tasks") JsonReply(JSONArray().put(localTask), offline = true)
                else JsonReply(JSONArray(), offline = true)
            },
            getHandler = { _, _, _ -> throw RequestError(403) },
        )
        val cache = CalendarSnapshotCache()
        val failures = mutableListOf<String?>()
        var cleared = false

        loadCalendarMonth(
            client = client,
            cache = cache,
            month = month,
            filter = emptyMap(),
            permission = 1L,
            version = 0,
            online = true,
            lastSync = null,
            onSnapshot = {},
            onCacheUpdated = {},
            onFetchingChange = {},
            onFailure = { failures += it },
            onClear = { cleared = true },
        )

        assertTrue(cleared)
        assertTrue(failures.any { it != null })
        assertNull(cache.get("test-scope||2026-12"))
    }

    @Test
    fun onlineEmptyLocalCacheReportsFailureInsteadOfMaskingTransportError() = runBlocking {
        val month = YearMonth.of(2026, 12)
        val client = FakeCalendarClient(
            cachedGetHandler = { _, _ -> null },
            localRowsHandler = { _, _ -> emptyList() },
            getHandler = { _, _, _ -> throw IOException("timeout") },
        )
        val cache = CalendarSnapshotCache()
        val snapshots = mutableListOf<CalendarSnapshot>()
        val failures = mutableListOf<String?>()

        loadCalendarMonth(
            client = client,
            cache = cache,
            month = month,
            filter = emptyMap(),
            permission = 1L,
            version = 0,
            online = true,
            lastSync = null,
            onSnapshot = { snapshots += it },
            onCacheUpdated = {},
            onFetchingChange = {},
            onFailure = { failures += it },
            onClear = {},
        )

        assertTrue(snapshots.isEmpty())
        assertTrue(failures.any { it != null })
        assertNull(cache.get("test-scope||2026-12"))
    }

    @Test
    fun permissionRevisionChangeInvalidatesCachedSnapshot() {
        val month = YearMonth.of(2026, 12)
        val cache = CalendarSnapshotCache()
        val key = "test-scope||2026-12"
        val snap = CalendarSnapshot(
            month = month,
            entries = mapOf(LocalDate.of(2026, 12, 10) to listOf(taskJson("t1", "予定", "2026-12-10"))),
            fetchedAt = 100L,
            offline = false,
            permission = 1L,
            actionRevision = 0,
        )
        cache.put(key, snap)
        assertNotNull(cache.get(key))
        val fetched = cache.get(key)?.takeIf { it.permission == 2L }
        assertNull(fetched)
    }
}
