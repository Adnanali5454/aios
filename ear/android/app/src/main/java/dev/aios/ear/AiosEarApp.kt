package dev.aios.ear

import android.app.Application
import androidx.work.Configuration
import androidx.work.WorkManager

class AiosEarApp : Application() {
    override fun onCreate() {
        super.onCreate()
        WorkManager.initialize(this, Configuration.Builder().setMinimumLoggingLevel(android.util.Log.INFO).build())
        Notifier.createChannels(this)
        Workers.schedulePeriodic(this)
    }
}
