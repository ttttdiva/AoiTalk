package com.aoitalk.mobile

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import org.json.JSONArray
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import org.json.JSONObject
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Per-account encrypted objects. Legacy Expo data is never opened for writing here. */
class MemoryStore(context: Context) : SQLiteOpenHelper(context, "workspace.db", null, 2) {
    internal val reminderContext: Context = context.applicationContext
    internal val permissionRevision = MutableStateFlow(0L)

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE personal (slot TEXT PRIMARY KEY, encrypted BLOB NOT NULL)")
        createObjects(db)
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        // Tolerate any older shape (including a downgrade-then-upgrade
        // round trip through an old QA build): ensure the tables exist
        // instead of failing startup.
        db.execSQL("CREATE TABLE IF NOT EXISTS personal (slot TEXT PRIMARY KEY, encrypted BLOB NOT NULL)")
        createObjects(db)
    }

    override fun onDowngrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        // An old build installed over a newer database must not crash-loop.
        // Keep every table and row; only ensure the expected schema exists.
        db.execSQL("CREATE TABLE IF NOT EXISTS personal (slot TEXT PRIMARY KEY, encrypted BLOB NOT NULL)")
        createObjects(db)
    }

    private val key: SecretKey by lazy {
        val alias = "aoitalk.workspace.memory.v1"
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        val existing = store.getKey(alias, null) as? SecretKey
        if (existing != null) return@lazy existing
        // An existing alias whose key cannot be loaded must never be
        // regenerated: a new key would orphan every encrypted slot,
        // including the saved login. Fail closed and keep the ciphertext
        // so a later launch (or fixed build) can still recover it.
        check(!store.containsAlias(alias)) { "workspace key unavailable" }
        KeyGenerator
            .getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
                init(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
            }.generateKey()
    }

    private fun createObjects(db: SQLiteDatabase) {
        db.execSQL("""CREATE TABLE IF NOT EXISTS objects(
            slot TEXT NOT NULL, part INTEGER NOT NULL, payload BLOB NOT NULL,
            PRIMARY KEY(slot,part)) WITHOUT ROWID""")
        db.execSQL("""CREATE TABLE IF NOT EXISTS snapshots(
            scope TEXT NOT NULL, kind TEXT NOT NULL, entity TEXT NOT NULL, membership TEXT NOT NULL,
            updated INTEGER NOT NULL, payload BLOB NOT NULL,
            PRIMARY KEY(scope,kind,entity,membership)) WITHOUT ROWID""")
        db.execSQL("CREATE INDEX IF NOT EXISTS snapshots_by_space ON snapshots(scope, membership)")
        db.execSQL("CREATE INDEX IF NOT EXISTS snapshots_by_age ON snapshots(scope,kind,updated)")
        db.execSQL("""CREATE TABLE IF NOT EXISTS pending(
            seq INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, id TEXT NOT NULL UNIQUE,
            state TEXT NOT NULL, payload BLOB NOT NULL)""")
        db.execSQL("CREATE INDEX IF NOT EXISTS pending_order ON pending(scope, seq)")
    }

    internal fun seal(slot: String, bytes: ByteArray): ByteArray {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key)
        cipher.updateAAD(slot.toByteArray())
        return cipher.iv + cipher.doFinal(bytes)
    }

    internal fun open(slot: String, encrypted: ByteArray): JSONObject =
        JSONObject(String(openBytes(slot, encrypted), Charsets.UTF_8))

    internal fun openBytes(slot: String, encrypted: ByteArray): ByteArray {
        require(encrypted.size >= 28)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, encrypted, 0, 12))
        cipher.updateAAD(slot.toByteArray())
        return cipher.doFinal(encrypted, 12, encrypted.size - 12)
    }

    internal fun <T> transaction(block: (SQLiteDatabase) -> T): T {
        val db = writableDatabase
        db.beginTransactionNonExclusive()
        try {
            val result = block(db)
            db.setTransactionSuccessful()
            return result
        } finally {
            db.endTransaction()
        }
    }

    // Split ciphertext, not plaintext. Reads verify the entire value under its original slot.
    internal fun store(slot: String, value: JSONObject?) {
        val data = value?.let { seal(slot, it.toString().toByteArray()) }
        transaction { db ->
            db.delete("objects", "slot=?", arrayOf(slot))
            if (data != null) {
                val width = 384 * 1024
                for (offset in data.indices step width) {
                    db.insertOrThrow("objects", null, ContentValues().apply {
                        put("slot", slot)
                        put("part", offset / width)
                        put("payload", data.copyOfRange(offset, minOf(data.size, offset + width)))
                    })
                }
            }
        }
    }

    internal fun load(slot: String): JSONObject? {
        val bytes = java.io.ByteArrayOutputStream()
        readableDatabase.rawQuery(
            "SELECT payload FROM objects WHERE slot=? ORDER BY part", arrayOf(slot),
        ).use { cursor -> while (cursor.moveToNext()) bytes.write(cursor.getBlob(0)) }
        if (bytes.size() == 0) return null
        return try {
            open(slot, bytes.toByteArray())
        } catch (_: Exception) {
            // A value that cannot be opened right now (transient keystore
            // failure, an old/broken build, an invalidated key) must not
            // crash-loop startup, but it must not be deleted either: the
            // slot may hold the saved login or Gateway grant, and deleting
            // it turns a recoverable failure into permanent login loss
            // after an update. Keep the ciphertext and let the caller
            // fall back to its empty state / re-login for this launch.
            null
        }
    }

    internal fun invalidate(scope: String) {
        transaction { db ->
            clearResponses(scope)
            db.delete("personal", "slot=?", arrayOf("cache:$scope"))
            db.delete("snapshots", "scope=?", arrayOf(scope))
            db.delete("objects", "slot GLOB ?", arrayOf("row:$scope:*"))
            // Purge derived recovery copies only. The signed upgrade's original
            // SQLite, SecureStore and pending sync writes remain untouched.
            db.delete("objects", "slot=? OR slot GLOB ?", arrayOf("archive:$scope", "archive:$scope:*"))
            // Version 0 fits no pull: the next one starts over, and it starts by itself.
            val copied = load("sync:$scope") != null || load("position:$scope") != null
            store("position:$scope", if (copied) JSONObject().put("version", 0) else null)
            store("sync:$scope", null)
            store("docs-sync:$scope", null)
            store("access:$scope", JSONObject().put("generation", java.util.UUID.randomUUID().toString()))
        }
        permissionRevision.update { it + 1 }
        com.aoitalk.mobile.docs.invalidateMediaUi(scope)
        com.aoitalk.mobile.notifications.DeviceReminders.cancel(reminderContext, this, scope)
    }

    internal fun accessGeneration(scope: String): String =
        load("access:$scope")?.text("generation") ?: "initial"

    internal fun clearResponses(scope: String) {
        writableDatabase.delete("objects", "slot GLOB ?", arrayOf("http:$scope:*"))
    }

    private fun read(slot: String): JSONObject? {
        val encrypted = readableDatabase.rawQuery(
            "SELECT encrypted FROM personal WHERE slot=?", arrayOf(slot),
        ).use { if (it.moveToFirst()) it.getBlob(0) else return null }
        return try {
            open(slot, encrypted)
        } catch (_: Exception) {
            // Keep the ciphertext for recovery; see load().
            null
        }
    }

    private fun write(slot: String, json: JSONObject) {
        val bytes = json.toString().toByteArray()
        // Stay below Android's CursorWindow. Discard only the obsolete snapshot,
        // never a queued correction, if the next server result is too large.
        if (bytes.size > 1024 * 1024) {
            require(slot.startsWith("cache:"))
            writableDatabase.delete("personal", "slot=?", arrayOf(slot))
            return
        }
        val data = ContentValues().apply {
            put("slot", slot)
            put("encrypted", seal(slot, bytes))
        }
        check(writableDatabase.replaceOrThrow("personal", null, data) != -1L)
    }

    fun cache(scope: String, page: Page) {
        val items = JSONArray()
        page.items.forEach { items.put(it.json()) }
        write("cache:$scope", JSONObject().put("items", items).put("has_more", page.more))
    }

    fun cached(scope: String, query: String): Page? =
        read("cache:$scope")?.let { filterCache(parsePage(it), query) }

    // A structured correction retires one projected row. A pending free-text
    // correction and other cached rows still belong to the signed-in owner.
    internal fun retireCachedFact(scope: String, id: String) = transaction {
        val page = cached(scope, "") ?: return@transaction
        if (page.items.any { it.id == id }) cache(scope, page.copy(items = page.items.filterNot { it.id == id }))
    }

    // A single durable pending correction prevents reordering edits across reconnections.
    fun pending(scope: String): Correction? = read("outbox:$scope")?.let {
        Correction(it.text("id"), it.positive("version"), it.text("content"), it.getBoolean("attempted"),
            it.optString("action", "correct"))
    }

    fun stage(scope: String, edit: Correction) {
        write("outbox:$scope", JSONObject().put("id", edit.id).put("version", edit.version)
            .put("content", edit.content).put("attempted", edit.attempted).put("action", edit.action))
    }

    fun discard(scope: String) {
        writableDatabase.delete("personal", "slot=?", arrayOf("outbox:$scope"))
    }

    fun clear(scope: String) {
        writableDatabase.delete("personal", "slot IN (?,?)", arrayOf("outbox:$scope", "cache:$scope"))
    }
}

data class Correction(val id: String, val version: Int, val content: String, val attempted: Boolean,
                      val action: String = "correct")

internal fun filterCache(page: Page, query: String): Page = page.copy(items = page.items.filter {
    it.title.contains(query, ignoreCase = true) || it.body.contains(query, ignoreCase = true)
})
