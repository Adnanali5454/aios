package dev.aios.ear

import android.content.ComponentName
import android.content.Context
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService

/**
 * Quick Settings "Private mode" (brief §4.1, F18): instantly pauses capture; the pause window is
 * logged as a gap; capture auto-resumes after the chosen duration (default 60 min) with a notification.
 */
class PrivateModeTile : TileService() {
    companion object {
        fun refresh(ctx: Context) = TileService.requestListeningState(ctx, ComponentName(ctx, PrivateModeTile::class.java))

        fun enable(ctx: Context, minutes: Int) {
            val p = Prefs(ctx)
            p.privateStartedAt = System.currentTimeMillis()
            p.privateUntil = System.currentTimeMillis() + minutes * 60_000L
            refresh(ctx)
        }

        fun disable(ctx: Context) {
            Prefs(ctx).privateUntil = 0
            refresh(ctx)
        }
    }

    override fun onStartListening() {
        val p = Prefs(this)
        qsTile?.apply {
            state = if (p.isPrivate()) Tile.STATE_ACTIVE else Tile.STATE_INACTIVE
            subtitle = if (p.isPrivate()) "until " + java.text.SimpleDateFormat("HH:mm").format(p.privateUntil)
                       else "${p.privateDefaultMin} min"
            updateTile()
        }
    }

    override fun onClick() {
        val p = Prefs(this)
        if (p.isPrivate()) disable(this) else enable(this, p.privateDefaultMin)
        onStartListening()
    }
}
