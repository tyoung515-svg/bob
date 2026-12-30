package app.bob.companion

import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.webkit.WebViewFeature
import app.bob.companion.look.*
import kotlinx.coroutines.*
import java.time.Instant

internal fun RowData.isSite() = str("url").isNotBlank()
/** This Bob keeps websites and pages. An older one does not know these fields. */
internal fun RowData.knowsPages() = "url" in this
internal fun RowData.opens() = isSite() || str("opens") == "anywhere"
internal fun chatTitle(name: String) = "App · $name".let { it.take(it.offsetByCodePoints(0,minOf(120,it.codePointCount(0,it.length)))) }
/** The app a chat is about: the one in its title, else the only one of its project. The server decides the same way. */
internal fun List<RowData>.of(chat: Conversation): RowData? {
    val named = filter { chatTitle(it.str("name")).trimEnd() == chat.title.trimEnd() }
    val app = named.singleOrNull() ?: filter { chat.projectId.isNotBlank() && it.str("project_id") == chat.projectId }.singleOrNull()
    return app?.takeIf { it.knowsPages() && it.opens() }
}

@Composable internal fun rememberSites(client: BobClient): Sites {
    val context = LocalContext.current
    return remember(client) { Sites(context,(client as? RealBob)?.link?.device ?: "sample") }
}
/** One tap: inside Bob, or in the browser where the person has chosen that. */
@Composable internal fun rememberOpener(w: WorkStore): (RowData) -> Unit {
    val context = LocalContext.current
    val sites = rememberSites(w.client)
    return { app ->
        w.chosen = empty
        if (app.isSite() && sites.inBrowser(app.str("id"))) {
            if (context.openBrowser(app.str("url"))) w.chosen = app else w.message = "There is no browser on this device."
        } else w.preview = app
    }
}
/** "Always in my browser" can be taken back where it shows. */
@Composable internal fun InBrowserNote(w: WorkStore) {
    val app = w.chosen.takeIf { it.isNotEmpty() } ?: return
    val sites = rememberSites(w.client)
    Surface(Modifier.padding(horizontal = 10.dp,vertical = 6.dp).fillMaxWidth(),shape = MaterialTheme.shapes.large,
        color = style.color("raised"),contentColor = style.ink,shadowElevation = 5.dp) {
        Row(Modifier.heightIn(min = Phone.tap).padding(start = Phone.gutter),verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Small("${app.str("name")} opened in your browser, as you chose.",Modifier.padding(top = 8.dp),style.ink)
                Box(Modifier.offset(x = (-12).dp)) {
                    LinkButton("Open in Bob instead") { sites.inBrowser(app.str("id"),false); w.chosen = empty; w.preview = app }
                }
            }
            IconAction("close","Dismiss",Phone.tap) { w.chosen = empty }
        }
    }
}

/** [close] is there when the website keeps asking: it ends the website, whatever it wants. */
@Composable private fun Question(ask: SiteAsk, name: String, close: (() -> Unit)?, answer: (String?) -> Unit) {
    var text by remember(ask) { mutableStateOf(ask.initial.orEmpty()) }
    AlertDialog(onDismissRequest = { answer(null) },
        title = { Text(ask.title) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()),verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(ask.text)
                if (ask.address.isNotEmpty()) Small(ask.address.take(2000),color = style.ink)
                if (ask.initial != null) Entry(text,{ text = it },"Your answer")
            }
        },
        confirmButton = { LinkButton(ask.yes) { answer(text) } },
        dismissButton = {
            FlowRow {
                if (close != null) LinkButton("Close $name",close)
                if (!ask.single) LinkButton("Cancel") { answer(null) }
            }
        })
}

@Composable internal fun SitePage(session: Session, app: RowData, agents: List<Agent>, go: (String) -> Unit) {
    val w = session.client.work
    val s = style
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val sites = rememberSites(w.client)
    val id = app.str("id")
    val write = w.canWrite()
    val close = { w.preview = null }
    val supported = remember {
        WebViewFeature.isFeatureSupported(WebViewFeature.PROXY_OVERRIDE) && WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)
    }
    // After a change of the text size the website opens where it was.
    var last by rememberSaveable(id) { mutableStateOf(app.str("url")) }
    val dark = s.color("canvas").luminance() < .18f
    val site = remember(id) {
        SiteState(context,app,sites,scope,(w.client as? RealBob)?.link?.serverAddresses().orEmpty(),last,dark)
    }
    LaunchedEffect(site) { snapshotFlow { site.url }.collect { last = it } }
    val files = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { site.picked(it.data) }
    SideEffect { site.pick = files::launch; site.dark(dark) }
    DisposableEffect(site) {
        if (supported) context.leadWeb(site.gate.port) { if (!site.gone) site.begin() }
        onDispose {
            site.close()
            if (supported) context.leadWeb()
        }
    }
    LifecycleResumeEffect(site) {
        site.resume()
        onPauseOrDispose { site.pause() }
    }
    LaunchedEffect(id,write) {
        if (write && w.client is RealBob) try { w.request("/library/${pathId(id)}","PATCH",row("used_at" to Instant.now())) }
        catch (_: Exception) { ensureActive() } // Only the order of the list depends on it.
    }
    fun always() { if (site.browser(site.home)) { sites.inBrowser(id,true); close() } }
    fun ask() {
        val chat = w.client.conversations.value.find { it.title == chatTitle(app.str("name")) && !it.archived }
        val text = "About ${app.str("name")} (${site.url.substringBefore('?').substringBefore('#')}): "
        fun start(to: String) {
            if (((w.client as? RealBob)?.drafts?.value?.get(to) ?: session.draft(to)).isBlank()) session.type(to,text)
            close()
            go("conversation:$to")
        }
        if (chat != null) start(chat.id)
        else session.startChat((agents.find { it.id == "assistant" } ?: agents.firstOrNull() ?: return).id,app.str("project_id"),"library",::start)
    }
    BackHandler { if (!site.back()) close() }
    site.ask?.let { Question(it,app.str("name"),close.takeIf { site.nags },site::answer) }

    var menu by remember { mutableStateOf(false) }
    val place = webPlace(site.url)
    Row(Modifier.fillMaxWidth().heightIn(min = 54.dp).padding(start = Phone.gutter),verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f).padding(vertical = 4.dp)) {
            Text(app.str("name"),Modifier.semantics { heading() },style = MaterialTheme.typography.titleMedium,maxLines = 1,overflow = TextOverflow.Ellipsis)
            Row(Modifier.semantics(mergeDescendants = true) {},verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                // Nothing is called secure before the page is there.
                if (place?.secure == true && site.shown && site.problem.isEmpty()) Box(Modifier.semantics { contentDescription = "Secure connection to" }) { Glyph("lock",s.muted,13.dp) }
                else if (place?.secure == false) Tiny("not secure",color = s.color("danger"))
                // The end of a long name says whose site it is.
                Text(siteName(site.url),color = s.muted,style = MaterialTheme.typography.labelSmall,maxLines = 1,overflow = TextOverflow.StartEllipsis)
            }
        }
        IconAction("left","Back in the website",Phone.tap,site.behind) { site.back() }
        IconAction("reload","Reload",Phone.tap) { site.reload() }
        Box {
            IconAction("more","Website menu",Phone.tap) { menu = true }
            DropdownMenu(menu,{ menu = false }) {
                @Composable fun item(label: String, act: () -> Unit) = DropdownMenuItem({ Text(label) },{ menu = false; act() })
                item("Open in browser") { site.browser() }
                item("Always open in my browser",::always)
                item("Forget sign-ins") {
                    site.show(if (sites.apart) SiteAsk("Forget the sign-ins?","${app.str("name")} forgets who you are on this device. You then sign in again.","Forget") { site.forget() }
                        else SiteAsk("Forget all sign-ins?","On this device all websites in Bob share one place for their sign-ins. This forgets the sign-ins of all of them.","Forget all") { site.forget() })
                }
                item("Ask Bob about this",::ask)
                if (write && app.knowsPages()) item("Edit app") { close(); w.edit("library",app) }
                if (app.str("project_id").isNotBlank()) item("Open project") { close(); go("project:" + app.str("project_id")) }
            }
        }
        IconAction("close","Close ${app.str("name")}",Phone.tap,close)
    }
    Box(Modifier.fillMaxWidth().height(2.dp)) {
        if (site.problem.isEmpty() && (site.progress in 1..99 || !site.shown && supported))
            LinearProgressIndicator({ site.progress.coerceAtLeast(5)/100f },Modifier.fillMaxSize(),drawStopIndicator = {})
        else HorizontalDivider(Modifier.align(Alignment.BottomCenter),color = s.color("line"),thickness = Dp1)
    }
    var quiet by remember(site) { mutableStateOf(false) }
    if (refusesSignIn(site.url) && !quiet) Column(Modifier.fillMaxWidth().background(s.color("raised")).padding(start = Phone.gutter)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Small("This sign-in is often refused inside other apps. If it does not work, open ${app.str("name")} in your browser.",Modifier.weight(1f).padding(vertical = 8.dp),s.ink)
            IconAction("close","Close this line",Phone.tap) { quiet = true }
        }
        FlowRow(Modifier.offset(x = (-12).dp)) {
            LinkButton("Open in browser") { site.browser(site.home) }
            LinkButton("Always for this app",::always)
        }
    }
    Box(Modifier.fillMaxSize()) {
        if (!supported) Notice("Update Android System WebView to open websites inside Bob.",{ site.browser() })
        else {
            AndroidView({ site.frame },Modifier.fillMaxSize())
            if (site.problem.isNotEmpty()) Notice(site.problem,{ site.browser() },if (site.still) "Go back" else "Try again") { if (site.still) site.back() else site.reload() }
            else if (!site.shown) Box(Modifier.fillMaxSize().background(s.color("canvas")).padding(Phone.gutter)) { Small("Opening ${app.str("name")}") }
        }
    }
}
private val Dp1 = 1.dp
@Composable private fun Notice(text: String, browser: () -> Unit, label: String = "", again: () -> Unit = {}) {
    Column(Modifier.fillMaxSize().background(style.color("canvas")).verticalScroll(rememberScrollState()).padding(Phone.gutter)) {
        Text(text)
        FlowRow(Modifier.offset(x = (-12).dp)) {
            if (label.isNotEmpty()) LinkButton(label,again)
            LinkButton("Open in browser",browser)
        }
    }
}
