package com.sensei.phone.memory

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import org.json.JSONObject

/**
 * Phone-side memory.
 *
 * Two tables on purpose:
 *
 * - `memories` is what the phone brain reads and writes.
 * - `outbox` is an append-only journal. Every write also lands here with the
 *   memory marked `synced = 0`; Phase 5 flushes the journal to the PC and
 *   flips the flag. Keeping the journal now means no write is lost when sync
 *   is added later, and there is nothing to migrate.
 */
class MemoryStore(context: Context) :
    SQLiteOpenHelper(context.applicationContext, DB_NAME, null, DB_VERSION) {

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            "CREATE TABLE memories (" +
                "id INTEGER PRIMARY KEY AUTOINCREMENT, " +
                "text TEXT NOT NULL, " +
                "created_at INTEGER NOT NULL, " +
                "synced INTEGER NOT NULL DEFAULT 0)"
        )
        db.execSQL(
            "CREATE TABLE outbox (" +
                "id INTEGER PRIMARY KEY AUTOINCREMENT, " +
                "kind TEXT NOT NULL, " +
                "payload TEXT NOT NULL, " +
                "created_at INTEGER NOT NULL)"
        )
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        // Version 1 is the first release; add migrations here when the schema changes.
    }

    /** Save a fact and journal it for the next PC sync. */
    fun remember(text: String): Long {
        val now = System.currentTimeMillis()
        val db = writableDatabase

        val id = db.insert(
            "memories",
            null,
            ContentValues().apply {
                put("text", text)
                put("created_at", now)
                put("synced", 0)
            },
        )

        val payload = JSONObject()
            .put("text", text)
            .put("created_at", now)
            .toString()
        db.insert(
            "outbox",
            null,
            ContentValues().apply {
                put("kind", "memory")
                put("payload", payload)
                put("created_at", now)
            },
        )
        return id
    }

    /** Newest-first facts matching [query]; blank query means "most recent". */
    fun recall(query: String, limit: Int = 5): List<String> {
        val trimmed = query.trim()
        val selection = if (trimmed.isEmpty()) null else "text LIKE ?"
        val args = if (trimmed.isEmpty()) null else arrayOf("%$trimmed%")

        val out = mutableListOf<String>()
        readableDatabase.query(
            "memories",
            arrayOf("text"),
            selection,
            args,
            null,
            null,
            "created_at DESC",
            limit.toString(),
        ).use { cursor ->
            while (cursor.moveToNext()) {
                out += cursor.getString(0)
            }
        }
        return out
    }

    /** How many writes are waiting for the PC (Phase 5 uses this). */
    fun pendingSyncCount(): Int {
        readableDatabase.rawQuery("SELECT COUNT(*) FROM outbox", null).use { cursor ->
            return if (cursor.moveToFirst()) cursor.getInt(0) else 0
        }
    }

    private companion object {
        const val DB_NAME = "sensei_phone.db"
        const val DB_VERSION = 1
    }
}
