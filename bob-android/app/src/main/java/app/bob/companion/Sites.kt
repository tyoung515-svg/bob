package app.bob.companion

import android.app.DownloadManager
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Environment
import android.view.ContextThemeWrapper
import android.view.View
import android.view.ViewGroup.LayoutParams
import android.webkit.*
import android.widget.FrameLayout
import androidx.compose.runtime.*
import androidx.webkit.*
import app.bob.companion.link.id
import app.bob.companion.look.*
import kotlinx.coroutines.*
import java.security.MessageDigest

/** One setting for every web view of the app. For the pages Bob keeps, and between two websites, it leads nowhere. */
internal fun Context.leadWeb(port: Int = 9, ready: () -> Unit = {}) = ProxyController.getInstance().setProxyOverride(
    ProxyConfig.Builder().addProxyRule("127.0.0.1:$port").removeImplicitRules().build(),mainExecutor,ready)

internal fun Context.openBrowser(url: String): Boolean {
    val browser = Intent.makeMainSelectorActivity(Intent.ACTION_MAIN,Intent.CATEGORY_APP_BROWSER)
    browser.action = Intent.ACTION_VIEW
    browser.data = Uri.parse(url)
    // Some browsers do not say that they are one.
    val any = Intent(Intent.ACTION_VIEW,browser.data).addCategory(Intent.CATEGORY_BROWSABLE)
    return listOf(browser,any).any { runCatching { startActivity(it) }.isSuccess }
}

/** What this phone remembers of the websites in the Library: which open in the browser, and where each one's sign-in is. */
internal class Sites(context: Context, device: String) {
    private val prefs = context.getSharedPreferences("sites",0)
    private val server = MessageDigest.getInstance("SHA-256").digest(device.toByteArray()).take(6).joinToString("") { "%02x".format(it) }
    /** Websites are apart from each other only where Android's web view can do that. */
    val apart get() = WebViewFeature.isFeatureSupported(WebViewFeature.MULTI_PROFILE)

    fun inBrowser(id: String) = changes.intValue >= 0 && prefs.getBoolean("browser:$server:$id",false)
    fun inBrowser(id: String, on: Boolean) {
        prefs.edit().putBoolean("browser:$server:$id",on).apply()
        changes.intValue++
    }
    private companion object { val changes = mutableIntStateOf(0) } // The lists show the choice at once.

    private fun name(id: String, turn: Int): String {
        val hash = MessageDigest.getInstance("SHA-256").digest("$server:$id".toByteArray()).take(12).joinToString("") { "%02x".format(it) }
        return "site-$server-$hash-$turn"
    }
    fun profile(id: String): Profile? {
        if (!apart) return null
        val store = ProfileStore.getInstance()
        val name = name(id,prefs.getInt("turn:$server:$id",0))
        val current = prefs.getStringSet("profiles",emptySet()).orEmpty().filter { it.startsWith("site-$server-") }.toSet()
        // What was forgotten cannot be deleted while it is in use. The next start of the app does it here.
        for (old in store.allProfileNames) if (old.startsWith("site-") && old != name && old !in current) runCatching { store.deleteProfile(old) }
        prefs.edit().putStringSet("profiles",current + name).apply()
        return store.getOrCreateProfile(name)
    }
    /** Everything the website kept here is gone at once, and it starts again in an empty place. */
    fun forget(id: String) {
        val turn = prefs.getInt("turn:$server:$id",0)
        if (apart) {
            clear(ProfileStore.getInstance().getOrCreateProfile(name(id,turn)))
            prefs.edit().putInt("turn:$server:$id",turn+1)
                .putStringSet("profiles",prefs.getStringSet("profiles",emptySet()).orEmpty() - name(id,turn)).apply()
        } else clear(null)
    }
    /** This phone is no longer connected to its Bob. */
    fun forgetAll() {
        val names = prefs.getStringSet("profiles",emptySet()).orEmpty()
        prefs.edit().clear().apply()
        if (names.isEmpty()) return
        if (!apart) return clear(null)
        for (name in names) runCatching { ProfileStore.getInstance().deleteProfile(name) }
            .onFailure { runCatching { clear(ProfileStore.getInstance().getOrCreateProfile(name)) } }
    }
    private fun clear(profile: Profile?) {
        (profile?.cookieManager ?: CookieManager.getInstance()).run { removeAllCookies(null); flush() }
        (profile?.webStorage ?: WebStorage.getInstance()).deleteAllData()
        (profile?.geolocationPermissions ?: GeolocationPermissions.getInstance()).clearAll()
    }
}

/** [single]: there is only one answer. [initial]: the website wants a text. */
internal class SiteAsk(val title: String, val text: String, val yes: String = "OK", val address: String = "", val single: Boolean = yes == "OK",
                       val initial: String? = null, val no: () -> Unit = {}, val act: (String) -> Unit = {})

/** A website that asks anew right after each answer would keep a person from the way out. From the third time on the question has one. */
internal class Nagging(private val now: () -> Long = android.os.SystemClock::elapsedRealtime) {
    private var answered = 0L
    private var times = 0
    fun again(): Boolean {
        times = if (answered > 0 && now()-answered < 3000) times+1 else 0
        return times >= 2
    }
    fun answered() { answered = now() }
}

internal const val AT_HOME = "This address is on your home network or on this phone. A website in Bob cannot go there."

/** A website of the Library while it is open. It has no way into the app: nothing here is ever offered to its scripts. */
@Stable
internal class SiteState(private val context: Context, app: RowData, private val sites: Sites, private val scope: CoroutineScope,
                         closed: Set<Pair<java.net.InetAddress,Int>>, start: String, private var dark: Boolean) {
    private val id = app.str("id")
    val name = app.str("name")
    val home = app.str("url")
    private val plain = webPlace(home)?.secure == false
    private val own = webPlace(home)?.takeIf { nearHost(it.host) }?.let { it.host to it.port }
    val gate = SiteGate(plain,own,closed)
    val frame = FrameLayout(context)
    private var main: WebView? = null
    private var over: WebView? = null
    private val views = mutableSetOf<WebView>() // Also the windows that nobody sees yet.
    private val nagging = Nagging()
    private var profile: Profile? = null
    private var upgraded = ""
    private var going = "" // The host that is being opened.
    private var failed = false // Until the person does something, only the notice is there.
    private var picking: ValueCallback<Array<Uri>>? = null
    var pick: (Intent) -> Unit = {}
    var gone = false
        private set

    var url by mutableStateOf(start)
        private set
    var progress by mutableIntStateOf(0)
        private set
    var problem by mutableStateOf("")
        private set
    /** The page under the notice is as it was. */
    var still by mutableStateOf(false)
        private set
    private var wanted = "" // What could not be opened here, for the browser.
    var ask by mutableStateOf<SiteAsk?>(null)
        private set
    /** The website asks again and again. */
    var nags by mutableStateOf(false)
        private set
    private val waiting = ArrayDeque<SiteAsk>()
    var shown by mutableStateOf(false)
        private set
    /** There is something to go back to. */
    var behind by mutableStateOf(false)
        private set
    private val top get() = over ?: main

    fun begin(to: String = url) {
        problem = ""
        failed = false
        shown = false
        behind = false
        going = webPlace(to)?.host.orEmpty()
        try {
            profile = sites.profile(id)
            main = view().also { frame.addView(it,LayoutParams.MATCH_PARENT,LayoutParams.MATCH_PARENT) }
        } catch (_: RuntimeException) { problem = "This phone could not open the website. Try again, or open it in your browser."; return }
        if (own == null && nearHost(going)) problem = AT_HOME else main?.loadUrl(to)
    }
    private fun leave() {
        picked(emptyList())
        frame.removeAllViews()
        (listOfNotNull(ask) + waiting).forEach { it.no() }
        waiting.clear()
        ask = null
        views.forEach { it.stopLoading(); it.destroy() }
        views.clear()
        over = null
        main = null
    }
    fun close() {
        gone = true
        (profile?.cookieManager ?: CookieManager.getInstance()).flush()
        leave()
        gate.close()
    }
    fun pause() { views.forEach(WebView::onPause); (profile?.cookieManager ?: CookieManager.getInstance()).flush() }
    fun resume() { views.forEach(WebView::onResume) }
    /** False when there is nothing to go back to. */
    fun back(): Boolean {
        val view = top ?: return false
        if (problem.isNotEmpty() && still) { problem = ""; return true }
        if (view.canGoBack()) { problem = ""; failed = false; view.goBack(); return true }
        if (over == null) return false
        problem = ""
        closeOver()
        return true
    }
    fun reload() {
        if (main == null || problem.isNotEmpty() && top?.url == null) { leave(); begin() }
        else { problem = ""; failed = false; top?.reload() }
    }
    fun forget() {
        main?.clearCache(true)
        leave()
        sites.forget(id)
        url = home
        begin()
    }
    fun browser(to: String = if (problem.isNotEmpty() && wanted.isNotEmpty()) wanted else url): Boolean {
        if (context.openBrowser(to)) return true
        show(SiteAsk("No browser","There is no browser on this device."))
        return false
    }

    /** A window that is not on the screen never gets to what is posted to it, and would go on for ever. */
    private fun end(view: WebView) {
        if (!views.remove(view)) return
        view.stopLoading()
        android.os.Handler(android.os.Looper.getMainLooper()).post { view.destroy() }
    }
    /** Nothing but the website itself, and [but], goes on. */
    private fun endWindows(but: WebView? = null) = views.filter { it !== main && it !== but }.forEach(::end)
    private fun closeOver(but: WebView? = null) {
        val view = over ?: return
        over = null
        failed = false
        frame.removeView(view)
        endWindows(but)
        url = main?.url ?: home
        behind = main?.canGoBack() == true
        main?.requestFocus()
    }

    private val theme get() = if (dark) android.R.style.Theme_Material_NoActionBar else android.R.style.Theme_Material_Light_NoActionBar
    /** The page stays as it is, with everything typed in it, and only changes its colours. */
    fun dark(now: Boolean) {
        if (now == dark) return
        dark = now
        for (view in views) { view.context.setTheme(theme); view.dispatchConfigurationChanged(context.resources.configuration) }
    }
    private fun view() = WebView(ContextThemeWrapper(context,theme)).apply {
        profile?.let { WebViewCompat.setProfile(this,it.name) }
        settings.apply {
            @Suppress("SetJavaScriptEnabled")
            javaScriptEnabled = true
            domStorageEnabled = true
            allowContentAccess = false
            allowFileAccess = false
            @Suppress("DEPRECATION")
            setAllowFileAccessFromFileURLs(false)
            @Suppress("DEPRECATION")
            setAllowUniversalAccessFromFileURLs(false)
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            setGeolocationEnabled(false)
            javaScriptCanOpenWindowsAutomatically = false
            setSupportMultipleWindows(true)
            useWideViewPort = true
            loadWithOverviewMode = true
            builtInZoomControls = true
            displayZoomControls = false
        }
        (profile?.serviceWorkerController ?: ServiceWorkerController.getInstance()).serviceWorkerWebSettings.apply {
            allowContentAccess = false
            allowFileAccess = false
        }
        WebViewCompat.addDocumentStartJavaScript(this,RESTRICT,setOf("*"))
        setDownloadListener { url,agent,about,mime,_ -> download(this,url,agent,about.orEmpty(),mime.orEmpty()) }
        webViewClient = Client()
        webChromeClient = Chrome()
        views += this
    }

    /** True when the web view must not go there. */
    private fun stops(view: WebView, req: WebResourceRequest): Boolean {
        val to = req.url.toString()
        val place = webPlace(to)
        when {
            place == null -> {
                val scheme = req.url.scheme.orEmpty().lowercase()
                if (scheme == "about" || !req.isForMainFrame && scheme in listOf("blob","data")) return false
                if (req.hasGesture() && scheme !in listOf("blob","data","file","content","javascript","filesystem","bob",""))
                    otherApp(to)
                return true
            }
            !req.isForMainFrame -> return false // The gate decides.
            nearHost(place.host) && own != place.host to place.port -> { stop(AT_HOME); return true }
            place.secure || plain -> { going = place.host; failed = false; return false }
            else -> {
                // Only an app that was saved with http may use it.
                val safe = "https" + to.drop(4)
                if (place.given && place.port != 80 || safe == upgraded)
                    stop("${siteName(to)} has no secure connection. You can open it in your browser.",to)
                else { upgraded = safe; going = place.host; view.loadUrl(safe) }
                return true
            }
        }
    }
    private fun otherApp(to: String) {
        val intent = runCatching { Intent.parseUri(to,Intent.URI_INTENT_SCHEME) }.getOrNull() ?: return
        val instead = intent.getStringExtra("browser_fallback_url")?.takeIf { webPlace(it) != null }
        val target = intent.`package`.orEmpty()
        if (target == context.packageName || intent.scheme.orEmpty() in listOf("file","content","bob")) return
        // Only to look at an address, and with nothing the question does not name.
        val clean = Intent(Intent.ACTION_VIEW,intent.data).addCategory(Intent.CATEGORY_BROWSABLE).setPackage(intent.`package`)
        question(SiteAsk("Open another app?","The website wants to open this address in another app on this device:","Open",
            listOf(intent.dataString ?: to,target).filter { it.isNotEmpty() }.joinToString("\n")) {
            try { context.startActivity(clean) }
            catch (_: RuntimeException) {
                if (instead != null) top?.loadUrl(instead)
                else show(SiteAsk("No app for this","No app on this device opens this address."))
            }
        })
    }
    private fun stop(why: String, to: String = "") {
        problem = why
        still = shown
        wanted = to
    }
    fun show(next: SiteAsk) {
        if (ask != null) { waiting += next; return }
        nags = nagging.again()
        ask = next
    }
    /** Null is a no. */
    fun answer(yes: String?) {
        val now = ask ?: return
        ask = null
        nagging.answered()
        waiting.removeFirstOrNull()?.let(::show)
        if (yes != null) now.act(yes) else now.no()
    }
    /** What the website wants and does not wait for. */
    private fun question(next: SiteAsk) { if (ask == null) show(next) }
    /** What a script of the page says or asks. The page stands still until the answer. */
    private fun says(view: WebView, from: String, message: String, result: JsResult, single: Boolean = false, yes: String = "OK", initial: String? = null): Boolean {
        val name = siteName(from.takeIf { webPlace(it) != null } ?: url)
        if (view !in views) result.cancel()
        else show(SiteAsk(name + if (single) " says" else " asks",message.take(5000),yes,"",single,initial,result::cancel) {
            if (result is JsPromptResult) result.confirm(it) else result.confirm()
        })
        return true
    }

    private fun download(view: WebView, from: String, agent: String, about: String, mime: String) {
        if (view !== main && view !== over) end(view)
        val file = URLUtil.guessFileName(from,about,mime)
        val place = webPlace(from)
        if (isProgram(file,mime)) return question(SiteAsk("$file was not saved","Bob does not download programs from a website. Use your browser for it.",
            "Open in browser") { browser() })
        if (place == null || !place.secure && !plain) return question(SiteAsk("$file was not saved",
            "This file can only be saved in your browser.","Open in browser") { browser() })
        question(SiteAsk("Download this file?","$file\nIt goes to the Downloads folder of this device.","Download",siteName(from)) {
            scope.launch {
                if (!withContext(Dispatchers.IO) { gate.allows(from) }) { show(SiteAsk("$file was not saved",AT_HOME)); return@launch }
                val request = DownloadManager.Request(Uri.parse(from)).setMimeType(mime.ifEmpty { null }).setTitle(file)
                    .addRequestHeader("User-Agent",agent)
                    .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                    .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS,file)
                (profile?.cookieManager ?: CookieManager.getInstance()).getCookie(from)?.let { request.addRequestHeader("Cookie",it) }
                runCatching { context.getSystemService(DownloadManager::class.java).enqueue(request) }
                    .onFailure { show(SiteAsk("$file was not saved","This device could not start the download.")) }
            }
        })
    }

    fun picked(files: List<Uri>) {
        val waiting = picking ?: return
        picking = null
        waiting.onReceiveValue(files.filter { it.scheme == "content" }.toTypedArray().ifEmpty { null })
    }
    fun picked(data: Intent?) = picked(data?.clipData?.uris() ?: listOfNotNull(data?.data))
    private fun ClipData.uris() = (0 until itemCount).mapNotNull { getItemAt(it).uri }

    private inner class Client : WebViewClient() {
        override fun shouldOverrideUrlLoading(view: WebView, req: WebResourceRequest) = window(view,req.url.toString()) || stops(view,req)
        override fun onPageStarted(view: WebView, to: String, icon: android.graphics.Bitmap?) {
            if (window(view,to)) view.stopLoading()
        }
        // Only an address that is really shown is named in the header.
        override fun doUpdateVisitedHistory(view: WebView, to: String, again: Boolean) {
            if (view !== top) return
            behind = over != null || view.canGoBack()
            if (!failed) url = to
        }
        override fun onPageCommitVisible(view: WebView, to: String) {
            if (failed || view !== top) return
            upgraded = ""
            problem = ""
            going = ""
            shown = true
        }
        override fun onReceivedError(view: WebView, req: WebResourceRequest, error: WebResourceError) {
            if (req.isForMainFrame && view === top) closed(req.url.toString())
        }
        // Without encryption the answer of the gate looks like one of the website.
        override fun onReceivedHttpError(view: WebView, req: WebResourceRequest, answer: WebResourceResponse) {
            if (req.isForMainFrame && view === top && gate.refused.containsKey(plainName(webPlace(req.url.toString())?.host.orEmpty()))) closed(req.url.toString())
        }
        private fun closed(to: String) {
            failed = true
            still = false
            val name = siteName(to)
            val why = gate.refused[plainName(webPlace(to)?.host.orEmpty())]
            wanted = if (why == "home" && own == null) "" else to
            problem = when (why) {
                "home" -> AT_HOME
                "name" -> "$name was not found. Check the address and your internet."
                "plain" -> "$name has no secure connection. You can open it in your browser."
                "silent" -> "$name does not answer. Try again in a moment."
                else -> "$name could not be opened."
            }
        }
        @android.annotation.SuppressLint("WebViewClientOnReceivedSslError")
        override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: android.net.http.SslError) {
            handler.cancel()
            if (view !== top || webPlace(error.url)?.host != going) return // A picture or an advert on the page.
            failed = true
            still = false
            wanted = error.url
            problem = "The secure connection of ${siteName(error.url)} is not in order, so Bob did not open it."
        }
        override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
            if (view === main || view === over) {
                leave()
                problem = "This website stopped working."
            } else { views -= view; view.destroy() }
            return true
        }
    }

    /** A new window: signing in opens over the website, the same site opens in place, anything else is a question. */
    private fun window(view: WebView, to: String): Boolean {
        if (view === main || view === over || to == "about:blank") return false
        if (signInPage(to)) {
            closeOver(view)
            over = view
            frame.addView(view,LayoutParams.MATCH_PARENT,LayoutParams.MATCH_PARENT)
            view.requestFocus()
            return false
        }
        if (webPlace(to) != null) {
            if (sameSite(to,main?.url ?: home)) main?.loadUrl(to)
            else question(SiteAsk("Open in your browser?","The website opens another one in a new window:","Open",to) { browser(to) })
        }
        end(view)
        return webPlace(to) != null
    }

    private inner class Chrome : WebChromeClient() {
        override fun onProgressChanged(view: WebView, now: Int) { if (view === top) progress = now }
        override fun onConsoleMessage(message: ConsoleMessage) = true
        override fun onPermissionRequest(request: PermissionRequest) = request.deny()
        override fun onGeolocationPermissionsShowPrompt(origin: String, answer: GeolocationPermissions.Callback) = answer.invoke(origin,false,false)
        override fun onShowFileChooser(view: WebView, answer: ValueCallback<Array<Uri>>, params: FileChooserParams): Boolean {
            picked(emptyList())
            picking = answer
            val intent = params.createIntent()
            if (params.mode == FileChooserParams.MODE_OPEN_MULTIPLE) intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE,true)
            try { pick(intent) } catch (_: ActivityNotFoundException) { picked(emptyList()) }
            return true
        }
        override fun onCreateWindow(view: WebView, dialog: Boolean, gesture: Boolean, result: android.os.Message): Boolean {
            if (!gesture) return false
            endWindows(over)
            val child = try { view() } catch (_: RuntimeException) { return false }
            (result.obj as WebView.WebViewTransport).webView = child
            result.sendToTarget()
            return true
        }
        override fun onCloseWindow(window: WebView) { if (window === over) closeOver() else if (window !== main) end(window) }
        override fun onJsAlert(view: WebView, url: String, message: String, result: JsResult) = says(view,url,message,result,true)
        override fun onJsConfirm(view: WebView, url: String, message: String, result: JsResult) = says(view,url,message,result)
        override fun onJsPrompt(view: WebView, url: String, message: String, initial: String?, result: JsPromptResult) =
            says(view,url,message,result,initial = initial.orEmpty())
        override fun onJsBeforeUnload(view: WebView, url: String, message: String, result: JsResult) =
            says(view,url,"Leave this page? What you typed there may be lost.",result,yes = "Leave")
    }
}
