package dev.aios.ear

import android.content.Context
import android.content.SharedPreferences
import android.util.Base64

/** Settings. The bearer token is stored encrypted with the Android Keystore key (F9). */
class Prefs(ctx: Context) {
    private val sp: SharedPreferences = ctx.getSharedPreferences("aios_ear", Context.MODE_PRIVATE)

    var baseUrl: String
        get() = sp.getString("base_url", BuildConfig.DEFAULT_BASE_URL)!!
        set(v) = sp.edit().putString("base_url", v.trimEnd('/')).apply()
    var fallbackUrl: String
        get() = sp.getString("fallback_url", BuildConfig.DEFAULT_FALLBACK_URL)!!
        set(v) = sp.edit().putString("fallback_url", v.trimEnd('/')).apply()
    var deviceId: String
        get() = sp.getString("device_id", "phone")!!
        set(v) = sp.edit().putString("device_id", v.trim()).apply()

    var token: String
        get() = sp.getString("token_enc", null)?.let {
            runCatching { String(Crypto.decryptBytes(Base64.decode(it, Base64.NO_WRAP))) }.getOrDefault("")
        } ?: ""
        set(v) = sp.edit().putString("token_enc",
            Base64.encodeToString(Crypto.encryptBytes(v.trim().toByteArray()), Base64.NO_WRAP)).apply()

    /** The user wants capture on. Survives reboots; used to decide whether to nag with "Tap to resume". */
    var wantCapture: Boolean
        get() = sp.getBoolean("want_capture", false)
        set(v) = sp.edit().putBoolean("want_capture", v).apply()

    /** Private mode (F18): epoch ms when capture auto-resumes; 0 = off. */
    var privateUntil: Long
        get() = sp.getLong("private_until", 0)
        set(v) = sp.edit().putLong("private_until", v).apply()
    var privateStartedAt: Long
        get() = sp.getLong("private_started", 0)
        set(v) = sp.edit().putLong("private_started", v).apply()
    var privateDefaultMin: Int
        get() = sp.getInt("private_default_min", 60)
        set(v) = sp.edit().putInt("private_default_min", v).apply()

    var lastUploadAt: Long
        get() = sp.getLong("last_upload", 0)
        set(v) = sp.edit().putLong("last_upload", v).apply()
    var lastError: String
        get() = sp.getString("last_error", "")!!
        set(v) = sp.edit().putString("last_error", v.take(300)).apply()
    var lastErrorAt: Long
        get() = sp.getLong("last_error_at", 0)
        set(v) = sp.edit().putLong("last_error_at", v).apply()
    var serviceBeatAt: Long
        get() = sp.getLong("service_beat", 0)
        set(v) = sp.edit().putLong("service_beat", v).apply()

    /** Call-recording scan watermark (MediaStore DATE_ADDED, seconds) and call-log watermark (ms). */
    var callScanWatermark: Long
        get() = sp.getLong("call_scan_wm", System.currentTimeMillis() / 1000 - 86400)
        set(v) = sp.edit().putLong("call_scan_wm", v).apply()
    var callLogWatermark: Long
        get() = sp.getLong("call_log_wm", System.currentTimeMillis() - 86400_000)
        set(v) = sp.edit().putLong("call_log_wm", v).apply()

    var appLock: Boolean
        get() = sp.getBoolean("app_lock", true)
        set(v) = sp.edit().putBoolean("app_lock", v).apply()

    fun isPrivate(now: Long = System.currentTimeMillis()) = privateUntil > now

    fun error(msg: String) {
        lastError = msg
        lastErrorAt = System.currentTimeMillis()
    }

    val configured get() = token.isNotBlank() && baseUrl.isNotBlank()
}
