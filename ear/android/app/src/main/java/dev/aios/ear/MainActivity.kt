package dev.aios.ear

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.os.Environment
import android.os.PowerManager
import android.provider.Settings
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricPrompt
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.fragment.app.FragmentActivity
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.text.SimpleDateFormat
import java.util.Date

class MainActivity : FragmentActivity() {
    companion object { const val EXTRA_RESUME = "resume" }

    private val unlocked = mutableStateOf(false)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        handleIntent(intent)
        setContent {
            MaterialTheme(colorScheme = darkColorScheme(primary = Gold, background = Navy, surface = Panel)) {
                Surface(Modifier.fillMaxSize(), color = Navy) {
                    if (unlocked.value) Screen(this) else Locked { authenticate() }
                }
            }
        }
        authenticate()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIntent(intent)
    }

    private fun handleIntent(i: Intent?) {
        val data = i?.data
        if (data?.scheme == "aiosear" && data.host == "setup") {
            val p = Prefs(this)
            data.getQueryParameter("base")?.let { p.baseUrl = it }
            data.getQueryParameter("fallback")?.let { p.fallbackUrl = it }
            data.getQueryParameter("device")?.let { p.deviceId = it }
            data.getQueryParameter("token")?.let { p.token = it }
            Toast.makeText(this, "Paired as ${p.deviceId}", Toast.LENGTH_LONG).show()
        }
        // "Tap to resume": we are in the foreground right now, so starting the mic service is allowed.
        if (i?.getBooleanExtra(EXTRA_RESUME, false) == true && hasMic()) AmbientCaptureService.start(this)
    }

    private fun hasMic() = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

    /** F9: biometric app lock before showing status/settings. */
    private fun authenticate() {
        val bm = BiometricManager.from(this)
        val auth = BiometricManager.Authenticators.BIOMETRIC_STRONG or BiometricManager.Authenticators.DEVICE_CREDENTIAL
        if (!Prefs(this).appLock || bm.canAuthenticate(auth) != BiometricManager.BIOMETRIC_SUCCESS) { unlocked.value = true; return }
        BiometricPrompt(this, ContextCompat.getMainExecutor(this), object : BiometricPrompt.AuthenticationCallback() {
            override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) { unlocked.value = true }
        }).authenticate(BiometricPrompt.PromptInfo.Builder().setTitle("AIOS Ear").setAllowedAuthenticators(auth).build())
    }
}

private val Gold = Color(0xFFD8B25A)
private val Navy = Color(0xFF0A101E)
private val Panel = Color(0xFF121A2B)
private val Mut = Color(0xFF8D99B3)
private val Bad = Color(0xFFE06C6C)
private val Ok = Color(0xFF6CCB8B)

@Composable
private fun Locked(onRetry: () -> Unit) {
    Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.CenterHorizontally) {
        Text("AIOS Ear is locked", color = Color.White, fontSize = 20.sp)
        Spacer(Modifier.height(16.dp))
        Button(onClick = onRetry) { Text("Unlock") }
    }
}

@Composable
private fun Card(title: String, content: @Composable ColumnScope.() -> Unit) {
    Surface(color = Panel, shape = MaterialTheme.shapes.medium, modifier = Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
        Column(Modifier.padding(14.dp)) {
            Text(title.uppercase(), color = Mut, fontSize = 11.sp, fontFamily = FontFamily.Monospace, letterSpacing = 1.sp)
            Spacer(Modifier.height(8.dp))
            content()
        }
    }
}

@Composable
private fun Row2(k: String, v: String, color: Color = Color.White) {
    Row(Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
        Text(k, color = Mut, modifier = Modifier.weight(1f), fontSize = 14.sp)
        Text(v, color = color, fontSize = 14.sp, fontFamily = FontFamily.Monospace)
    }
}

private fun perm(ctx: Context, p: String) = ContextCompat.checkSelfPermission(ctx, p) == PackageManager.PERMISSION_GRANTED

@Composable
private fun Screen(act: MainActivity) {
    val ctx = act
    val prefs = remember { Prefs(ctx) }
    val db = remember { QueueDb.get(ctx) }
    val scope = rememberCoroutineScope()
    val state by CaptureState.state.collectAsState()
    val speaking by CaptureState.inSpeech.collectAsState()
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(Unit) { while (true) { delay(2_000); tick++ } }
    var msg by remember { mutableStateOf("") }
    var showSetup by remember { mutableStateOf(!prefs.configured) }

    val permLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { tick++ }
    val fmt = SimpleDateFormat("dd MMM HH:mm")

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp)) {
        Text("AIOS Ear", color = Gold, fontSize = 26.sp, fontWeight = FontWeight.Bold)
        Text("Private capture → home server Mac over Tailscale", color = Mut, fontSize = 13.sp)
        Spacer(Modifier.height(10.dp))

        // ---------------- status
        key(tick) {
            if (!prefs.configured) Surface(color = Bad, shape = MaterialTheme.shapes.medium, modifier = Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                Text("NOT PAIRED — nothing is uploading. Scan the pairing QR from Telegram with the camera, or tap Edit under " +
                    "Server & device and paste the token.", color = Color.White, modifier = Modifier.padding(12.dp), fontSize = 14.sp)
            }
            val (depth, bytes, oldest) = db.queueStats()
            val running = AmbientCaptureService.running
            Card("Status") {
                val shown = if (running) state else if (prefs.wantCapture) "stopped — tap Resume" else "off"
                Row2("State", shown + if (speaking && state == "capturing") " · speech" else "",
                    if (state == "capturing" && running) Ok else if (running) Gold else Bad)
                Row2("Minutes today", "%.1f".format(db.minutesToday(CaptureState.today())))
                Row2("Queue", "$depth chunks · ${bytes / 1_000_000} MB")
                oldest?.let { Row2("Oldest pending", fmt.format(Date(it))) }
                Row2("Last successful sync", if (prefs.lastUploadAt > 0) fmt.format(Date(prefs.lastUploadAt)) else "never")
                if (prefs.isPrivate()) Row2("Private mode until", SimpleDateFormat("HH:mm").format(Date(prefs.privateUntil)), Gold)
                if (prefs.lastError.isNotBlank()) Row2("Last error", fmt.format(Date(prefs.lastErrorAt)), Bad)
                if (prefs.lastError.isNotBlank()) Text(prefs.lastError, color = Bad, fontSize = 12.sp)
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                if (!running) Button(onClick = {
                    if (!perm(ctx, Manifest.permission.RECORD_AUDIO)) { permLauncher.launch(arrayOf(Manifest.permission.RECORD_AUDIO)); return@Button }
                    AmbientCaptureService.start(ctx); tick++
                }, modifier = Modifier.weight(1f)) { Text(if (prefs.wantCapture) "Resume listening" else "Start listening") }
                else OutlinedButton(onClick = { AmbientCaptureService.stop(ctx); tick++ }, modifier = Modifier.weight(1f)) { Text("Stop") }
            }

            Card("Private mode") {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    listOf(30, 60, 120).forEach { m ->
                        OutlinedButton(onClick = { PrivateModeTile.enable(ctx, m); prefs.privateDefaultMin = m; tick++ }) { Text("${m}m") }
                    }
                    if (prefs.isPrivate()) Button(onClick = { PrivateModeTile.disable(ctx); tick++ }) { Text("End") }
                }
                Text("Pauses instantly, logs the gap, auto-resumes. Also a Quick Settings tile.", color = Mut, fontSize = 12.sp)
            }

            // ---------------- permissions (brief §3)
            Card("Setup checklist") {
                val pm = ctx.getSystemService(PowerManager::class.java)
                val items = listOf(
                    Triple("Microphone", perm(ctx, Manifest.permission.RECORD_AUDIO)) { permLauncher.launch(arrayOf(Manifest.permission.RECORD_AUDIO)) },
                    Triple("Phone (pause on calls)", perm(ctx, Manifest.permission.READ_PHONE_STATE)) { permLauncher.launch(arrayOf(Manifest.permission.READ_PHONE_STATE)) },
                    Triple("Call log (direction/SIM, missed recordings)", perm(ctx, Manifest.permission.READ_CALL_LOG)) { permLauncher.launch(arrayOf(Manifest.permission.READ_CALL_LOG)) },
                    Triple("Notifications", perm(ctx, Manifest.permission.POST_NOTIFICATIONS)) { permLauncher.launch(arrayOf(Manifest.permission.POST_NOTIFICATIONS)) },
                    Triple("Music & audio", perm(ctx, Manifest.permission.READ_MEDIA_AUDIO)) { permLauncher.launch(arrayOf(Manifest.permission.READ_MEDIA_AUDIO)) },
                    Triple("All files access (delete call recordings)", Environment.isExternalStorageManager()) {
                        ctx.startActivity(Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:${ctx.packageName}")))
                    },
                    Triple("App usage (Rewind: which app, how long)", PhoneActivity.usageGranted(ctx)) {
                        ctx.startActivity(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS))
                    },
                    Triple("What's playing (reel/video/series titles)", PhoneActivity.mediaGranted(ctx)) {
                        ctx.startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
                    },
                    Triple("Battery: unrestricted", pm.isIgnoringBatteryOptimizations(ctx.packageName)) {
                        ctx.startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:${ctx.packageName}")))
                    },
                )
                items.forEach { (label, ok, fix) ->
                    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                        Text(if (ok) "✓" else "✗", color = if (ok) Ok else Bad, modifier = Modifier.width(22.dp))
                        Text(label, color = Color.White, fontSize = 14.sp, modifier = Modifier.weight(1f))
                        if (!ok) TextButton(onClick = fix) { Text("Grant") }
                    }
                }
                Text("Also: Settings → Battery → Background usage limits → Never sleeping apps → add AIOS Ear and Tailscale. " +
                    "Device care → Auto restart: OFF. Phone app → Settings → Record calls → Auto record: ON.", color = Mut, fontSize = 12.sp)
            }
        }

        // ---------------- tools
        Card("Tools") {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedButton(onClick = {
                    msg = if (!prefs.configured) "Not paired — add the token first (Server & device → Edit)"
                          else { Workers.uploadNow(ctx, force = true); "Upload queued — check 'Last successful sync' in a few seconds" }
                }) { Text("Sync now") }
                OutlinedButton(onClick = { scope.launch(Dispatchers.IO) { CallRecordingIngester.scan(ctx); withContext(Dispatchers.Main) { msg = "Call folder rescanned"; tick++ } } }) { Text("Scan calls") }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedButton(onClick = {
                    scope.launch(Dispatchers.IO) {
                        val r = runCatching { Api(ctx).reconcile() }
                        withContext(Dispatchers.Main) {
                            msg = r.fold({ (n, miss) -> if (miss.isEmpty()) "Zero loss: all $n local chunks accounted for (uploaded ones confirmed on server)"
                                                       else "${miss.size} uploaded chunks MISSING on server: ${miss.take(3)}" }, { "Verify failed: ${it.message}" })
                        }
                    }
                }) { Text("Verify zero-loss") }
                OutlinedButton(onClick = {
                    val f = Api(ctx).ledgerFile()
                    val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.files", f)
                    ctx.startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).setType("text/plain")
                        .putExtra(Intent.EXTRA_STREAM, uri).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION), "Share sha256 ledger"))
                }) { Text("Share ledger") }
            }
            OutlinedButton(onClick = { scope.launch(Dispatchers.IO) {
                val r = Api(ctx).ping()
                val hb = if (prefs.configured) (if (Api(ctx).heartbeat(CaptureState.state.value)) " · token accepted ✓" else " · token REJECTED ✗") else " · not paired"
                withContext(Dispatchers.Main) { msg = r + hb } } }) { Text("Test connection") }
            if (msg.isNotBlank()) Text(msg, color = Gold, fontSize = 13.sp)
        }

        // ---------------- pairing
        Card("Server & device") {
            if (!showSetup) {
                Row2("Device", prefs.deviceId)
                Row2("Server", prefs.baseUrl.removePrefix("https://").take(34))
                Row2("Token", if (prefs.token.isNotBlank()) "set (encrypted)" else "missing", if (prefs.token.isNotBlank()) Ok else Bad)
                TextButton(onClick = { showSetup = true }) { Text("Edit") }
            } else {
                var base by remember { mutableStateOf(prefs.baseUrl) }
                var fb by remember { mutableStateOf(prefs.fallbackUrl) }
                var dev by remember { mutableStateOf(prefs.deviceId) }
                var tok by remember { mutableStateOf("") }
                Text("Easiest: on the Mac run `ear-admin pair phone` and scan the QR with the camera.", color = Mut, fontSize = 12.sp)
                OutlinedTextField(base, { base = it }, label = { Text("Server URL") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(fb, { fb = it }, label = { Text("Fallback URL (tailnet IP)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(dev, { dev = it }, label = { Text("Device id") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(tok, { tok = it }, label = { Text("Token (leave blank to keep)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                Button(onClick = {
                    prefs.baseUrl = base; prefs.fallbackUrl = fb; prefs.deviceId = dev
                    if (tok.isNotBlank()) prefs.token = tok
                    showSetup = false; tick++
                }) { Text("Save") }
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                var lock by remember { mutableStateOf(prefs.appLock) }
                Switch(lock, { lock = it; prefs.appLock = it })
                Text("  Biometric app lock", color = Color.White)
            }
        }
        Text("v${BuildConfig.VERSION_NAME} · transcripts only · audio deleted after the Mac confirms receipt",
            color = Mut, fontSize = 11.sp, modifier = Modifier.padding(top = 10.dp))
    }
}
