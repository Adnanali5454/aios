package dev.aios.ear

import android.content.ContentUris
import android.content.Context
import android.provider.CallLog
import android.provider.MediaStore
import android.util.Log
import kotlinx.coroutines.launch
import java.io.File
import java.security.MessageDigest
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/**
 * Ingests Samsung's own call recordings (brief §2, §4.3, F17). Never trusts one fixed path:
 * queries MediaStore for recent audio whose path or name looks like a call recording, parses the
 * filename defensively (raw-filename fallback), cross-checks the call log for direction/SIM, and logs
 * a gap for any call that produced no recording (Wi-Fi calling, very short calls, recorder off).
 */
object CallRecordingIngester {
    private const val TAG = "AiosEarCalls"
    private val lock = Any()

    // "Call recording Maya Work_250923_142501", "Call recording +919876543210_250923_142501",
    // older One UI: "Maya the company 250923_1425", "Call_Maya_20250923-142501" …
    private val TS_PATTERNS = listOf(
        Regex("""^(.*?)[ _-]+(\d{6})[ _-](\d{6})$""") to "yyMMddHHmmss",
        Regex("""^(.*?)[ _-]+(\d{8})[ _-](\d{6})$""") to "yyyyMMddHHmmss",
        Regex("""^(.*?)[ _-]+(\d{6})[ _-](\d{4})$""") to "yyMMddHHmm",
    )
    // Cube ACR (WhatsApp / Meet / Telegram / Signal … VoIP calls), e.g. "WhatsApp Rahul (+91…) 2026-09-23 14-25-01"
    private val CUBE_TS = Regex("""(\d{4})-?(\d{2})-?(\d{2})[ _T-](\d{2})[-.:]?(\d{2})[-.:]?(\d{2})""")   // also "phone_20260923-234022"
    private val VOIP_APPS = listOf("whatsapp", "meet", "telegram", "signal", "skype", "teams", "zoom", "viber", "duo", "messenger", "instagram", "slack")

    fun voipApp(name: String, rel: String?): String? {
        val low = (name + " " + (rel ?: "")).lowercase()
        return VOIP_APPS.firstOrNull { low.contains(it) }
    }

    fun parseCube(displayName: String): Parsed {
        val base = displayName.substringBeforeLast('.')
        val m = CUBE_TS.find(base) ?: return Parsed(base.ifBlank { null }, null)
        val start = runCatching {
            LocalDateTime.of(m.groupValues[1].toInt(), m.groupValues[2].toInt(), m.groupValues[3].toInt(),
                m.groupValues[4].toInt(), m.groupValues[5].toInt(), m.groupValues[6].toInt())
                .atZone(ZoneId.systemDefault()).toInstant().toEpochMilli()
        }.getOrNull()
        val who = base.removeRange(m.range).replace(Regex("""(?i)\b(whatsapp|call|with|voip|recording|meet|telegram|signal|incoming|outgoing|in|out|phone)\b"""), " ")
            .replace(Regex("""[_\-]+"""), " ").trim()
        return Parsed(who.ifBlank { null }, start)     // null -> the call log / file name fills it in
    }

    data class Parsed(val counterparty: String?, val startMs: Long?)

    fun parseName(displayName: String): Parsed {
        var base = displayName.substringBeforeLast('.').trim()
        base = base.replace(Regex("""^(Call recording|Call_recording|Call|Recording)[ _-]*""", RegexOption.IGNORE_CASE), "")
        for ((re, fmt) in TS_PATTERNS) {
            val m = re.find(base) ?: continue
            val who = m.groupValues[1].trim(' ', '_', '-').ifBlank { null }
            val start = runCatching {
                LocalDateTime.parse(m.groupValues[2] + m.groupValues[3], DateTimeFormatter.ofPattern(fmt))
                    .atZone(ZoneId.systemDefault()).toInstant().toEpochMilli()
            }.getOrNull()
            return Parsed(who, start)
        }
        return Parsed(base.ifBlank { null }, null)   // raw-filename fallback
    }

    private fun isCube(relPath: String?) = (relPath ?: "").lowercase().let { it.contains("cubecallrecorder") || it.contains("cube acr") || it.contains("cubeacr") }

    private fun looksLikeCall(relPath: String?, name: String): Boolean {
        val p = (relPath ?: "").lowercase()
        return p.contains("recordings/call") || p.contains("call recordings") || p.contains("/call/") || isCube(relPath) ||
            name.lowercase().startsWith("call recording") || name.lowercase().startsWith("call_")
    }

    private val retryScope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.IO)
    @Volatile private var retryPending = false

    fun scan(ctx: Context): Unit = synchronized(lock) {
        val deferred = try { scanRecordings(ctx) } catch (e: Exception) { Log.e(TAG, "scan failed", e); Prefs(ctx).error("call scan: ${e.message}"); false }
        if (deferred && !retryPending) {          // a recording was still being written: look again shortly
            retryPending = true
            retryScope.launch { kotlinx.coroutines.delay(15_000); retryPending = false; scan(ctx.applicationContext) }
        }
        try { scanUnrecordedCalls(ctx) } catch (e: SecurityException) { /* call-log permission not granted */ }
        catch (e: Exception) { Log.e(TAG, "call-log scan failed", e) }
    }

    /** Returns true if a call recording was seen but deferred because it is still being written. */
    private fun scanRecordings(ctx: Context): Boolean {
        var deferred = false
        val prefs = Prefs(ctx)
        val db = QueueDb.get(ctx)
        val wm = prefs.callScanWatermark
        val uri = MediaStore.Files.getContentUri(MediaStore.VOLUME_EXTERNAL)
        val proj = arrayOf(MediaStore.MediaColumns._ID, MediaStore.MediaColumns.DISPLAY_NAME, MediaStore.MediaColumns.RELATIVE_PATH,
            MediaStore.MediaColumns.DATA, MediaStore.MediaColumns.DATE_ADDED, MediaStore.MediaColumns.DATE_MODIFIED,
            MediaStore.MediaColumns.SIZE, MediaStore.MediaColumns.DURATION, MediaStore.MediaColumns.MIME_TYPE)
        var maxAdded = wm
        ctx.contentResolver.query(uri, proj,
            "${MediaStore.MediaColumns.DATE_ADDED} >= ? AND ${MediaStore.MediaColumns.MIME_TYPE} LIKE 'audio/%'",
            arrayOf((wm - 120).toString()), "${MediaStore.MediaColumns.DATE_ADDED} ASC")?.use { c ->
            while (c.moveToNext()) {
                val id = c.getLong(0)
                val name = c.getString(1) ?: continue
                val rel = c.getString(2)
                val path = c.getString(3)
                val added = c.getLong(4)
                val modified = c.getLong(5)
                val size = c.getLong(6)
                val durMs = c.getLong(7)
                if (!looksLikeCall(rel, name)) continue
                // still being written? wait for the next scan
                if (System.currentTimeMillis() / 1000 - modified < 10) { deferred = true; continue }
                val key = "rec:$id:$size"
                if (db.seenCall(key)) { maxAdded = maxOf(maxAdded, added); continue }
                val f = path?.let { File(it) }
                val sha = sha256(ctx, f, ContentUris.withAppendedId(uri, id)) ?: continue
                if (db.hasSha(sha)) { db.markCallSeen(key); continue }
                val cube = isCube(rel)
                val parsed = if (cube) parseCube(name) else parseName(name)
                // Cube names cellular calls "phone_<timestamp>": those are in the call log, not VoIP
                val cellular = cube && name.lowercase().startsWith("phone")
                val voip = if (cube && !cellular) voipApp(name, rel) ?: "voip" else null
                val start = parsed.startMs ?: ((modified * 1000) - durMs)
                val end = start + (if (durMs > 0) durMs else 0)
                val log = if (voip == null) matchCallLog(ctx, start, end) else null   // VoIP calls aren't in the call log
                val counterparty = parsed.counterparty ?: log?.name ?: log?.number ?: name
                db.insertChunk(Chunk(0, path ?: "", false, ContentUris.withAppendedId(uri, id).toString(), sha, "call",
                    CaptureState.iso(start), CaptureState.iso(end), counterparty, log?.direction ?: voip?.let { "voip:$it" }, log?.sim, false, size,
                    "pending", 0, 0, name,
                    org.json.JSONObject().put("raw_filename", name).put("relative_path", rel).put("number", log?.number)
                        .put("parsed_ok", parsed.startMs != null).put("call_log_id", log?.id).put("recorder", if (cube) "cube_acr" else "samsung")
                        .put("voip_app", voip).toString()))
                db.markCallSeen(key)
                log?.let { db.markCallSeen("log:${it.id}") }
                maxAdded = maxOf(maxAdded, added)
                Log.i(TAG, "queued call recording $name -> $counterparty")
            }
        }
        prefs.callScanWatermark = maxAdded
        Workers.uploadNow(ctx)
        return deferred
    }

    data class LogEntry(val id: Long, val number: String?, val name: String?, val direction: String, val sim: String?,
                        val date: Long, val durationS: Long)

    private fun matchCallLog(ctx: Context, start: Long, end: Long): LogEntry? = try {
        queryLog(ctx, start - 120_000, "${CallLog.Calls.DATE} <= ?", arrayOf((end + 60_000).toString()))
            .minByOrNull { kotlin.math.abs(it.date - start) }?.takeIf { kotlin.math.abs(it.date - start) < 180_000 }
    } catch (e: SecurityException) { null }

    private fun queryLog(ctx: Context, since: Long, extra: String? = null, extraArgs: Array<String> = emptyArray()): List<LogEntry> {
        val sel = "${CallLog.Calls.DATE} >= ?" + (extra?.let { " AND $it" } ?: "")
        val out = mutableListOf<LogEntry>()
        ctx.contentResolver.query(CallLog.Calls.CONTENT_URI,
            arrayOf(CallLog.Calls._ID, CallLog.Calls.NUMBER, CallLog.Calls.CACHED_NAME, CallLog.Calls.TYPE,
                CallLog.Calls.PHONE_ACCOUNT_ID, CallLog.Calls.DATE, CallLog.Calls.DURATION),
            sel, arrayOf(since.toString(), *extraArgs), "${CallLog.Calls.DATE} ASC")?.use { c ->
            while (c.moveToNext()) {
                val dir = when (c.getInt(3)) {
                    CallLog.Calls.INCOMING_TYPE -> "incoming"; CallLog.Calls.OUTGOING_TYPE -> "outgoing"
                    CallLog.Calls.MISSED_TYPE -> "missed"; else -> "other"
                }
                out += LogEntry(c.getLong(0), c.getString(1), c.getString(2), dir, c.getString(4), c.getLong(5), c.getLong(6))
            }
        }
        return out
    }

    /** A connected call with no recording 3 min after it ended is logged as a gap (never silent). */
    private fun scanUnrecordedCalls(ctx: Context) {
        val prefs = Prefs(ctx)
        val db = QueueDb.get(ctx)
        val now = System.currentTimeMillis()
        var wm = prefs.callLogWatermark
        for (e in queryLog(ctx, prefs.callLogWatermark)) {
            val endMs = e.date + e.durationS * 1000
            if (now - endMs < 180_000) break          // too recent; recording may still be arriving
            wm = maxOf(wm, e.date + 1)
            if (e.durationS <= 0 || db.seenCall("log:${e.id}")) continue
            val short = e.durationS < 10
            db.addGap(CaptureState.iso(e.date), CaptureState.iso(endMs), "call_not_recorded",
                "${e.direction} ${e.name ?: e.number ?: "unknown"} ${e.durationS}s" +
                    (if (short) " (short call — Samsung may skip)" else " (Wi-Fi calling? auto-record off?)"))
            db.markCallSeen("log:${e.id}")
        }
        prefs.callLogWatermark = wm
    }

    private fun sha256(ctx: Context, f: File?, uri: android.net.Uri): String? = try {
        val md = MessageDigest.getInstance("SHA-256")
        val ins = if (f != null && f.canRead()) f.inputStream() else ctx.contentResolver.openInputStream(uri)
        ins!!.use { s -> val buf = ByteArray(1 shl 16); while (true) { val n = s.read(buf); if (n < 0) break; md.update(buf, 0, n) } }
        md.digest().joinToString("") { "%02x".format(it) }
    } catch (e: Exception) { Log.w(TAG, "cannot read $uri: ${e.message}"); null }

    /** After the server confirmed receipt: remove Samsung's original (needs All-files access). */
    fun deleteOriginal(ctx: Context, c: Chunk) {
        val ok = File(c.path).let { it.exists() && it.delete() } ||
            runCatching { c.contentUri?.let { ctx.contentResolver.delete(android.net.Uri.parse(it), null, null) } ?: 0 }.getOrDefault(0) > 0
        if (!ok) {
            Prefs(ctx).error("could not delete original call recording ${c.filename}")
            Notifier.alert(ctx, Notifier.ID_ERROR, "Call recording not deleted",
                "${c.filename} was uploaded but could not be deleted. Grant 'All files access' to AIOS Ear.")
        } else {
            runCatching { android.media.MediaScannerConnection.scanFile(ctx, arrayOf(c.path), null, null) }
        }
    }
}
