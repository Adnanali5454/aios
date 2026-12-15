package dev.aios.ear

import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import okio.source
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.util.concurrent.TimeUnit

sealed class UploadResult {
    data class Ok(val id: String) : UploadResult()
    data class Retry(val why: String) : UploadResult()          // network / 5xx / 503 vault unmounted
    data class Fatal(val why: String) : UploadResult()          // 401/403/413: needs a human
    data class Corrupt(val why: String) : UploadResult()        // 422 sha mismatch
}

/** Talks to the home server Mac over Tailscale. MagicDNS HTTPS first, tailnet-IP fallback (F10). */
class Api(private val ctx: Context) {
    private val prefs = Prefs(ctx)

    companion object {
        val http: OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .writeTimeout(5, TimeUnit.MINUTES)
            .readTimeout(2, TimeUnit.MINUTES)
            .retryOnConnectionFailure(true)
            .build()
    }

    private fun bases() = listOf(prefs.baseUrl, prefs.fallbackUrl).filter { it.isNotBlank() }.distinct()
    private fun auth(b: Request.Builder) = b.header("Authorization", "Bearer ${prefs.token}")

    /** Runs [block] against the primary base URL, falling back on connection-level failure only. */
    private inline fun <T> withFallback(block: (String) -> T): T {
        var last: IOException? = null
        for (base in bases()) {
            try { return block(base) } catch (e: IOException) { last = e }
        }
        throw last ?: IOException("no server configured")
    }

    fun upload(c: Chunk, open: () -> InputStream): UploadResult = try {
        withFallback { base ->
            val audio = object : RequestBody() {
                override fun contentType() = "application/octet-stream".toMediaType()
                override fun writeTo(sink: BufferedSink) { open().use { sink.writeAll(it.source()) } }
            }
            val body = MultipartBody.Builder().setType(MultipartBody.FORM)
                .addFormDataPart("device_id", prefs.deviceId)
                .addFormDataPart("source", c.source)
                .addFormDataPart("start_ts", c.startTs)
                .addFormDataPart("end_ts", c.endTs)
                .addFormDataPart("sha256", c.sha256)
                .addFormDataPart("media_playing", if (c.mediaPlaying) "1" else "0")
                .apply {
                    c.counterparty?.let { addFormDataPart("counterparty", it) }
                    c.direction?.let { addFormDataPart("direction", it) }
                    c.sim?.let { addFormDataPart("sim", it) }
                    c.metaJson?.let { addFormDataPart("meta", it) }
                }
                .addFormDataPart("audio_chunk", c.filename, audio)
                .build()
            http.newCall(auth(Request.Builder().url("$base/v1/ingest")).post(body).build()).execute().use { r ->
                val txt = r.body?.string().orEmpty()
                when {
                    r.code == 202 -> {
                        val j = JSONObject(txt)
                        if (j.optBoolean("sha256_ok")) UploadResult.Ok(j.getString("id"))
                        else UploadResult.Corrupt("server says sha256 mismatch")
                    }
                    r.code == 422 -> UploadResult.Corrupt("sha256 mismatch")
                    r.code == 401 || r.code == 403 -> UploadResult.Fatal("auth rejected (${r.code}) — re-pair the device")
                    r.code == 413 -> UploadResult.Fatal("chunk too large")
                    else -> UploadResult.Retry("HTTP ${r.code}: ${txt.take(120)}")
                }
            }
        }
    } catch (e: IOException) {
        UploadResult.Retry("network: ${e.message}")
    }

    fun heartbeat(state: String): Boolean = if (!prefs.configured) false else try {
        val db = QueueDb.get(ctx)
        val (depth, bytes, oldest) = db.queueStats()
        val bat = ctx.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val level = bat?.let { it.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) * 100 / it.getIntExtra(BatteryManager.EXTRA_SCALE, 100) }
        val charging = (bat?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0) != 0
        val body = JSONObject().apply {
            put("ts", CaptureState.isoNow()); put("state", state)
            put("queue_depth", depth); put("queue_bytes", bytes)
            oldest?.let { put("oldest_pending_epoch", it / 1000.0) }
            if (prefs.lastUploadAt > 0) put("last_upload_epoch", prefs.lastUploadAt / 1000.0)
            put("battery", level); put("charging", charging)
            put("minutes_today", "%.1f".format(db.minutesToday(CaptureState.today())).toDouble())
            put("app_version", BuildConfig.VERSION_NAME)
            if (System.currentTimeMillis() - prefs.lastErrorAt < 3_600_000) put("last_error", prefs.lastError)
            put("extra", JSONObject().put("private_until", prefs.privateUntil).put("want_capture", prefs.wantCapture))
        }.toString().toRequestBody("application/json".toMediaType())
        withFallback { base ->
            http.newCall(auth(Request.Builder().url("$base/v1/heartbeat")).post(body).build()).execute().use { it.isSuccessful }
        }
    } catch (e: Exception) { false }

    /** Rewind phone lane: app-in-front and what's-playing spans. */
    fun postActivity(items: JSONArray): Boolean = if (!prefs.configured) false else try {
        val body = JSONObject().put("items", items).toString().toRequestBody("application/json".toMediaType())
        withFallback { base ->
            http.newCall(auth(Request.Builder().url("$base/v1/activity")).post(body).build()).execute().use { it.isSuccessful }
        }
    } catch (e: Exception) { false }

    fun sendGaps(): Boolean {
        val db = QueueDb.get(ctx)
        val gaps = db.unsentGaps()
        if (gaps.isEmpty()) return true
        val arr = JSONArray()
        gaps.forEach { g -> arr.put(JSONObject().put("start_ts", g.startTs).put("end_ts", g.endTs).put("reason", g.reason).put("detail", g.detail)) }
        return try {
            withFallback { base ->
                http.newCall(auth(Request.Builder().url("$base/v1/gaps"))
                    .post(arr.toString().toRequestBody("application/json".toMediaType())).build()).execute().use {
                    if (it.isSuccessful) { db.markGapsSent(gaps.map { g -> g.id }); true } else false
                }
            }
        } catch (e: IOException) { false }
    }

    /** Stage 2 zero-loss check: every sha256 this phone ever produced vs what the server holds. */
    fun reconcile(): Pair<Int, List<String>> {
        val local = QueueDb.get(ctx).ledger()
        val server = withFallback { base ->
            http.newCall(auth(Request.Builder().url("$base/v1/ledger?since_epoch=0")).get().build()).execute().use { r ->
                if (!r.isSuccessful) throw IOException("HTTP ${r.code}")
                val items = JSONObject(r.body!!.string()).getJSONArray("items")
                (0 until items.length()).map { items.getJSONObject(it).getString("sha256") }.toSet()
            }
        }
        val missing = local.filter { (sha, st) -> st == "uploaded" && sha !in server }.map { it.first }
        return local.size to missing
    }

    fun ping(): String = try {
        withFallback { base ->
            http.newCall(Request.Builder().url("$base/v1/health").get().build()).execute().use { "${it.code} ${it.body?.string()} via $base" }
        }
    } catch (e: IOException) { "unreachable: ${e.message}" }

    fun ledgerFile(): File {
        val f = File(ctx.cacheDir, "aios-ear-ledger.txt")
        f.writeText(QueueDb.get(ctx).ledger().joinToString("\n") { "${it.first} ${it.second}" })
        return f
    }
}
