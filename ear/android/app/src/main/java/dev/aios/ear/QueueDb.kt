package dev.aios.ear

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper

data class Chunk(
    val id: Long,
    val path: String,            // encrypted ambient chunk in filesDir, or Samsung's original call recording
    val encrypted: Boolean,
    val contentUri: String?,     // MediaStore uri for call recordings (for deletion)
    val sha256: String,
    val source: String,          // ambient | call
    val startTs: String,
    val endTs: String,
    val counterparty: String?,
    val direction: String?,
    val sim: String?,
    val mediaPlaying: Boolean,
    val bytes: Long,
    val status: String,          // pending | uploaded | failed
    val attempts: Int,
    val createdAt: Long,
    val filename: String,
    val metaJson: String?,
)

data class Gap(val id: Long, val startTs: String, val endTs: String, val reason: String, val detail: String?)

/**
 * Local upload queue + a permanent sha256 ledger. The ledger keeps every chunk ever produced, so
 * "upload loss" can be measured exactly against the server ledger (Stage 2 acceptance).
 */
class QueueDb private constructor(ctx: Context) : SQLiteOpenHelper(ctx, "queue.db", null, 1) {
    companion object {
        @Volatile private var inst: QueueDb? = null
        fun get(ctx: Context) = inst ?: synchronized(this) { inst ?: QueueDb(ctx.applicationContext).also { inst = it } }
    }

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            """CREATE TABLE chunks(id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, encrypted INTEGER NOT NULL,
               content_uri TEXT, sha256 TEXT NOT NULL UNIQUE, source TEXT NOT NULL, start_ts TEXT NOT NULL, end_ts TEXT NOT NULL,
               counterparty TEXT, direction TEXT, sim TEXT, media_playing INTEGER DEFAULT 0, bytes INTEGER NOT NULL,
               status TEXT NOT NULL, attempts INTEGER DEFAULT 0, created_at INTEGER NOT NULL, uploaded_at INTEGER,
               server_id TEXT, last_error TEXT, filename TEXT NOT NULL, meta_json TEXT)"""
        )
        db.execSQL("CREATE INDEX chunks_status ON chunks(status, source, created_at)")
        db.execSQL(
            """CREATE TABLE gaps(id INTEGER PRIMARY KEY AUTOINCREMENT, start_ts TEXT NOT NULL, end_ts TEXT NOT NULL,
               reason TEXT NOT NULL, detail TEXT, sent INTEGER DEFAULT 0)"""
        )
        db.execSQL("CREATE TABLE seen_calls(key TEXT PRIMARY KEY, at INTEGER NOT NULL)")
        db.execSQL("CREATE TABLE stats(day TEXT PRIMARY KEY, speech_ms INTEGER DEFAULT 0, chunks INTEGER DEFAULT 0)")
    }

    override fun onUpgrade(db: SQLiteDatabase, o: Int, n: Int) {}

    fun insertChunk(c: Chunk): Long = writableDatabase.insertWithOnConflict("chunks", null, ContentValues().apply {
        put("path", c.path); put("encrypted", if (c.encrypted) 1 else 0); put("content_uri", c.contentUri)
        put("sha256", c.sha256); put("source", c.source); put("start_ts", c.startTs); put("end_ts", c.endTs)
        put("counterparty", c.counterparty); put("direction", c.direction); put("sim", c.sim)
        put("media_playing", if (c.mediaPlaying) 1 else 0); put("bytes", c.bytes); put("status", "pending")
        put("created_at", System.currentTimeMillis()); put("filename", c.filename); put("meta_json", c.metaJson)
    }, SQLiteDatabase.CONFLICT_IGNORE)

    /** Calls first (they're short-lived on disk and near-real-time), then ambient oldest-first. */
    fun pending(limit: Int = 50): List<Chunk> = readableDatabase.rawQuery(
        "SELECT * FROM chunks WHERE status='pending' ORDER BY CASE source WHEN 'call' THEN 0 ELSE 1 END, created_at LIMIT ?",
        arrayOf(limit.toString())
    ).use { cur ->
        val out = mutableListOf<Chunk>()
        while (cur.moveToNext()) {
            fun s(n: String) = cur.getString(cur.getColumnIndexOrThrow(n))
            fun l(n: String) = cur.getLong(cur.getColumnIndexOrThrow(n))
            out += Chunk(l("id"), s("path"), l("encrypted") == 1L, s("content_uri"), s("sha256"), s("source"),
                s("start_ts"), s("end_ts"), s("counterparty"), s("direction"), s("sim"), l("media_playing") == 1L,
                l("bytes"), s("status"), l("attempts").toInt(), l("created_at"), s("filename"), s("meta_json"))
        }
        out
    }

    fun markUploaded(id: Long, serverId: String) = writableDatabase.execSQL(
        "UPDATE chunks SET status='uploaded', uploaded_at=?, server_id=?, last_error=NULL WHERE id=?",
        arrayOf<Any?>(System.currentTimeMillis(), serverId, id)
    )

    fun markAttempt(id: Long, err: String) = writableDatabase.execSQL(
        "UPDATE chunks SET attempts=attempts+1, last_error=? WHERE id=?", arrayOf<Any?>(err.take(300), id)
    )

    fun markFailed(id: Long, err: String) = writableDatabase.execSQL(
        "UPDATE chunks SET status='failed', last_error=? WHERE id=?", arrayOf<Any?>(err.take(300), id)
    )

    fun queueStats(): Triple<Int, Long, Long?> = readableDatabase.rawQuery(
        "SELECT COUNT(*), COALESCE(SUM(bytes),0), MIN(created_at) FROM chunks WHERE status='pending'", null
    ).use { c -> c.moveToFirst(); Triple(c.getInt(0), c.getLong(1), if (c.isNull(2)) null else c.getLong(2)) }

    fun ledger(): List<Pair<String, String>> = readableDatabase.rawQuery(
        "SELECT sha256, status FROM chunks ORDER BY created_at", null
    ).use { c -> buildList { while (c.moveToNext()) add(c.getString(0) to c.getString(1)) } }

    fun hasSha(sha: String): Boolean = readableDatabase.rawQuery(
        "SELECT 1 FROM chunks WHERE sha256=?", arrayOf(sha)
    ).use { it.moveToFirst() }

    fun addGap(startTs: String, endTs: String, reason: String, detail: String? = null) {
        writableDatabase.insert("gaps", null, ContentValues().apply {
            put("start_ts", startTs); put("end_ts", endTs); put("reason", reason); put("detail", detail)
        })
    }

    fun unsentGaps(): List<Gap> = readableDatabase.rawQuery(
        "SELECT id, start_ts, end_ts, reason, detail FROM gaps WHERE sent=0 LIMIT 200", null
    ).use { c -> buildList { while (c.moveToNext()) add(Gap(c.getLong(0), c.getString(1), c.getString(2), c.getString(3), c.getString(4))) } }

    fun markGapsSent(ids: List<Long>) {
        if (ids.isEmpty()) return
        writableDatabase.execSQL("UPDATE gaps SET sent=1 WHERE id IN (${ids.joinToString(",")})")
    }

    fun seenCall(key: String): Boolean {
        val c = readableDatabase.rawQuery("SELECT 1 FROM seen_calls WHERE key=?", arrayOf(key))
        return c.use { it.moveToFirst() }
    }

    fun markCallSeen(key: String) = writableDatabase.execSQL(
        "INSERT OR IGNORE INTO seen_calls(key, at) VALUES (?, ?)", arrayOf<Any?>(key, System.currentTimeMillis())
    )

    fun addSpeech(day: String, ms: Long, chunks: Int = 0) {
        writableDatabase.execSQL("INSERT OR IGNORE INTO stats(day) VALUES (?)", arrayOf(day))
        writableDatabase.execSQL("UPDATE stats SET speech_ms=speech_ms+?, chunks=chunks+? WHERE day=?", arrayOf<Any?>(ms, chunks, day))
    }

    fun minutesToday(day: String): Double = readableDatabase.rawQuery(
        "SELECT speech_ms FROM stats WHERE day=?", arrayOf(day)
    ).use { if (it.moveToFirst()) it.getLong(0) / 60000.0 else 0.0 }
}
