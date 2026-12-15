package dev.aios.ear

import android.content.Context
import android.net.Uri
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import java.io.File
import java.util.concurrent.TimeUnit

object Workers {
    private val net = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

    /** force=true replaces a job that is sitting in retry back-off (after a network drop the exponential back-off
     *  reached tens of minutes and KEEP made every later "upload now" a no-op — 16 chunks waited over an hour). */
    fun uploadNow(ctx: Context, force: Boolean = false) {
        WorkManager.getInstance(ctx).enqueueUniqueWork("upload", if (force) ExistingWorkPolicy.REPLACE else ExistingWorkPolicy.KEEP,
            OneTimeWorkRequestBuilder<UploadWorker>().setConstraints(net)
                .setBackoffCriteria(BackoffPolicy.LINEAR, 30, TimeUnit.SECONDS).build())
    }

    fun schedulePeriodic(ctx: Context) {
        val wm = WorkManager.getInstance(ctx)
        // Safety nets: survive reboots (WorkManager persists), catch anything the live service missed.
        wm.enqueueUniquePeriodicWork("upload-periodic", ExistingPeriodicWorkPolicy.KEEP,
            PeriodicWorkRequestBuilder<UploadWorker>(15, TimeUnit.MINUTES).setConstraints(net).build())
        wm.enqueueUniquePeriodicWork("watchdog", ExistingPeriodicWorkPolicy.KEEP,
            PeriodicWorkRequestBuilder<WatchdogWorker>(15, TimeUnit.MINUTES).build())
        wm.enqueueUniquePeriodicWork("call-rescan", ExistingPeriodicWorkPolicy.KEEP,
            PeriodicWorkRequestBuilder<RescanWorker>(15, TimeUnit.MINUTES).build())
    }
}

/** Drains the queue: calls first. Deletes the local copy only after `202 {sha256_ok:true}`. */
class UploadWorker(ctx: Context, p: WorkerParameters) : CoroutineWorker(ctx, p) {
    override suspend fun doWork(): Result {
        val prefs = Prefs(applicationContext)
        if (!prefs.configured) {      // never silent: an unpaired app would otherwise just sit on its queue
            prefs.error("Not paired with the Mac — scan the pairing QR (ear-admin pair phone --telegram)")
            Notifier.alert(applicationContext, Notifier.ID_ERROR, "AIOS Ear is not paired",
                "Nothing can upload yet. Open the pairing QR from Telegram and scan it, or paste the token in Server & device.")
            return Result.success()
        }
        val api = Api(applicationContext)
        val db = QueueDb.get(applicationContext)
        api.sendGaps()
        var retry = false
        for (c in db.pending()) {
            if (isStopped) return Result.retry()
            val f = File(c.path)
            if (!f.exists() && c.contentUri == null) { db.markFailed(c.id, "file vanished before upload"); prefs.error("chunk file vanished: ${c.filename}"); continue }
            val open = {
                if (c.encrypted) Crypto.decryptingStream(f)
                else if (f.canRead()) f.inputStream()
                else applicationContext.contentResolver.openInputStream(Uri.parse(c.contentUri))!!
            }
            when (val r = api.upload(c, open)) {
                is UploadResult.Ok -> {
                    db.markUploaded(c.id, r.id)
                    prefs.lastUploadAt = System.currentTimeMillis()
                    prefs.lastError = ""; prefs.lastErrorAt = 0     // don't keep reporting a problem that's fixed
                    deleteLocal(c)
                }
                is UploadResult.Retry -> { db.markAttempt(c.id, r.why); prefs.error(r.why); retry = true; break }
                is UploadResult.Fatal -> {
                    db.markAttempt(c.id, r.why); prefs.error(r.why)
                    Notifier.alert(applicationContext, Notifier.ID_ERROR, "AIOS Ear upload blocked", r.why)
                    return Result.failure()
                }
                is UploadResult.Corrupt -> {
                    db.markAttempt(c.id, r.why); prefs.error("${c.filename}: ${r.why}")
                    if (c.attempts >= 4) {
                        db.markFailed(c.id, r.why)
                        Notifier.alert(applicationContext, Notifier.ID_ERROR, "Chunk failed integrity check",
                            "${c.filename} kept on the phone (encrypted). ${r.why}")
                    }
                }
            }
        }
        api.sendGaps()
        return if (retry) Result.retry() else Result.success()
    }

    private fun deleteLocal(c: Chunk) {
        if (c.source == "call") CallRecordingIngester.deleteOriginal(applicationContext, c)
        else File(c.path).delete()
    }
}

/** F2 on the phone side: if capture should be on but the service isn't beating, nag. Also heartbeats "stopped". */
class WatchdogWorker(ctx: Context, p: WorkerParameters) : CoroutineWorker(ctx, p) {
    override suspend fun doWork(): Result {
        val prefs = Prefs(applicationContext)
        val alive = AmbientCaptureService.running && System.currentTimeMillis() - prefs.serviceBeatAt < 10 * 60_000
        if (prefs.wantCapture && !alive) {
            Notifier.tapToResume(applicationContext, "Listening isn't running. Tap to resume.")
            Api(applicationContext).heartbeat("stopped")
        }
        if (!prefs.wantCapture) Api(applicationContext).heartbeat("paused")
        return Result.success()
    }
}

class RescanWorker(ctx: Context, p: WorkerParameters) : CoroutineWorker(ctx, p) {
    override suspend fun doWork(): Result {
        CallRecordingIngester.scan(applicationContext)
        return Result.success()
    }
}
