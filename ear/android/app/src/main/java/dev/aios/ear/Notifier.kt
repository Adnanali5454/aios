package dev.aios.ear

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent

object Notifier {
    const val CH_CAPTURE = "capture"      // permanent foreground-service notification
    const val CH_ACTION = "action"        // "tap to resume", errors — high importance
    const val ID_SERVICE = 1
    const val ID_RESUME = 2
    const val ID_ERROR = 3
    const val ID_PRIVATE = 4
    const val ID_QUEUE = 5
    const val ID_SERVER_DOWN = 6

    fun createChannels(ctx: Context) {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CH_CAPTURE, "Capture status", NotificationManager.IMPORTANCE_LOW)
            .apply { setShowBadge(false) })
        nm.createNotificationChannel(NotificationChannel(CH_ACTION, "Needs attention", NotificationManager.IMPORTANCE_HIGH))
    }

    fun openApp(ctx: Context, resume: Boolean = false): PendingIntent =
        PendingIntent.getActivity(ctx, if (resume) 1 else 0,
            Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                .putExtra(MainActivity.EXTRA_RESUME, resume),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)

    fun service(ctx: Context, text: String): Notification =
        Notification.Builder(ctx, CH_CAPTURE)
            .setSmallIcon(R.drawable.ic_ear)
            .setContentTitle("AIOS Ear")
            .setContentText(text)
            .setOngoing(true)
            .setContentIntent(openApp(ctx))
            .build()

    fun updateService(ctx: Context, text: String) =
        ctx.getSystemService(NotificationManager::class.java).notify(ID_SERVICE, service(ctx, text))

    /** Android 14+ cannot start a microphone FGS from the background: the user must tap (brief §10). */
    fun tapToResume(ctx: Context, why: String) {
        if (!Prefs(ctx).wantCapture) return
        ctx.getSystemService(NotificationManager::class.java).notify(ID_RESUME,
            Notification.Builder(ctx, CH_ACTION)
                .setSmallIcon(R.drawable.ic_ear)
                .setContentTitle("Tap to resume listening")
                .setContentText(why)
                .setContentIntent(openApp(ctx, resume = true))
                .setAutoCancel(true)
                .build())
    }

    fun cancel(ctx: Context, id: Int) = ctx.getSystemService(NotificationManager::class.java).cancel(id)
    fun cancelResume(ctx: Context) = ctx.getSystemService(NotificationManager::class.java).cancel(ID_RESUME)

    fun alert(ctx: Context, id: Int, title: String, text: String) =
        ctx.getSystemService(NotificationManager::class.java).notify(id,
            Notification.Builder(ctx, CH_ACTION)
                .setSmallIcon(R.drawable.ic_ear)
                .setContentTitle(title)
                .setContentText(text)
                .setStyle(Notification.BigTextStyle().bigText(text))
                .setContentIntent(openApp(ctx))
                .setAutoCancel(true)
                .build())
}
