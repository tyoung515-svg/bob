package app.bob.companion

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.*
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.*
import app.bob.companion.link.GatewayError
import app.bob.companion.link.id
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import java.time.*
import java.time.format.DateTimeFormatter

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.pdf.PdfRenderer
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.webkit.*
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.viewinterop.AndroidView
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.Base64

fun decodePicture(bytes: ByteArray, max: Int): Bitmap? {
    val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeByteArray(bytes,0,bytes.size,options)
    options.inJustDecodeBounds = false
    while (maxOf(options.outWidth,options.outHeight)/options.inSampleSize.coerceAtLeast(1)>max)
        options.inSampleSize = options.inSampleSize.coerceAtLeast(1)*2
    return BitmapFactory.decodeByteArray(bytes,0,bytes.size,options)
}

@Composable fun FullWork(session: Session,agents: List<Agent>,go: (String) -> Unit) {
    val w = session.client.work
    val app = w.preview
    if (app?.isSite() == true) return key(app.id()) { SitePage(session,app,agents,go) }
    val data = app ?: w.file ?: return
    // Whether typed text is kept: empty until the page has come.
    var kept by remember(app?.id()) { mutableStateOf("") }
    val s = style
    val path = data.str("path")
    var plain by rememberSaveable(path) { mutableStateOf(false) }
    var notes by remember(path) { mutableStateOf(false) }
    val close = {
        if (app == null && '/' in path) {
            val parent = path.substringBeforeLast('/')
            w.file = data.with("dir" to true,"path" to parent,"name" to parent.substringAfterLast('/'))
        } else { w.preview = null; w.file = null }
    }
    BackHandler { close() }
    Row(Modifier.heightIn(min = 54.dp),verticalAlignment = Alignment.CenterVertically) {
        IconAction("back","Go back",Phone.tap) { close() }
        Column(Modifier.weight(1f).padding(vertical = 4.dp)) {
            Text(data.str("name"),style = MaterialTheme.typography.titleMedium)
            if (app!=null && kept.isNotEmpty()) {
                val trouble = w.typed.trouble(app.id())
                val away = kept == "yes" && !w.client.connected()
                Tiny(trouble ?: when {
                    kept == "look" -> "This device may only look. What you type is not kept."
                    away -> "Kept on this device. Bob gets it when you are connected."
                    kept == "yes" -> "What you type is kept"
                    else -> "Nothing you type here is saved"
                },color = if (trouble != null) s.color("danger") else s.faint)
            }
        }
        if (notes && app==null) {
            var menu by remember { mutableStateOf(false) }
            Box {
                IconAction("more","File menu") { menu = true }
                DropdownMenu(menu,{ menu = false }) {
                    DropdownMenuItem({ Text(if (plain) "Show formatted" else "Show as plain text") },{ menu = false; plain = !plain })
                }
            }
        }
        if (app!=null) {
            var expanded by remember { mutableStateOf(false) }
            Box {
                IconAction("more","App menu",Phone.tap) { expanded = true }
                DropdownMenu(expanded,{ expanded = false }) {
                    if (app.str("project_id").isNotBlank()) DropdownMenuItem({ Text("Open project") },{
                        close(); go("project:" + app.str("project_id"))
                    })
                    if (app.knowsPages() && w.canWrite()) DropdownMenuItem({ Text("Edit app") },{ close(); w.edit("library",app) })
                    DropdownMenuItem({ Text("Close") },{ close() })
                }
            }
        }
    }
    Column(Modifier.fillMaxSize()) {
        Box(Modifier.weight(1f)) {
            key(data) { if (app==null) ReadFile(w,data,plain) { notes = it } else ReadApp(w,app) { kept = it } }
        }
        if (app!=null) Dock(session,agents,{ close(); go(it) },"library",app.str("project_id"),"Ask Builder to change this")
    }
}

private class TooLarge : Exception()
internal suspend fun WorkStore.readFile(data: RowData, size: Long, progress: (Float) -> Unit): Pair<ByteArray,Boolean> {
    val out = ByteArrayOutputStream()
    var revision: String? = null
    var limit = TEXT_LIMIT
    while (true) {
        currentCoroutineContext().ensureActive()
        val part = request("/files/read","POST",data.with("max_bytes" to minOf(65536,limit-out.size()),"offset" to out.size()))
        check(revision == null || revision==part.str("revision"))
        revision = part.str("revision")
        val raw = part.str("content")
        val chunk = if (part.str("encoding")=="base64") Base64.getDecoder().decode(raw) else raw.toByteArray()
        if (out.size()==0) {
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeByteArray(chunk,0,chunk.size,bounds)
            if (bounds.outWidth>0 || chunk.take(5).toByteArray().decodeToString()=="%PDF-") {
                limit = MEDIA_LIMIT
                if (size > limit) throw TooLarge()
            }
        }
        val count = minOf(chunk.size,limit-out.size())
        out.write(chunk,0,count)
        if (size>0) progress(out.size().toFloat()/minOf(size,limit.toLong()))
        val more = part.flag("truncated") || count<chunk.size
        if (!more || out.size()==limit) {
            if (more && limit==MEDIA_LIMIT) throw TooLarge()
            return out.toByteArray() to more
        }
        check(count>0 && out.size()==part.num("next_offset"))
    }
}

@Composable private fun ReadFile(w: WorkStore, file: RowData, plain: Boolean, canFormat: (Boolean) -> Unit) {
    val context = LocalContext.current
    var error by remember { mutableStateOf("") }
    var text by remember { mutableStateOf<List<String>?>(null) }
    var more by remember { mutableStateOf(false) }
    var markdown by remember { mutableStateOf(false) }
    val size = file.id("size").toLongOrNull() ?: 0L
    var progress by remember { mutableFloatStateOf(0f) }
    var image by remember { mutableStateOf<Bitmap?>(null) }
    var pdf by remember { mutableStateOf<PdfRenderer?>(null) }
    var files by remember { mutableStateOf<List<RowData>?>(null) }
    var attempt by remember { mutableIntStateOf(0) }
    val data = row("attachment_id" to file["attachment_id"],"path" to file["path"])
    LaunchedEffect(attempt) {
        error = ""
        try {
            if (file.flag("dir")) {
                var args = data
                val found = mutableListOf<RowData>()
                while (true) {
                    val page = w.request("/files/list","POST",args)
                    found += page.items("items")
                    if (page.str("next_cursor").isEmpty()) break
                    args = data.with("cursor" to page["next_cursor"])
                }
                files = found.distinctBy { it.str("path") }
            } else {
                val read = withContext(Dispatchers.IO) { w.readFile(data,size) { progress = it } }
                val bytes = read.first
                more = read.second
                if (bytes.take(5).toByteArray().decodeToString()=="%PDF-") {
                    var opening: PdfRenderer? = null
                    try {
                        withContext(Dispatchers.IO) {
                            val temp = File.createTempFile("page",".pdf",context.cacheDir)
                            try {
                                temp.writeBytes(bytes)
                                val fd = ParcelFileDescriptor.open(temp,ParcelFileDescriptor.MODE_READ_ONLY)
                                try { opening = PdfRenderer(fd) }
                                catch (e: Exception) { fd.close(); throw e }
                            } finally { temp.delete() }
                        }
                        pdf = opening
                        opening = null
                    } finally {
                        opening?.let { doc -> withContext(NonCancellable + Dispatchers.IO) { doc.close() } }
                    }
                } else {
                    image = withContext(Dispatchers.Default) { decodePicture(bytes,2600) }
                    if (image==null) {
                        text = withContext(Dispatchers.Default) { textRows(bytes,more) }
                        markdown = bytes.size<=NOTES_LIMIT && file.str("name").substringAfterLast('.').lowercase() in setOf("md","markdown")
                        canFormat(markdown && text!=null)
                        if (text==null) error = "Bob can’t display this kind of file."
                    }
                }
            }
        } catch (_: TooLarge) { error = "This file is too large to open here." }
        catch (e: Exception) { ensureActive(); error = "Could not open this file." }
    }
    DisposableEffect(Unit) { onDispose { pdf?.let { doc -> w.scope.launch(Dispatchers.IO) { synchronized(doc) { doc.close() } } } } }
    when {
        error.isNotBlank() -> Column(Modifier.padding(16.dp)) { Text(error); if (error=="Could not open this file.") LinkButton("Try again") { attempt++ } }
        files!=null -> LazyColumn(contentPadding = PaddingValues(horizontal = 16.dp)) {
            if (files.isNullOrEmpty()) item { Small("This folder is empty.") }
            items(files.orEmpty()) { FileRow(w,data.str("attachment_id"),it) }
        }
        text!=null -> SelectionContainer {
            val rows = text.orEmpty()
            val blocks = remember(rows,plain,markdown) {
                if (markdown && !plain) rows.chunked(40).map { it.joinToString("\n") } else rows
            }
            key(plain) {
                LazyColumn(Modifier.fillMaxSize(),contentPadding = PaddingValues(16.dp)) {
                    if (size==0L && rows==listOf("")) item { Small("This file is empty.") }
                    else items(blocks) { line ->
                        if (markdown && !plain) Column { Markdown(line) }
                        else Text(line,fontFamily = style.mono)
                    }
                    if (more) item { Small("Showing the first part of this file.") }
                }
            }
        }
        image!=null -> Image(image!!.asImageBitmap(),file.str("name"),Modifier.fillMaxSize())
        pdf!=null -> {
            val doc = pdf!!
            var index by rememberSaveable { mutableIntStateOf(0) }
            val page by produceState<Bitmap?>(null,index) {
                value = null
                value = withContext(Dispatchers.IO) {
                    synchronized(doc) {
                        runCatching {
                            doc.openPage(index).use { p ->
                                val ratio = 2000f / maxOf(p.width,p.height)
                                Bitmap.createBitmap((p.width*ratio).toInt().coerceAtLeast(1),(p.height*ratio).toInt().coerceAtLeast(1),Bitmap.Config.ARGB_8888).also {
                                    it.eraseColor(android.graphics.Color.WHITE)
                                    p.render(it,null,null,PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
                                }
                            }
                        }.getOrNull()
                    }
                }
                if (value==null) error = "Bob can’t draw this page."
            }
            val count = remember(doc) { doc.pageCount }
            Column {
                Row(Modifier.fillMaxWidth(),verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.SpaceBetween) {
                    IconAction("left","Previous page") { if (index>0) index-- }
                    Text("Page ${index+1} of $count")
                    IconAction("right","Next page") { if (index+1<count) index++ }
                }
                if (page==null) Small("Opening",Modifier.padding(16.dp))
                page?.let { Image(it.asImageBitmap(),"Page ${index+1}",Modifier.fillMaxSize()) }
            }
        }
        else -> Column(Modifier.padding(16.dp)) {
            Small("Opening")
            if (size>0) LinearProgressIndicator({ progress },Modifier.fillMaxWidth())
        }
    }
}

private const val POLICY = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; media-src data:; connect-src 'none'; frame-src 'none'; child-src 'none'; worker-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"
private const val DOCUMENT = "http://bob-app.invalid/"
/**
 * Calls between browsers go around every proxy, straight to addresses at home, so a page does not get them. A frame that was
 * made a moment ago does not have this script yet: the page that made it guards it, and all that is made inside it.
 */
internal const val RESTRICT = """(() => {
  const names = ['RTCPeerConnection','webkitRTCPeerConnection','RTCDataChannel','WebTransport'], foreign = new WeakSet();
  const places = ['append','prepend','before','after','replaceWith','replaceChildren'];
  const scan = w => { for (let i = 0; i < w.length; i++) guard(w[i]) };
  const watch = w => {
    const again = () => scan(w);
    new MutationObserver(again).observe(w.document, {childList:true,subtree:true});
    w.document.addEventListener('load', again, true);
  };
  const guarded = w => { const own = Object.getOwnPropertyDescriptor(w, names[0]); return own && !own.configurable };
  const guard = w => {
    if (!w || foreign.has(w)) return;
    try {
      if (guarded(w)) return;
      for (const name of names) Object.defineProperty(w, name, {value:undefined,writable:false,configurable:false});
    } catch (_) { foreign.add(w); return }
    const after = (type, names, then) => {
      const from = typeof type === 'string' ? w[type] && w[type].prototype : type;
      for (const name of names) {
        const d = from && Object.getOwnPropertyDescriptor(from, name);
        if (!d || !d.configurable) continue;
        for (const part of ['value','get','set']) if (typeof d[part] === 'function') d[part] = new Proxy(d[part], {
          apply(f, self, args) {
            const result = Reflect.apply(f, self, args);
            try {
              const node = self && self.startContainer || self, there = node && (node.ownerDocument || node).defaultView;
              scan(w);
              if (there && there !== w) scan(there);
              then && then(result);
            } catch (_) {}
            return result;
          }
        });
        Object.defineProperty(from, name, d);
      }
    };
    after('Node', ['appendChild','insertBefore','replaceChild']);
    after('Element', [...places,'insertAdjacentElement','insertAdjacentHTML','innerHTML','outerHTML','setHTMLUnsafe','moveBefore']);
    after('Document', [...places,'write','writeln','execCommand','body']);
    after('CharacterData', places);
    after('Range', ['insertNode','surroundContents']);
    after('HTMLTableElement', ['caption','tHead','tFoot']);
    for (const type of ['HTMLSelectElement','HTMLOptionsCollection']) after(type, ['add']);
    for (const type of ['HTMLIFrameElement','HTMLFrameElement','HTMLObjectElement','HTMLEmbedElement'])
      after(type, ['contentWindow','contentDocument','getSVGDocument'], got => guard(got && got.defaultView || got));
    after(w, ['open'], guard);
    watch(w);
  };
  // The page around this one was faster. The document may be another one since.
  if (guarded(window)) watch(window); else guard(window);
})()"""
private data class PageQuestion(val result: JsResult, val message: String, val initial: String?, val alert: Boolean, val repeated: Boolean)

fun localPage(html: String) = """<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="$POLICY">
<meta http-equiv="x-dns-prefetch-control" content="off">
<meta name="viewport" content="width=device-width, initial-scale=1">
<script>$RESTRICT</script>$html"""

private class PageView(context: Context) : WebView(context) {
    // How wide the page is, in the pixels of the screen. It may be wider than the view.
    val across get() = computeHorizontalScrollRange()
}

// The cover shows the whole width. A page that is wider than the screen is made to fit for the moment of the picture.
// Android makes a page four times smaller at most, so of a very wide one the cover has the first four screens.
private fun PageView.picture(done: (Bitmap?) -> Unit) {
    val wide = across
    if (width <= 0 || wide <= width * 1.01f) return done(capture(this))
    val (x,y) = scrollX to scrollY
    zoomBy((width.toFloat() / wide).coerceAtLeast(.01f))
    postDelayed({
        val bitmap = if (isAttachedToWindow) capture(this) else null
        if (bitmap != null && across > 0) zoomBy((wide.toFloat() / across).coerceIn(.01f,100f))
        // Coming closer goes to the middle of the page. Put it back where it was.
        postDelayed({ if (isAttachedToWindow) scrollTo(x,y) },50)
        done(bitmap)
    },300)
}

private fun capture(view: WebView): Bitmap? {
    if (view.width<=0 || view.height<=0) return null
    val bitmap = Bitmap.createBitmap(354,423,Bitmap.Config.ARGB_8888)
    val canvas = Canvas(bitmap)
    val scale = 354f/view.width
    canvas.scale(scale,scale)
    view.draw(canvas)
    return bitmap
}

@SuppressLint("SetJavaScriptEnabled")
@Composable private fun ReadApp(w: WorkStore,app: RowData,keeps: (String) -> Unit) {
    val context = LocalContext.current
    val write = w.canWrite()
    var error by remember { mutableStateOf("") }
    var attempt by remember { mutableIntStateOf(0) }
    var payload by remember { mutableStateOf(byteArrayOf()) }
    var typed by remember { mutableStateOf<Map<String,String>?>(null) }
    val supported = remember {
        WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT) &&
            WebViewFeature.isFeatureSupported(WebViewFeature.PROXY_OVERRIDE)
    }
    val bridge = remember { WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER) }
    if (!supported) { Small("Update Android System WebView to open apps.",Modifier.padding(16.dp)); return }
    var question by remember { mutableStateOf<PageQuestion?>(null) }
    var ready by remember { mutableStateOf(false) }
    val asked = remember { ArrayDeque<Long>() }
    DisposableEffect(Unit) {
        context.leadWeb { ready = true }
        onDispose {
            question?.result?.cancel()
            question = null
        }
    }
    question?.let { q ->
        var reply by remember(q) { mutableStateOf(q.initial.orEmpty()) }
        fun cancel(close: Boolean) {
            question = null
            q.result.cancel()
            if (close) w.preview = null
        }
        AlertDialog(onDismissRequest = { cancel(q.repeated) },
            title = { Text(app.str("name") + if (q.alert) " says" else " asks") },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState())) {
                    Text(q.message)
                    if (q.initial!=null) Entry(reply,{ reply = it },"Your answer")
                }
            },
            dismissButton = {
                FlowRow {
                    if (q.repeated) LinkButton("Close app") { cancel(true) }
                    LinkButton("Cancel") { cancel(false) }
                }
            },confirmButton = {
                LinkButton("OK") {
                    question = null
                    if (q.result is JsPromptResult) q.result.confirm(reply) else q.result.confirm()
                }
            })
    }
    var link by remember { mutableStateOf<Uri?>(null) }
    var hash by remember { mutableStateOf("") }
    val path = "/library/${pathId(app.str("id"))}"
    val scope = rememberCoroutineScope()
    LaunchedEffect(attempt) {
        error = ""
        payload = byteArrayOf()
        try {
            val page = w.typed.open(app)
            hash = page.sha
            typed = page.typed
            keeps(when { page.typed == null || !bridge -> "no"; w.typed.keeps -> "yes"; else -> "look" })
            payload = withContext(Dispatchers.Default) { localPage(page.html.decodeToString()).toByteArray() }
        } catch (e: Exception) { ensureActive(); error = (e as? GatewayError)?.detail?.ifBlank { null } ?: "Could not open this app." }
    }
    val id = app.str("id")
    if (payload.isNotEmpty() && w.typed.clash(id)) AlertDialog(onDismissRequest = {},title = { Text("Changed on another device") },
        text = {
            val (here,there) = remember(w.typed[id]) { w.typed[id]!!.sides() }
            Column(Modifier.verticalScroll(rememberScrollState()),verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("“${app.str("name")}” was changed here and on another device. Bob can keep only one of the two. The other one is lost.")
                if (here != there) for ((where,text) in listOf("Only on this device" to here,"Only on the other device" to there)) Column {
                    Small(where)
                    Text(text)
                }
            }
        },
        dismissButton = { LinkButton("Keep the other one") { w.typed.choose(id,false); attempt++ } },
        confirmButton = { LinkButton("Keep mine") { w.typed.choose(id,true) } })
    if (link != null) AlertDialog(onDismissRequest = { link = null },title = { Text("Open in your browser?") },
        text = { Text(link.toString(),Modifier.verticalScroll(rememberScrollState())) },
        confirmButton = { LinkButton("Open") {
            if (!context.openBrowser(link.toString())) error = "No browser is available."
            link = null
        } },dismissButton = { LinkButton("Cancel") { link = null } })
    if (error.isNotEmpty()) { Column(Modifier.padding(horizontal = Phone.gutter)) { Text(error); LinkButton("Try again") { attempt++ } }; return }
    if (!ready || payload.isEmpty()) { Small("Opening",Modifier.padding(horizontal = Phone.gutter)); return }
    Column {
    if (w.typed[id]?.let { it.stale.isNotEmpty() && it.clash.isEmpty() } == true) Row(Modifier.fillMaxWidth().background(style.color("raised"))
        .padding(start = Phone.gutter),verticalAlignment = Alignment.CenterVertically) {
        Small("This was changed on another device.",Modifier.weight(1f),style.ink)
        LinkButton("Show") { attempt++ }
    }
    key(payload) {
    var leaving by remember { mutableStateOf(false) }
    AndroidView(modifier = Modifier.fillMaxSize(),factory = { ctx ->
        PageView(ctx).apply {
            val page = this
            settings.apply {
                blockNetworkLoads = true
                blockNetworkImage = true
                allowContentAccess = false
                allowFileAccess = false
                @Suppress("DEPRECATION")
                setAllowFileAccessFromFileURLs(false)
                @Suppress("DEPRECATION")
                setAllowUniversalAccessFromFileURLs(false)
                cacheMode = WebSettings.LOAD_NO_CACHE
                domStorageEnabled = false
                setGeolocationEnabled(false)
                javaScriptCanOpenWindowsAutomatically = false
                setSupportMultipleWindows(true)
                javaScriptEnabled = true
            }
            importantForAutofill = android.view.View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS
            isSaveEnabled = false
            setDownloadListener { _,_,_,_,_ -> }
            setOnLongClickListener { true }
            WebViewCompat.addDocumentStartJavaScript(this,RESTRICT,setOf("*"))
            typed?.takeIf { bridge }?.let { before ->
                if (w.typed.keeps) WebViewCompat.addWebMessageListener(this,"bobKeep",setOf("*")) { _,message,_,main,_ ->
                    if (main) typedChange(message.data)?.let { (set,remove) -> w.typed.changed(id,set,remove) }
                }
                WebViewCompat.addDocumentStartJavaScript(this,pageBridge(before,w.typed.keeps),setOf("*"))
            }
            webChromeClient = object : WebChromeClient() {
                override fun onConsoleMessage(message: ConsoleMessage) = true
                private fun ask(message: String, result: JsResult, alert: Boolean = false, value: String? = null): Boolean {
                    if (leaving) { result.cancel(); return true }
                    val now = android.os.SystemClock.elapsedRealtime()
                    while (asked.isNotEmpty() && now-asked.first()>10000) asked.removeFirst()
                    asked.addLast(now)
                    question = PageQuestion(result,message,value,alert,asked.size>=3)
                    return true
                }
                override fun onJsAlert(view: WebView,url: String,message: String,result: JsResult) = ask(message,result,true)
                override fun onJsConfirm(view: WebView,url: String,message: String,result: JsResult) = ask(message,result)
                override fun onJsPrompt(view: WebView,url: String,message: String,initial: String?,result: JsPromptResult) =
                    ask(message,result,value = initial.orEmpty())
                override fun onJsBeforeUnload(view: WebView,url: String,message: String,result: JsResult): Boolean {
                    result.confirm()
                    return true
                }
                override fun onPermissionRequest(request: PermissionRequest) = request.deny()
                override fun onCreateWindow(view: WebView, dialog: Boolean, gesture: Boolean, result: android.os.Message) = false
            }
            val document = DOCUMENT
            webViewClient = object : WebViewClient() {
                private var first = true
                private var started = false
                override fun shouldInterceptRequest(view: WebView, req: WebResourceRequest): WebResourceResponse? {
                    if (req.isForMainFrame && req.url.toString()==document) return WebResourceResponse(
                        "text/html","utf-8",200,"OK",mapOf("Content-Security-Policy" to "sandbox allow-scripts allow-forms allow-modals; $POLICY",
                        "Cache-Control" to "no-store","X-DNS-Prefetch-Control" to "off"),ByteArrayInputStream(payload))
                    if (!req.isForMainFrame && req.url.scheme == "data") return null
                    return WebResourceResponse("text/plain","utf-8",403,"Blocked",emptyMap(),ByteArrayInputStream(byteArrayOf()))
                }
                override fun shouldOverrideUrlLoading(view: WebView, req: WebResourceRequest): Boolean {
                    val url = req.url
                    if (req.isForMainFrame && req.hasGesture() && url.scheme in listOf("http","https") &&
                        !url.host.isNullOrBlank() && url.userInfo==null) link = url
                    return true
                }
                override fun onPageStarted(view: WebView,url: String?, icon: Bitmap?) {
                    if (leaving && url == "about:blank") return
                    if (started || url != document) {
                        view.stopLoading()
                        error = "This page tried to leave the app."
                    }
                    started = true
                }
                override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
                    error = "Could not open this app."
                    return true
                }
                override fun onPageFinished(view: WebView,url: String?) {
                    if (!first || !write || w.client !is RealBob || url != document || w.typed[id]?.gone == true) return
                    first = false
                    view.postVisualStateCallback(1,object : WebView.VisualStateCallback() {
                        override fun onComplete(id: Long) {
                            if (!view.isAttachedToWindow) return
                            if (hash.isNotBlank() && hash!=app.str("picture_sha256")) page.picture(::opened) else opened(null)
                        }
                        private fun opened(bitmap: Bitmap?) {
                            scope.launch {
                                try { w.request(path,"PATCH",row("used_at" to Instant.now())) }
                                catch (e: Exception) { ensureActive(); w.message = "Could not update the last time you opened the app." }
                                try {
                                    if (bitmap!=null) {
                                        val encoded = withContext(Dispatchers.Default) {
                                            val out = ByteArrayOutputStream()
                                            bitmap.compress(Bitmap.CompressFormat.JPEG,84,out)
                                            check(out.size()<=180000)
                                            Base64.getEncoder().encodeToString(out.toByteArray())
                                        }
                                        w.request("$path/picture","PUT",row("sha256" to hash,"mime" to "image/jpeg","bytes_b64" to encoded))
                                    }
                                } catch (e: Exception) { ensureActive(); w.message = "Could not update the app listing." }
                            }
                        }
                    })
                }
            }
            loadUrl(document)
        }
    },onRelease = {
        question?.result?.cancel()
        question = null
        // Pages save when they are left. They get that moment before the view ends.
        leaving = true
        it.loadUrl("about:blank")
        android.os.Handler(android.os.Looper.getMainLooper()).postDelayed({ it.destroy() },400)
        w.typed.flush(id)
    }) }
    }
}
