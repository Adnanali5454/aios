package dev.aios.ear

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * Android 14+ forbids starting a microphone foreground service from BOOT_COMPLETED (brief §10),
 * so after a reboot or an app update we only post "Tap to resume listening".
 */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        when (intent.action) {
            Intent.ACTION_LOCKED_BOOT_COMPLETED -> return        // before first unlock: nothing we can do (accepted gap)
            Intent.ACTION_BOOT_COMPLETED -> Notifier.tapToResume(ctx, "Phone restarted. Tap to resume capture.")
            Intent.ACTION_MY_PACKAGE_REPLACED -> Notifier.tapToResume(ctx, "AIOS Ear was updated. Tap to resume capture.")
        }
        Workers.schedulePeriodic(ctx)
        Workers.uploadNow(ctx)
    }
}
