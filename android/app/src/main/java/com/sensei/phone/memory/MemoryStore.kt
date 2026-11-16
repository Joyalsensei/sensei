package com.sensei.phone.memory

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import org.json.JSONObject

/** One write waiting to be pushed to the PC, with the outbox row that carries it. */
data class PendingPush(
    val outboxId: Long,
    val text: String,
    val createdAt: Long,
    /** "memory" or "note" — the PC stores them differently, so it must know. */
    val kind: String = "memory",
)

/** A note the user dictated, with when it was said. */
data class Note(val text: String, val createdAt: Long)

/**
 * A reminder that is still waiting to fire.
 *
 * Stored rather than kept only in the alarm, because an alarm does not survive a
 * reboot or an app update and cannot be listed: "what did I ask you to remind me
 * about?" needs a row to read, and [id] is what the alarm is keyed by so it can
 * be cancelled again.
 */
data class Reminder(val id: Long, val text: String, val triggerAt: Long)

/**
 * Phone-side memory.
 *
 * Two tables on purpose:
 *
 * - `memories` is what the phone brain reads and writes.
 * - `outbox` is an append-only journal. Every write also lands here with the
 *   memory marked `synced = 0`, and a row leaves the journal only after the
 *   PC confirms it stored the fact — so a dead network, a sleeping laptop or
 *   a dropped connection loses nothing.
 *
 * Pulled facts (saved on the PC) are inserted with `synced = 1` and never
 * journalled, which is what stops them echoing back up on the next sync. The
 * PC is canonical, so each pull REPLACES the `synced = 1` mirror instead of
 * merging into it: a fact SENSEI corrected or deleted on the PC disappears
 * here too, and no stale wording piles up next to the new one.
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
        createNotes(db)
        createReminders(db)
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        // Notes arrived after the first release, so a store created by it has to
        // be given the table rather than recreated.
        if (oldVersion < 2) createNotes(db)
        if (oldVersion < 3) createReminders(db)
    }

    private fun createReminders(db: SQLiteDatabase) {
        db.execSQL(
            "CREATE TABLE IF NOT EXISTS reminders (" +
                "id INTEGER PRIMARY KEY AUTOINCREMENT, " +
                "text TEXT NOT NULL, " +
                "trigger_at INTEGER NOT NULL, " +
                "created_at INTEGER NOT NULL)"
        )
    }

    /** Store a reminder and hand back the row the alarm is keyed by. */
    fun addReminder(text: String, triggerAt: Long): Reminder {
        val id = writableDatabase.insert(
            "reminders",
            null,
            ContentValues().apply {
                put("text", text)
                put("trigger_at", triggerAt)
                put("created_at", System.currentTimeMillis())
            },
        )
        return Reminder(id, text, triggerAt)
    }

    /**
     * Reminders still to come, soonest first.
     *
     * Rows more than a minute past are dropped on the way: they have either
     * fired (the receiver removes them) or were lost with the alarm, and leaving
     * them would make her read out reminders that can never arrive.
     */
    fun pendingReminders(): List<Reminder> {
        writableDatabase.delete(
            "reminders",
            "trigger_at < ?",
            arrayOf((System.currentTimeMillis() - 60_000L).toString()),
        )
        return queryReminders("trigger_at >= ?", arrayOf((System.currentTimeMillis() - 60_000L).toString()))
    }

    /** Every stored row — used to re-arm alarms after a reboot. */
    fun storedReminders(): List<Reminder> = queryReminders(null, null)

    private fun queryReminders(selection: String?, args: Array<String>?): List<Reminder> {
        val out = mutableListOf<Reminder>()
        readableDatabase.query(
            "reminders",
            arrayOf("id", "text", "trigger_at"),
            selection,
            args,
            null,
            null,
            "trigger_at ASC",
        ).use { cursor ->
            while (cursor.moveToNext()) {
                out += Reminder(cursor.getLong(0), cursor.getString(1), cursor.getLong(2))
            }
        }
        return out
    }

    fun deleteReminder(id: Long) {
        writableDatabase.delete("reminders", "id = ?", arrayOf(id.toString()))
    }

    /** Delete reminders whose text contains [text]; returns how many went. */
    fun deleteRemindersMatching(text: String): Int =
        writableDatabase.delete("reminders", "text LIKE ?", arrayOf("%$text%"))

    fun deleteAllReminders(): Int = writableDatabase.delete("reminders", null, null)

    private fun createNotes(db: SQLiteDatabase) {
        db.execSQL(
            "CREATE TABLE IF NOT EXISTS notes (" +
                "id INTEGER PRIMARY KEY AUTOINCREMENT, " +
                "text TEXT NOT NULL, " +
                "created_at INTEGER NOT NULL)"
        )
    }

    /**
     * Save a note and return it with the timestamp it got.
     *
     * Deliberately separate from [remember]: a fact is something about the user
     * that shapes future answers, a note is content they asked to keep (a
     * shopping list, a plate number, what they were told on a call). Mixing
     * them would feed every note into the prompt as if it were a preference.
     */
    fun saveNote(text: String): Note {
        val now = System.currentTimeMillis()
        val db = writableDatabase
        db.insert(
            "notes",
            null,
            ContentValues().apply {
                put("text", text)
                put("created_at", now)
            },
        )
        // Notes go to the laptop through the same outbox facts use: the PC's
        // read_notes reads the files this becomes, so a note said to the phone
        // turns up when the laptop is asked instead.
        db.insert(
            "outbox",
            null,
            ContentValues().apply {
                put("kind", "note")
                put("payload", JSONObject().put("text", text).put("created_at", now).toString())
                put("created_at", now)
            },
        )
        return Note(text, now)
    }

    /** Newest-first notes containing [query]; a blank query means "all of them". */
    fun searchNotes(query: String, limit: Int = 10): List<Note> {
        val trimmed = query.trim()
        val out = mutableListOf<Note>()
        readableDatabase.query(
            "notes",
            arrayOf("text", "created_at"),
            if (trimmed.isEmpty()) null else "text LIKE ?",
            if (trimmed.isEmpty()) null else arrayOf("%$trimmed%"),
            null,
            null,
            "created_at DESC",
            limit.toString(),
        ).use { cursor ->
            while (cursor.moveToNext()) {
                out += Note(cursor.getString(0), cursor.getLong(1))
            }
        }
        return out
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

    /** How many writes are waiting for the PC. */
    fun pendingSyncCount(): Int {
        readableDatabase.rawQuery("SELECT COUNT(*) FROM outbox", null).use { cursor ->
            return if (cursor.moveToFirst()) cursor.getInt(0) else 0
        }
    }

    /** The queue, oldest first, ready to POST to the PC. */
    fun pendingPushes(limit: Int = 200): List<PendingPush> {
        val out = mutableListOf<PendingPush>()
        readableDatabase.rawQuery(
            "SELECT id, payload, created_at, kind FROM outbox ORDER BY id LIMIT ?",
            arrayOf(limit.toString()),
        ).use { cursor ->
            while (cursor.moveToNext()) {
                val payload = cursor.getString(1)
                val text = try {
                    JSONObject(payload).optString("text")
                } catch (e: Exception) {
                    ""
                }
                if (text.isNotBlank()) {
                    out += PendingPush(
                        outboxId = cursor.getLong(0),
                        text = text,
                        createdAt = cursor.getLong(2),
                        kind = cursor.getString(3) ?: "memory",
                    )
                }
            }
        }
        return out
    }

    /**
     * Drop pushes the PC confirmed it stored, and mark the matching memories
     * as synced. Only called after a successful response — anything left in
     * the outbox is retried on the next sync.
     */
    fun ackPushes(pushes: List<PendingPush>) {
        if (pushes.isEmpty()) return
        val db = writableDatabase
        db.beginTransaction()
        try {
            for (push in pushes) {
                db.delete("outbox", "id = ?", arrayOf(push.outboxId.toString()))
                if (push.kind == "memory") {
                    db.execSQL(
                        "UPDATE memories SET synced = 1 WHERE text = ?",
                        arrayOf(push.text),
                    )
                }
            }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    /**
     * Replace the phone's mirror of the PC's facts with [texts].
     *
     * Rows still waiting in the outbox are untouched (they are the phone's own
     * unsynced writes), but every previously pulled row is dropped and the
     * PC's list is re-inserted, so a fact corrected or removed on the PC is
     * corrected or removed here too. Timestamps are spread just below `now` in
     * the PC's order, so the newest PC facts stay the newest on the phone —
     * otherwise every pull shares one millisecond and the prompt (which shows
     * the most recent facts) surfaces an arbitrary older slice.
     *
     * Returns how many facts the mirror now holds.
     */
    fun mergePulled(texts: List<String>): Int {
        if (texts.isEmpty()) return 0
        val now = System.currentTimeMillis()
        val db = writableDatabase
        var mirrored = 0
        db.beginTransaction()
        try {
            db.execSQL("DELETE FROM memories WHERE synced = 1")
            for ((index, raw) in texts.withIndex()) {
                val text = raw.trim()
                if (text.isEmpty()) continue
                val heldLocally = db.rawQuery(
                    "SELECT 1 FROM memories WHERE text = ? LIMIT 1",
                    arrayOf(text),
                ).use { it.moveToFirst() }
                if (heldLocally) {
                    mirrored++
                    continue
                }
                db.insert(
                    "memories",
                    null,
                    ContentValues().apply {
                        put("text", text)
                        put("created_at", now - (texts.size - index) * 1_000L)
                        put("synced", 1)
                    },
                )
                mirrored++
            }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
        return mirrored
    }

    /** How many facts this phone knows about, pulled ones included. */
    fun countMemories(): Int {
        readableDatabase.rawQuery("SELECT COUNT(*) FROM memories", null).use { cursor ->
            return if (cursor.moveToFirst()) cursor.getInt(0) else 0
        }
    }

    private companion object {
        const val DB_NAME = "sensei_phone.db"
        const val DB_VERSION = 3
    }
}
