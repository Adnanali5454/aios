package dev.aios.ear

import android.app.AppOpsManager
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.ComponentName
import android.content.Context
import android.media.MediaMetadata
import android.media.session.MediaSessionManager
import android.media.session.PlaybackState
import android.os.Process
import android.service.notification.NotificationListenerService
import androidx.core.app.NotificationManagerCompat
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/** Only exists so Android lets us read the active media sessions (what is playing: reel, video, episode, song). */
class MediaWatcher : NotificationListenerService()

/**
 * Phone lane for Rewind: which app is in front (Android's own usage log — exact start/end, no guessing) and what is
 * playing (media session title + app). Sent to the home server Mac's /v1/activity every few minutes; queued on disk.
 */
object PhoneActivity {
    private data class Media(val pkg: String, val title: String, val start: Long, var last: Long)
    private var current: Media? = null

    fun usageGranted(ctx: Context): Boolean {
        val ops = ctx.getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
        return ops.unsafeCheckOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), ctx.packageName) == AppOpsManager.MODE_ALLOWED
    }

    fun mediaGranted(ctx: Context): Boolean = NotificationManagerCompat.getEnabledListenerPackages(ctx).contains(ctx.packageName)

    private fun queueFile(ctx: Context) = File(ctx.filesDir, "activity-queue.json")

    @Synchronized private fun append(ctx: Context, items: List<JSONObject>) {
        if (items.isEmpty()) return
        val f = queueFile(ctx)
        val arr = try { JSONArray(f.readText()) } catch (e: Exception) { JSONArray() }
        items.forEach { arr.put(it) }
        val trimmed = JSONArray()
        val from = maxOf(0, arr.length() - 5000)
        for (i in from until arr.length()) trimmed.put(arr.get(i))
        f.writeText(trimmed.toString())
    }

    private fun label(ctx: Context, pkg: String): String = try {
        ctx.packageManager.getApplicationLabel(ctx.packageManager.getApplicationInfo(pkg, 0)).toString()
    } catch (e: Exception) { pkg }

    /** Every ~30 s: what is playing right now. A span closes when the title/app changes or playback stops. */
    fun sampleMedia(ctx: Context) {
        if (!mediaGranted(ctx)) return
        val now = System.currentTimeMillis()
        val playing = try {
            val msm = ctx.getSystemService(Context.MEDIA_SESSION_SERVICE) as MediaSessionManager
            msm.getActiveSessions(ComponentName(ctx, MediaWatcher::class.java))
                .firstOrNull { it.playbackState?.state == PlaybackState.STATE_PLAYING }
        } catch (e: SecurityException) { null }
        val key = playing?.let { c ->
            val md = c.metadata
            val title = listOfNotNull(md?.getString(MediaMetadata.METADATA_KEY_TITLE) ?: md?.getString(MediaMetadata.METADATA_KEY_DISPLAY_TITLE),
                md?.getString(MediaMetadata.METADATA_KEY_ARTIST)).joinToString(" — ")
            c.packageName to title
        }
        val cur = current
        if (cur != null && key != null && cur.pkg == key.first && cur.title == key.second && now - cur.last < 120_000) {
            cur.last = now; return
        }
        if (cur != null && cur.last - cur.start >= 5_000) {
            append(ctx, listOf(JSONObject().put("app", label(ctx, cur.pkg)).put("title", cur.title.ifBlank { "(playing)" })
                .put("detail", cur.pkg).put("kind", "media").put("start", cur.start / 1000.0).put("end", cur.last / 1000.0)))
        }
        current = key?.let { Media(it.first, it.second, now, now) }
    }

    /** Every few minutes: foreground-app spans from Android's usage log since the last read. */
    fun collectUsage(ctx: Context) {
        if (!usageGranted(ctx)) return
        val prefs = ctx.getSharedPreferences("phone_activity", Context.MODE_PRIVATE)
        val now = System.currentTimeMillis()
        val from = prefs.getLong("usage_from", now - 2 * 3_600_000L)
        val usm = ctx.getSystemService(Context.USAGE_STATS_SERVICE) as UsageStatsManager
        val ev = usm.queryEvents(from, now)
        val e = UsageEvents.Event()
        var openPkg: String? = null; var openStart = 0L
        val out = mutableListOf<JSONObject>()
        fun close(at: Long) {
            val p = openPkg ?: return
            if (at - openStart >= 5_000 && p != ctx.packageName && !p.contains("launcher") && p != "com.android.systemui") {
                out.add(JSONObject().put("app", label(ctx, p)).put("title", "").put("detail", p).put("kind", "app")
                    .put("start", openStart / 1000.0).put("end", at / 1000.0))
            }
            openPkg = null
        }
        while (ev.hasNextEvent()) {
            ev.getNextEvent(e)
            when (e.eventType) {
                UsageEvents.Event.ACTIVITY_RESUMED -> { if (openPkg != e.packageName) { close(e.timeStamp); openPkg = e.packageName; openStart = e.timeStamp } }
                UsageEvents.Event.ACTIVITY_PAUSED -> if (e.packageName == openPkg) close(e.timeStamp)
                UsageEvents.Event.SCREEN_NON_INTERACTIVE, UsageEvents.Event.KEYGUARD_SHOWN -> close(e.timeStamp)
            }
        }
        append(ctx, out)
        // an app still in front stays open: read again from its start next time
        prefs.edit().putLong("usage_from", if (openPkg != null) openStart else now).apply()
    }

    /** Upload the queue (app spans + media spans). */
    fun send(ctx: Context) {
        val f = queueFile(ctx)
        val arr = try { JSONArray(f.readText()) } catch (e: Exception) { return }
        if (arr.length() == 0) return
        val batch = JSONArray(); for (i in 0 until minOf(500, arr.length())) batch.put(arr.get(i))
        if (Api(ctx).postActivity(batch)) {
            val rest = JSONArray(); for (i in batch.length() until arr.length()) rest.put(arr.get(i))
            synchronized(this) { f.writeText(rest.toString()) }
        }
    }
}
