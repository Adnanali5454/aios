package dev.aios.ear

import kotlinx.coroutines.flow.MutableStateFlow
import java.time.LocalDate
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter

/** Live state shared between the service, workers, tile and UI. */
object CaptureState {
    /** capturing | silenced | paused | private | in_call | internet_call | stopped */
    val state = MutableStateFlow("stopped")
    val inSpeech = MutableStateFlow(false)
    val lastChunkAt = MutableStateFlow(0L)

    fun isoNow(): String = ZonedDateTime.now().format(DateTimeFormatter.ISO_OFFSET_DATE_TIME)
    fun iso(epochMs: Long): String = ZonedDateTime.ofInstant(java.time.Instant.ofEpochMilli(epochMs), java.time.ZoneId.systemDefault())
        .format(DateTimeFormatter.ISO_OFFSET_DATE_TIME)
    fun today(): String = LocalDate.now().toString()
}
