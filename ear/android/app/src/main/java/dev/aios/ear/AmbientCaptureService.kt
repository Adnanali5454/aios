package dev.aios.ear

import android.app.ForegroundServiceStartNotAllowedException
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.database.ContentObserver
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioRecordingConfiguration
import android.media.MediaRecorder
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.provider.MediaStore
import android.telephony.TelephonyCallback
import android.telephony.TelephonyManager
import android.util.Log
import com.konovalov.vad.silero.Vad
import com.konovalov.vad.silero.VadSilero
import com.konovalov.vad.silero.config.FrameSize
import com.konovalov.vad.silero.config.Mode
import com.konovalov.vad.silero.config.SampleRate
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.io.File

/**
 * Always-on ambient capture (brief §4.1, §4.2, F1, F2, F18).
 *
 * AudioRecord 16 kHz mono PCM16 -> Silero VAD (512-sample frames) -> speech-only chunks with ~1 s padding
 * -> AAC-LC -> AES-GCM on disk. A chunk closes at 5 min of audio or 30 s of silence.
 * Capture pauses (and a gap is logged) for: phone calls, internet calls, private mode, and whenever
 * Android's concurrent-capture policy silences us (isClientSilenced).
 */
class AmbientCaptureService : Service() {

    companion object {
        private const val TAG = "AiosEar"
        const val ACTION_STOP = "stop"
        private const val FRAME = 512                 // 32 ms @ 16 kHz
        private const val FRAME_MS = 32L
        private const val PAD_FRAMES = 31             // ~1 s padding before/after speech
        private const val MAX_SILENCE_MS = 30_000L
        private const val MAX_CHUNK_SAMPLES = 5L * 60 * AacChunkWriter.SAMPLE_RATE
        private const val HEARTBEAT_MS = 5 * 60_000L
        private const val SERVER_DOWN_WARN_MIN = 30L

        @Volatile var running = false; private set

        /** Must be called while the app is in the foreground (Android 14+ FGS microphone rule). */
        fun start(ctx: Context) {
            Prefs(ctx).wantCapture = true
            ctx.startForegroundService(Intent(ctx, AmbientCaptureService::class.java))
        }

        fun stop(ctx: Context) {
            Prefs(ctx).wantCapture = false
            ctx.startService(Intent(ctx, AmbientCaptureService::class.java).setAction(ACTION_STOP))
        }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private lateinit var prefs: Prefs
    private lateinit var db: QueueDb
    private lateinit var am: AudioManager
    private lateinit var tm: TelephonyManager
    private var wakeLock: PowerManager.WakeLock? = null
    @Volatile private var stopRequested = false
    @Volatile private var inCall = false
    @Volatile private var silenced = false
    private var recorder: AudioRecord? = null
    private var vad: VadSilero? = null
    private var captureThread: Thread? = null

    // DEBUG builds only: feed a 16 kHz mono WAV through the exact same VAD/chunk/encrypt/upload path (emulator has no mic)
    private val inject = java.util.concurrent.ConcurrentLinkedQueue<ShortArray>()
    private var injectClock = 0L
    private val injectReceiver = object : android.content.BroadcastReceiver() {
        override fun onReceive(c: Context, i: Intent) {
            val f = File(getExternalFilesDir(null), i.getStringExtra("file") ?: "inject.wav")
            val bytes = f.readBytes()
            val pcm = java.nio.ByteBuffer.wrap(bytes, 44, bytes.size - 44).order(java.nio.ByteOrder.LITTLE_ENDIAN).asShortBuffer()
            val all = ShortArray(pcm.remaining()).also { pcm.get(it) }
            injectClock = System.currentTimeMillis()
            for (o in all.indices step FRAME) inject.add(all.copyOfRange(o, minOf(o + FRAME, all.size)).copyOf(FRAME))
            repeat((MAX_SILENCE_MS / FRAME_MS + 5).toInt()) { inject.add(ShortArray(FRAME)) }   // trailing silence closes the chunk
            Log.i(TAG, "injected ${all.size} samples from ${f.name}")
        }
    }

    // gap tracking
    private var gapReason: String? = null
    private var gapStart = 0L

    // chunker
    private val preroll = ArrayDeque<ShortArray>()
    private var writer: AacChunkWriter? = null
    private var chunkStartMs = 0L
    private var lastSpeechMs = 0L
    private var framesSinceSpeech = 0
    private var mediaPlaying = false
    private var lastMediaCheck = 0L
    private var chunkSpeechMs = 0L

    private val callCallback = object : TelephonyCallback(), TelephonyCallback.CallStateListener {
        override fun onCallStateChanged(state: Int) {
            val was = inCall
            inCall = state == TelephonyManager.CALL_STATE_OFFHOOK
            if (was && state == TelephonyManager.CALL_STATE_IDLE) {
                // Samsung writes the recording just after hang-up: look now, and again shortly after.
                scope.launch { for (d in listOf(5_000L, 20_000L, 65_000L, 110_000L)) { delay(d); CallRecordingIngester.scan(applicationContext) }; Workers.uploadNow(applicationContext) }
            }
        }
    }

    private val recCallback = object : AudioManager.AudioRecordingCallback() {
        override fun onRecordingConfigChanged(configs: MutableList<AudioRecordingConfiguration>) {
            val sid = recorder?.audioSessionId ?: return
            silenced = configs.firstOrNull { it.clientAudioSessionId == sid }?.isClientSilenced ?: false
        }
    }

    private val mediaObserver = object : ContentObserver(Handler(Looper.getMainLooper())) {
        private var pending = false
        override fun onChange(selfChange: Boolean) {
            if (pending) return
            pending = true
            scope.launch { delay(8_000); pending = false; CallRecordingIngester.scan(applicationContext) }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        prefs = Prefs(this)
        db = QueueDb.get(this)
        am = getSystemService(AudioManager::class.java)
        tm = getSystemService(TelephonyManager::class.java)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopRequested = true
            stopSelf()
            return START_NOT_STICKY
        }
        try {
            startForeground(Notifier.ID_SERVICE, Notifier.service(this, "Starting…"),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } catch (e: ForegroundServiceStartNotAllowedException) {
            Notifier.tapToResume(this, "Android blocked starting the microphone from the background.")
            stopSelf(); return START_NOT_STICKY
        } catch (e: SecurityException) {
            prefs.error("mic permission missing: ${e.message}")
            Notifier.alert(this, Notifier.ID_ERROR, "Microphone permission needed", "Open AIOS Ear and grant Microphone.")
            stopSelf(); return START_NOT_STICKY
        }
        if (running) return START_STICKY
        running = true
        stopRequested = false
        Notifier.cancelResume(this)
        wakeLock = getSystemService(PowerManager::class.java)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "aiosear:capture").apply { setReferenceCounted(false); acquire() }
        runCatching { tm.registerTelephonyCallback(mainExecutor, callCallback) }
            .onFailure { prefs.error("phone-state permission missing; calls won't pause capture") }
        am.registerAudioRecordingCallback(recCallback, Handler(Looper.getMainLooper()))
        contentResolver.registerContentObserver(MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, true, mediaObserver)
        if (BuildConfig.DEBUG) registerReceiver(injectReceiver, android.content.IntentFilter("dev.aios.ear.DEBUG_INJECT"), RECEIVER_EXPORTED)
        captureThread = Thread({ captureLoop() }, "aios-ear-capture").apply { priority = Thread.MAX_PRIORITY; start() }
        scope.launch { heartbeatLoop() }
        scope.launch { phoneActivityLoop() }
        scope.launch { CallRecordingIngester.scan(applicationContext) }
        return START_STICKY
    }

    // ---------------------------------------------------------------- capture loop (dedicated thread)
    private fun captureLoop() {
        val frame = ShortArray(FRAME)
        var lastUi = 0L
        try {
            vad = Vad.builder().setContext(applicationContext).setSampleRate(SampleRate.SAMPLE_RATE_16K)
                .setFrameSize(FrameSize.FRAME_SIZE_512).setMode(Mode.NORMAL)
                .setSilenceDurationMs(300).setSpeechDurationMs(50).build()
            while (!stopRequested) {
                val now = System.currentTimeMillis()
                if (now - lastUi > 60_000) { lastUi = now; prefs.serviceBeatAt = now; refreshNotification() }
                val pause = pauseReason(now)
                if (pause != null) {
                    closeChunk("pause:$pause")
                    releaseRecorder()
                    setGap(pause, now)
                    CaptureState.state.value = pause
                    Thread.sleep(1_000)
                    continue
                }
                val inj = if (BuildConfig.DEBUG) inject.poll() else null
                if (inj != null) {
                    injectClock += FRAME_MS
                    setGap(null, now); CaptureState.state.value = "capturing"
                    val sp = runCatching { vad!!.isSpeech(inj) }.getOrDefault(false)
                    CaptureState.inSpeech.value = sp
                    onFrame(inj, sp, injectClock)
                    continue
                }
                if (recorder == null && !startRecorder()) { Thread.sleep(5_000); continue }
                val n = recorder!!.read(frame, 0, FRAME, AudioRecord.READ_BLOCKING)
                if (n <= 0) { prefs.error("AudioRecord.read=$n"); releaseRecorder(); Thread.sleep(1_000); continue }
                if (silenced) {                              // F1: another app owns the mic; we'd record zeros
                    setGap("silenced", now)
                    CaptureState.state.value = "silenced"
                    onFrame(frame.copyOf(), false, now)      // lets an open chunk time out normally
                    continue
                }
                setGap(null, now)
                CaptureState.state.value = "capturing"
                val speech = runCatching { vad!!.isSpeech(frame) }.getOrDefault(false)
                CaptureState.inSpeech.value = speech
                onFrame(frame.copyOf(), speech, now)
            }
        } catch (t: Throwable) {
            Log.e(TAG, "capture loop crashed", t)
            prefs.error("capture crashed: ${t.javaClass.simpleName}: ${t.message}")
        } finally {
            closeChunk("stop")
            releaseRecorder()
            setGap(if (stopRequested) "stopped" else "service_dead", System.currentTimeMillis())
            flushGap(System.currentTimeMillis())
            runCatching { vad?.close() }
            if (!stopRequested) {
                Notifier.tapToResume(this, "Listening stopped: ${prefs.lastError.ifBlank { "unknown error" }}")
                Handler(Looper.getMainLooper()).post { stopSelf() }
            }
        }
    }

    private fun pauseReason(now: Long): String? {
        if (prefs.isPrivate(now)) return "private"
        if (prefs.privateUntil != 0L) endPrivate()
        if (inCall || am.mode == AudioManager.MODE_IN_CALL) return "in_call"
        if (am.mode == AudioManager.MODE_IN_COMMUNICATION) return "internet_call"   // WhatsApp/Meet: logged gap until Stage 5
        return null
    }

    private fun endPrivate() {
        prefs.privateUntil = 0
        Notifier.alert(this, Notifier.ID_PRIVATE, "Private mode ended", "AIOS Ear is listening again.")
        PrivateModeTile.refresh(this)
    }

    private fun startRecorder(): Boolean = try {
        val min = AudioRecord.getMinBufferSize(AacChunkWriter.SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val r = AudioRecord.Builder()
            .setAudioSource(MediaRecorder.AudioSource.MIC)
            .setAudioFormat(AudioFormat.Builder().setSampleRate(AacChunkWriter.SAMPLE_RATE)
                .setChannelMask(AudioFormat.CHANNEL_IN_MONO).setEncoding(AudioFormat.ENCODING_PCM_16BIT).build())
            .setBufferSizeInBytes(maxOf(min * 4, AacChunkWriter.SAMPLE_RATE * 2))
            .setPrivacySensitive(false)          // must stay shareable (brief §10): never privacy-sensitive
            .build()
        if (r.state != AudioRecord.STATE_INITIALIZED) { r.release(); throw IllegalStateException("AudioRecord not initialised") }
        r.startRecording()
        recorder = r
        silenced = false
        true
    } catch (e: SecurityException) {
        prefs.error("microphone permission denied"); false
    } catch (e: Exception) {
        prefs.error("mic start failed: ${e.message}"); false
    }

    private fun releaseRecorder() {
        recorder?.let { runCatching { it.stop() }; it.release() }
        recorder = null
    }

    // ---------------------------------------------------------------- chunker
    private fun onFrame(f: ShortArray, speech: Boolean, now: Long) {
        if (speech) {
            if (writer == null) openChunk(now)
            else if (framesSinceSpeech > PAD_FRAMES) preroll.forEach { writer!!.write(it) }   // 1 s pre-pad for resumed speech
            preroll.clear()
            writer!!.write(f)
            lastSpeechMs = now
            framesSinceSpeech = 0
            chunkSpeechMs += FRAME_MS
        } else {
            val w = writer
            if (w != null) {
                framesSinceSpeech++
                if (framesSinceSpeech <= PAD_FRAMES) w.write(f) else pushPreroll(f)
                if (now - lastSpeechMs >= MAX_SILENCE_MS) closeChunk("silence")
            } else pushPreroll(f)
        }
        writer?.let {
            if (now - lastMediaCheck > 1_000) { lastMediaCheck = now; if (am.isMusicActive) mediaPlaying = true }
            if (it.samplesIn >= MAX_CHUNK_SAMPLES) closeChunk("max_length")
        }
    }

    private fun pushPreroll(f: ShortArray) {
        preroll.addLast(f)
        while (preroll.size > PAD_FRAMES) preroll.removeFirst()
    }

    private fun openChunk(now: Long) {
        val dir = File(filesDir, "chunks").apply { mkdirs() }
        writer = AacChunkWriter(File(dir, "amb-$now.aac.enc"))
        chunkStartMs = now - preroll.size * FRAME_MS
        preroll.forEach { writer!!.write(it) }
        mediaPlaying = am.isMusicActive
        chunkSpeechMs = 0
        framesSinceSpeech = 0
    }

    private fun closeChunk(why: String) {
        val w = writer ?: return
        writer = null
        try {
            val sha = w.close()
            val end = minOf(System.currentTimeMillis(), lastSpeechMs + 1_000)
            val durMs = w.samplesIn * 1000 / AacChunkWriter.SAMPLE_RATE
            if (durMs < 1_500 || chunkSpeechMs < 800) { w.file.delete(); return }   // VAD blip / noise, not a conversation
            db.insertChunk(Chunk(0, w.file.absolutePath, true, null, sha, "ambient",
                CaptureState.iso(chunkStartMs), CaptureState.iso(maxOf(end, chunkStartMs + durMs)), null, null, null,
                mediaPlaying, w.file.length() - 28, "pending", 0, 0, w.file.name.removeSuffix(".enc"),
                """{"close_reason":"$why","speech_ms":$chunkSpeechMs,"app":"${BuildConfig.VERSION_NAME}"}"""))
            db.addSpeech(CaptureState.today(), durMs, 1)
            CaptureState.lastChunkAt.value = System.currentTimeMillis()
            Workers.uploadNow(this)
        } catch (e: Exception) {
            prefs.error("chunk close failed: ${e.message}")
            w.abort()
        }
        preroll.clear()
    }

    // ---------------------------------------------------------------- gaps
    private fun setGap(reason: String?, now: Long) {
        if (reason == gapReason) return
        flushGap(now)
        gapReason = reason
        gapStart = now
    }

    private fun flushGap(now: Long) {
        val r = gapReason ?: return
        if (now - gapStart >= 2_000) db.addGap(CaptureState.iso(gapStart), CaptureState.iso(now), r)
        gapReason = null
    }

    // ---------------------------------------------------------------- heartbeat (F2)
    /** Rewind phone lane: what's playing every 30 s; app usage + upload every 5 min. */
    private suspend fun phoneActivityLoop() {
        var n = 0
        while (scope.isActive && !stopRequested) {
            runCatching { PhoneActivity.sampleMedia(applicationContext) }
            if (n % 10 == 0) runCatching { PhoneActivity.collectUsage(applicationContext); PhoneActivity.send(applicationContext) }
            n++
            delay(30_000)
        }
    }

    private suspend fun heartbeatLoop() {
        delay(5_000)   // let the capture loop publish its real state first
        var failingSince = 0L
        var warned = false
        while (scope.isActive && !stopRequested) {
            val ok = Api(applicationContext).heartbeat(CaptureState.state.value)
            // no silent failures: if the home server Mac stays unreachable (power cut, crash, Tailscale off), say so on the phone
            if (prefs.configured && !ok) {
                if (failingSince == 0L) failingSince = System.currentTimeMillis()
                val mins = (System.currentTimeMillis() - failingSince) / 60_000
                if (mins >= SERVER_DOWN_WARN_MIN) {
                    Notifier.alert(this, Notifier.ID_SERVER_DOWN, "home server Mac unreachable for $mins min",
                        "Recordings are safe on the phone and will sync when it's back. If the power went out, check the home server Mac is on; also check Tailscale.")
                    warned = true
                }
            } else if (ok) {
                if (warned) Notifier.cancel(this, Notifier.ID_SERVER_DOWN)
                failingSince = 0L; warned = false
            }
            // the Mac just answered: if chunks are waiting and nothing uploaded recently, start uploading NOW
            // instead of waiting out a retry back-off from an earlier network drop
            val waiting = db.queueStats().first
            val stale = System.currentTimeMillis() - prefs.lastUploadAt > 3 * 60_000L
            Workers.uploadNow(applicationContext, force = ok && waiting > 0 && stale)
            delay(HEARTBEAT_MS)
        }
    }

    private fun refreshNotification() {
        val (depth, bytes, _) = db.queueStats()
        val mins = db.minutesToday(CaptureState.today())
        val st = when (val s = CaptureState.state.value) {
            "capturing" -> "Listening"
            "private" -> "Private mode until " + java.text.SimpleDateFormat("HH:mm").format(prefs.privateUntil)
            "in_call" -> "Paused for call"
            "internet_call" -> "Paused: internet call (gap logged)"
            "silenced" -> "Mic in use by another app (gap logged)"
            else -> s
        }
        Notifier.updateService(this, "$st · ${"%.0f".format(mins)} min today · queue $depth (${bytes / 1_000_000} MB)")
        if (bytes > 2_000_000_000L) Notifier.alert(this, Notifier.ID_QUEUE, "Upload queue over 2 GB",
            "AIOS Ear can't reach the home server Mac. Check Tailscale. Data is kept.")
    }

    override fun onDestroy() {
        running = false
        val intended = prefs.wantCapture     // true => we were killed, not stopped by the user
        stopRequested = true
        captureThread?.let { if (it.isAlive) it.join(3_000) }
        runCatching { tm.unregisterTelephonyCallback(callCallback) }
        runCatching { am.unregisterAudioRecordingCallback(recCallback) }
        runCatching { contentResolver.unregisterContentObserver(mediaObserver) }
        if (BuildConfig.DEBUG) runCatching { unregisterReceiver(injectReceiver) }
        wakeLock?.let { if (it.isHeld) it.release() }
        CaptureState.state.value = "stopped"
        // best-effort final heartbeat so the Mac knows immediately
        Thread { runCatching { Api(applicationContext).heartbeat("stopped") } }.start()
        if (intended) Notifier.tapToResume(this, "The listening service was stopped by the system.")
        scope.cancel()
        super.onDestroy()
    }
}
