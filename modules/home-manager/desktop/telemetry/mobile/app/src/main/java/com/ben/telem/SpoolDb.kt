package com.ben.telem

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import org.json.JSONObject

class SpoolDb(context: Context) : SQLiteOpenHelper(context, "telem_spool.db", null, 1) {

    data class QueuedRow(val id: Long, val json: JSONObject)

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS queued_app_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uid TEXT UNIQUE NOT NULL,
                payload TEXT NOT NULL,
                created_ms INTEGER NOT NULL
            )
            """.trimIndent()
        )
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS queued_location_pings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uid TEXT UNIQUE NOT NULL,
                payload TEXT NOT NULL,
                created_ms INTEGER NOT NULL
            )
            """.trimIndent()
        )
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS queued_markers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uid TEXT UNIQUE NOT NULL,
                payload TEXT NOT NULL,
                created_ms INTEGER NOT NULL
            )
            """.trimIndent()
        )
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit

    fun enqueueAppEvent(uid: String, payload: JSONObject) {
        insertRow("queued_app_events", uid, payload)
    }

    fun enqueueLocationPing(uid: String, payload: JSONObject) {
        insertRow("queued_location_pings", uid, payload)
    }

    fun enqueueMarker(uid: String, payload: JSONObject) {
        insertRow("queued_markers", uid, payload)
    }

    private fun insertRow(table: String, uid: String, payload: JSONObject) {
        val cv = ContentValues().apply {
            put("uid", uid)
            put("payload", payload.toString())
            put("created_ms", System.currentTimeMillis())
        }
        writableDatabase.insertWithOnConflict(table, null, cv, SQLiteDatabase.CONFLICT_IGNORE)
    }

    fun peekAppEvents(limit: Int = 400): List<QueuedRow> = peekTable("queued_app_events", limit)
    fun peekLocationPings(limit: Int = 200): List<QueuedRow> = peekTable("queued_location_pings", limit)
    fun peekMarkers(limit: Int = 100): List<QueuedRow> = peekTable("queued_markers", limit)

    private fun peekTable(table: String, limit: Int): List<QueuedRow> {
        val out = mutableListOf<QueuedRow>()
        readableDatabase.rawQuery(
            "SELECT id, payload FROM $table ORDER BY id ASC LIMIT ?",
            arrayOf(limit.toString())
        ).use { cur ->
            while (cur.moveToNext()) {
                val id = cur.getLong(0)
                val raw = cur.getString(1)
                try {
                    out.add(QueuedRow(id, JSONObject(raw)))
                } catch (_: Throwable) {
                    // Skip malformed row.
                }
            }
        }
        return out
    }

    fun deleteIds(table: String, ids: List<Long>) {
        if (ids.isEmpty()) return
        val db = writableDatabase
        db.beginTransaction()
        try {
            ids.chunked(200).forEach { chunk ->
                val placeholders = chunk.joinToString(",") { "?" }
                db.delete(table, "id IN ($placeholders)", chunk.map { it.toString() }.toTypedArray())
            }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    fun pendingCounts(): Triple<Int, Int, Int> {
        fun count(table: String): Int {
            readableDatabase.rawQuery("SELECT COUNT(*) FROM $table", null).use { cur ->
                return if (cur.moveToFirst()) cur.getInt(0) else 0
            }
        }
        return Triple(
            count("queued_app_events"),
            count("queued_location_pings"),
            count("queued_markers")
        )
    }
}
