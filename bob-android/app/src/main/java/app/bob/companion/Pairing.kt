package app.bob.companion
import java.time.*
import java.time.format.DateTimeFormatter

import android.Manifest
import android.content.pm.PackageManager.PERMISSION_GRANTED
import android.os.Build
import androidx.activity.compose.*
import androidx.activity.result.contract.ActivityResultContracts.RequestPermission
import androidx.camera.core.*
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.foundation.text.input.clearText
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.compose.LocalLifecycleOwner
import app.bob.companion.link.Status
import app.bob.companion.link.id
import app.bob.companion.look.*
import com.google.zxing.*
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader
import kotlinx.coroutines.launch
import java.util.concurrent.Executors

@Composable
fun Pairing(app: BobApplication, sample: () -> Unit) {
    val link = app.link
    val digits by link.digits.collectAsState()
    val view = androidx.compose.ui.platform.LocalView.current
    DisposableEffect(view,digits) {
        val previous = view.keepScreenOn
        if (digits.isNotBlank()) view.keepScreenOn = true
        onDispose { view.keepScreenOn = previous }
    }
    val busy by link.pairing.collectAsState()
    val error by link.problem.collectAsState()
    var paste by remember { mutableStateOf(false) }
    val url = remember { TextFieldState() }
    var scan by remember { mutableStateOf(false) }
    val permission = rememberLauncherForActivityResult(RequestPermission()) {
        scan = it
        if (!it) link.problem.value = "Allow camera access to scan, or paste your link below."
    }
    fun pair(value: String) {
        scan = false
        url.clearText()
        link.pair(value,app::start)
    }
    fun back() { scan = false; paste = false; url.clearText(); link.cancelPair(app::start) }
    BackHandler(scan || paste || busy) { back() }
    val s = style
    Surface(Modifier.fillMaxSize()) {
        Box(Modifier.safeDrawingPadding().imePadding(),contentAlignment = Alignment.Center) {
            Column(Modifier.widthIn(max = 480.dp).verticalScroll(rememberScrollState()).padding(28.dp),
                verticalArrangement = Arrangement.spacedBy(s.gap),horizontalAlignment = Alignment.CenterHorizontally) {
                if (!scan && s.doc.flag("mascot")) Image(painterResource(R.drawable.bob_mascot),null,Modifier.size(64.dp))
                when {
                    busy -> {
                        Heading("Check your number")
                        val large = MaterialTheme.typography.displayLarge
                        Text(digits,style = large.copy(fontSize = large.fontSize * 2,lineHeight = large.lineHeight * 2),
                            fontWeight = FontWeight.SemiBold,color = s.link)
                        Text("Check that your computer shows the same number")
                        Text("Choose Allow on your computer to connect.",color = s.muted)
                        LinearProgressIndicator(Modifier.fillMaxWidth().padding(vertical = s.gap))
                        LinkButton("Cancel",::back)
                    }
                    scan -> {
                        Heading("Scan the QR code")
                        Scanner({ pair(it) }) {
                            scan = false
                            link.problem.value = "Couldn’t open the camera. Try pasting the link."
                        }
                        LinkButton("Cancel",::back)
                    }
                    else -> {
                        Heading("Connect to your Bob")
                        UnsentNote(link)
                        Text("On your computer, open Settings, choose Phones and select Add a phone.", color = s.muted)
                        if (error.isNotEmpty()) Text(error,color = s.color("danger"))
                        Spacer(Modifier.height(s.gap))
                        if (paste) {
                            OutlinedSecureTextField(url,Modifier.fillMaxWidth().keepCursor(url),label = { Text("Connection link") })
                            Button({ pair(url.text.toString()) },Modifier.fillMaxWidth().heightIn(min = 48.dp),enabled = url.text.isNotBlank(),shape = MaterialTheme.shapes.medium) {
                                Text("Connect")
                            }
                            LinkButton("Cancel",::back)
                        } else {
                            Button({
                                link.problem.value = ""
                                if (app.checkSelfPermission(Manifest.permission.CAMERA) == PERMISSION_GRANTED) scan = true
                                else permission.launch(Manifest.permission.CAMERA)
                            },Modifier.fillMaxWidth().heightIn(min = Phone.touch),shape = MaterialTheme.shapes.medium) { Text("Scan QR code") }
                            OutlinedButton({ paste = true },Modifier.fillMaxWidth().heightIn(min = Phone.touch),shape = MaterialTheme.shapes.medium) { Text("Paste a link") }
                            Text("You can also open the link on this device.",color = s.muted,style = MaterialTheme.typography.bodyMedium)
                            Spacer(Modifier.height(s.gap))
                            LinkButton("Try with sample data",sample)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun Scanner(found: (String) -> Unit, failed: () -> Unit) {
    val context = LocalContext.current
    val owner = LocalLifecycleOwner.current
    val view = remember { PreviewView(context).apply {
        implementationMode = PreviewView.ImplementationMode.COMPATIBLE
        scaleType = PreviewView.ScaleType.FIT_CENTER
    } }
    AndroidView({ view },Modifier.fillMaxWidth().aspectRatio(1f).clipToBounds())
    DisposableEffect(owner) {
        val provider = ProcessCameraProvider.getInstance(context)
        val executor = Executors.newSingleThreadExecutor()
        val decoder = QRCodeReader()
        var active = true
        provider.addListener({
            if (active) try {
                val preview = Preview.Builder().build().also { it.surfaceProvider = view.surfaceProvider }
                val analysis = ImageAnalysis.Builder().setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST).build()
                analysis.setAnalyzer(executor) { image ->
                    try {
                        val plane = image.planes.first()
                        val bytes = ByteArray(plane.buffer.remaining()).also { plane.buffer.get(it) }
                        val source = PlanarYUVLuminanceSource(bytes,plane.rowStride,image.height,
                            0,0,image.width,image.height,false)
                        val value = decoder.decode(BinaryBitmap(HybridBinarizer(source))).text
                        if (value.startsWith("bob://pair?")) context.mainExecutor.execute {
                            if (active) { active = false; found(value) }
                        }
                    } catch (_: ReaderException) {
                        // Most frames have no complete QR code.
                    } finally { decoder.reset(); image.close() }
                }
                val camera = if (provider.get().hasCamera(CameraSelector.DEFAULT_BACK_CAMERA))
                    CameraSelector.DEFAULT_BACK_CAMERA else CameraSelector.DEFAULT_FRONT_CAMERA
                provider.get().bindToLifecycle(owner,camera,preview,analysis)
            } catch (_: Exception) { failed() }
        },context.mainExecutor)
        onDispose {
            active = false
            if (provider.isDone && !provider.isCancelled) try { provider.get().unbindAll() } catch (_: java.util.concurrent.ExecutionException) { }
            executor.shutdown()
        }
    }
}

internal fun savedCopyText(saved: Long, today: LocalDate, zone: ZoneId, clock: String): String {
    val at = Instant.ofEpochMilli(saved).atZone(zone)
    val day = if (at.toLocalDate()==today) "" else at.toLocalDate().shortDay() + ", "
    return "Saved copy from " + day + at.format(DateTimeFormatter.ofPattern(clock))
}

@Composable
fun LinkBanner(client: RealBob, work: WorkStore? = null) {
    val context = LocalContext.current
    val prefs = remember { context.getSharedPreferences("alerts",0) }
    val scope = client.scope
    val ask = rememberLauncherForActivityResult(RequestPermission()) { }
    var explain by remember { mutableStateOf(Build.VERSION.SDK_INT >= 33 &&
        context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PERMISSION_GRANTED &&
        !prefs.getBoolean("asked",false)) }
    val status by client.link.status.collectAsState()
    val time by client.updated.collectAsState()
    val problem by client.error.collectAsState()
    val change by client.notice.collectAsState()
    val unsent by client.link.note.collectAsState()
    var showUnsent by remember { mutableStateOf(false) }
    if (unsent.isNotBlank()) LinkButton("Unsent messages · View") { showUnsent = true }
    if (showUnsent && unsent.isNotBlank()) Sheet("Unsent messages",{ showUnsent = false }) { UnsentNote(client.link) }
    if (explain) Panel {
        Text("Allow notifications so Bob can remind you, and tell you when a reply is ready or a decision needs you.")
        FlowRow {
            LinkButton("Continue") {
                explain = false
                prefs.edit().putBoolean("asked",true).putBoolean("requested",true).apply()
                ask.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
            LinkButton("Not now") { explain = false; prefs.edit().putBoolean("asked",true).apply() }
        }
    }
    if (status != Status.Connected) Column(Modifier.padding(horizontal = style.gap,vertical = 4.dp)) {
        Text(status.label,color = style.link)
        val saved = if (work == null) time else work.active.firstOrNull()?.let {
            val copy = if (work.useSavedCalendar(it)) work.calendarCopy else work.pages[it]
            copy?.id("readAt")?.toLongOrNull()
        } ?: 0L
        if (saved > 0) Text(savedCopyText(saved,LocalDate.now(),ZoneId.systemDefault(),clockPattern()),
            style = MaterialTheme.typography.bodySmall)
    }
    if (problem.isNotEmpty()) Row(verticalAlignment = Alignment.CenterVertically) {
        Text(problem,Modifier.weight(1f).padding(start = style.gap))
        if (problem == "Could not load") LinkButton("Try again",client::reload)
        LinkButton("Dismiss") { client.error.value = "" }
    }
    change?.let { event ->
        Panel {
            val author = event.str("author","Bob")
            Text("$author changed your look · " + event.str("summary"))
            if (event.str("note").isNotBlank()) Text("$author says “${event.str("note")}”")
            FlowRow {
                LinkButton("Keep") { client.handled(event) }
                LinkButton("Undo") {
                    scope.launch {
                        if (client.undoRevision(event.id("revision").toLongOrNull() ?: return@launch)) client.handled(event)
                    }
                }
            }
        }
    }
}

@Composable
private fun UnsentNote(link: app.bob.companion.link.Link) {
    val note by link.note.collectAsState()
    if (note.isBlank()) return
    Panel {
        Text("Messages kept on this device")
        Box(Modifier.heightIn(max = 150.dp).verticalScroll(rememberScrollState())) { Code(note) }
        LinkButton("Delete saved text") {
            link.vault.delete("note")
            link.note.value = ""
        }
    }
}
