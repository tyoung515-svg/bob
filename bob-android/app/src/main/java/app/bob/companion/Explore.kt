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
import app.bob.companion.link.id
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import java.time.*
import java.time.format.DateTimeFormatter

import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.draw.clip
import java.util.Base64

@Composable private fun Section(name: String,action: String = "",click: () -> Unit = {}) {
    Row(Modifier.fillMaxWidth().heightIn(min = 44.dp),verticalAlignment = Alignment.CenterVertically) {
        Text(name,Modifier.weight(1f).semantics { heading() },style = MaterialTheme.typography.titleMedium)
        if (action.isNotBlank()) LinkButton(action,click)
    }
}
private fun RowData.openLabel() = when {
    opens() -> "Open"
    str("opens") == "pc" -> "Opens on your PC"
    else -> "Nothing to open yet"
}
@Composable private fun Cover(w: WorkStore,app: RowData,width: Dp) {
    val sha = app.str("picture_sha256")
    val path = "/library/${pathId(app.str("id"))}/picture"
    val connected = w.client.connected()
    val picture by key(path,sha) { produceState<android.graphics.Bitmap?>(null,connected) {
        if (sha.isEmpty()) return@produceState
        val data = w.picture(path,sha)
        if (data != null) value = withContext(Dispatchers.Default) {
            runCatching { val bytes = Base64.getDecoder().decode(data.str("bytes_b64")); decodePicture(bytes,512) }.getOrNull()
        }
    } }
    Box(Modifier.width(width).aspectRatio(118f/141).clip(MaterialTheme.shapes.large)
        .background(style.color("raised")).border(1.dp,style.color("line"),MaterialTheme.shapes.large),contentAlignment = Alignment.Center) {
        // The whole width of the page. A tall one shows its top, a wide one stands in the middle, clear of the round corners.
        picture?.let {
            val tall = it.width*141 <= it.height*118
            Image(it.asImageBitmap(),null,Modifier.fillMaxSize(),if (tall) Alignment.TopCenter else Alignment.Center,ContentScale.FillWidth)
        }
            ?: Glyph(app.str("icon").ifBlank { "window" },style.muted,minOf(width / 2,34.dp))
    }
}
@Composable fun ProjectPage(session: Session,p: RowData,agents: List<Agent>,tasks: List<RowData>,go: (String) -> Unit) {
    val w = session.client.work
    val s = style
    val write = w.canWrite()
    val pid = p.str("id")
    val app = p.obj("app")
    val all = (if (w.pages["/tasks"]!=null) tasks.filter { it.str("project_id")==pid } else p.items("task_items"))
    val open = all.filter { it.str("done_at").isBlank() }
    var show by rememberSaveable { mutableStateOf(false) }
    var allChats by rememberSaveable { mutableStateOf(false) }
    val chats by w.client.conversations.collectAsState()
    val files = p.obj("files")
    val online = w.client.connected()
    LazyColumn(contentPadding = PaddingValues(horizontal = 16.dp)) {
        item {
            Row(Modifier.padding(vertical = 5.dp),verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                val stage = s.word("board." + p.stage())
                if (write) Choice("$stage  ⌄",false) { w.move = p.with("form" to formId()) } else Small(stage)
                Column(Modifier.weight(1f)) {
                    if (p.dueDate(true).isNotEmpty()) Small(p.dueDate(true),color = if (p.dueDate().startsWith("Late")) s.color("danger") else s.muted)
                    if (all.isNotEmpty()) Small("${all.size-open.size} of ${all.size} tasks done")
                    if (!write && p.priorityWords().isNotEmpty()) Small(p.priorityWords())
                }
            }
            if (write) PriorityRow(w,p)
        }
        if (p.needs()) item { LinkButton("Needs you") { w.requestFor(session,p,go) } }
        if (app.isNotEmpty()) item {
            val open = rememberOpener(w)
            Panel {
                Row(verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    Cover(w,app,44.dp)
                    Column(Modifier.weight(1f)) {
                        Text(app.str("name"),fontWeight = FontWeight.Medium)
                        Small(if (app.isSite()) siteName(app.str("url")) else if (app.opens()) "App" else app.openLabel())
                    }
                    if (app.opens() && (online || app.isSite() || w.typed[app.id()]!=null)) Choice("Open",false,touch = Phone.tap) { open(app) }
                }
                FoundAddress(w,app)
            }
        }
        if (all.isEmpty()) item {
            Section("Tasks","") {}
            Small(when { "/tasks" in w.pages || "task_items" in p -> "No tasks yet."; "/tasks" in w.errors -> "Could not load your tasks."; else -> "Loading" })
        }
        else item { Section("Tasks",if (show) "Open ${open.size}" else "All ${all.size}") { show = !show } }
        items(if (show) all else open) { TaskRow(session,it,go) }
        if (write) item { LinkButton("+ Task") { w.edit("tasks",project = pid) } }
        item { Section(s.title("agents"),if (online) s.word("thread.new") else "") { session.newProject = pid; session.newChat = true } }
        val rows = if (allChats) chats.filter { it.projectId==pid } else p.items("chats").map { it.conversation() }
        items(rows) { chat ->
            val data = row("conversation_id" to chat.id)
            WorkRow(chat.title,when(chat.activity) {
                "working" -> "Working · " + chat.note
                "needs_you" -> "Needs you · " + chat.note
                else -> chat.preview
            },if (chat.updatedAt!=0L) clockText(chat.updatedAt) else "",{
                if (chat.activity=="needs_you") w.requestFor(session,data,go) else go("conversation:" + chat.id)
            },leading = { agents.find { it.id==chat.agent }?.let { Disc(it,36.dp,chat.activity) } })
        }
        if (!allChats && p.num("conversation_count")>rows.size) item { LinkButton("All chats") { allChats = true } }
        item { Section("Files",if (files.isNotEmpty() && online && w.client is RealBob) "All files" else "") {
            w.file = row("attachment_id" to files["attachment_id"],"dir" to true,"name" to "Files","path" to "")
        } }
        if (files.items("items").isEmpty()) item { Small("No files here yet.") }
        items(files.items("items").distinctBy { it.str("path") }) { FileRow(w,files.str("attachment_id"),it) }
    }
}
@Composable fun FileRow(w: WorkStore,root: String,file: RowData) {
    val time = file.time("modified_at")
    val click: (() -> Unit)? = if (!w.client.connected()) null else ({ w.file = file.with("attachment_id" to root) })
    WorkRow(file.str("name"),time = if (time>0) clockText(time) else "",click = click,
        leading = { Glyph(if (file.flag("dir")) "folder" else "file",style.muted,19.dp) })
}

@Composable fun ExplorePage(session: Session,library: List<RowData>,projects: List<RowData>,agents: List<Agent>,query: String,go: (String) -> Unit) {
    val w = session.client.work
    val s = style
    val write = w.canWrite()
    val connected = w.client.connected()
    val apps = library.filter { it.str("kind")!="workflow" && it.str("name").contains(query,true) }
    val extras = extensions(s.doc).filter { it.str("title").contains(query,true) }
    val found = projects.filter { it.str("name").contains(query,true) }
    var filter by rememberSaveable { mutableStateOf("all") }
    BackHandler(filter!="all") { filter = "all" }
    val labels = listOf("apps","extensions","projects")
    Column {
        Row(Modifier.padding(horizontal = 16.dp).horizontalScroll(rememberScrollState()),horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            for (k in listOf("all")+labels) Choice(if (k=="all") "All" else s.word("library.$k").removeSuffix(" to Bob"),filter==k) { filter = k }
        }
        if (filter in listOf("all","apps")) w.typed.deleted.take(3).forEach { key(it.id) { DeletedApp(w,it) } }
        // The app that was opened last comes first. The row shows it.
        val row = rememberLazyListState()
        val first = apps.firstOrNull()?.id().orEmpty()
        var shown by rememberSaveable { mutableStateOf(first) }
        LaunchedEffect(first) { if (first != shown) { row.scrollToItem(0); shown = first } }
        key(filter) { BoxWithConstraints {
            val room = maxWidth - 32.dp
            LazyColumn(contentPadding = PaddingValues(horizontal = 16.dp)) {
                fun group(k: String,size: Int) {
                    item { Section(s.word("library.$k"),if (filter=="all" && size>0) "All $size" else "") { filter = k } }
                    if (size==0) item { Small(if (query.isBlank()) "Nothing here yet." else "No matches.") }
                }
                if (filter in listOf("all","apps")) {
                    group("apps",apps.size)
                    if (filter=="apps") {
                        val count = tilesAcross(room.value,s.text.large)
                        val width = (room-10.dp*(count-1))/count
                        items(apps.chunked(count)) { row ->
                            Row(Modifier.padding(bottom = 10.dp),horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                                row.forEach { AppTile(session,it,width,connected,go) }
                            }
                        }
                    } else item {
                        LazyRow(state = row,horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            items(apps,key = { it.id() }) { AppTile(session,it,118.dp,connected,go) }
                        }
                    }
                }
                if (filter in listOf("all","extensions")) {
                    group("extensions",extras.size)
                    items(if (filter=="all") extras.take(2) else extras) { ext ->
                        val id = ext.str("id")
                        val kind = ext.str("kind")
                        val by = ext.str("by")
                        val click: (() -> Unit)? = if (!ext.flag("on") || kind=="tile") null else ({
                            go((if (kind=="page") "page:" else "action:") + id)
                        })
                        WorkRow(ext.str("title"),"A $kind" + if (by.isNotBlank()) ", made by $by" else "",click = click,
                            leading = { Glyph(ext.str("icon"),s.muted) },trailing = {
                                Switch(ext.flag("on"),{ on ->
                                    val key = ext.str("in").substringAfter('.')
                                    val doc = if (key=="tiles") s.doc.obj("home") else s.doc
                                    val array = JsonArray(doc.items(key).map { if (it.str("id")==id) it.with("hidden" to !on) else it })
                                    val patch = field(key,array)
                                    session.workScope.launch {
                                        w.client.saveLook(if (key=="tiles") field("home",patch) else patch,"Changed " + ext.str("title"))
                                    }
                                },Modifier.semantics { contentDescription = "Show " + ext.str("title") },enabled = connected,
                                    colors = SwitchDefaults.colors(checkedTrackColor = s.color("action"),checkedThumbColor = s.color("actionInk")))
                            })
                    }
                }
                if (filter in listOf("all","projects")) {
                    group("projects",found.size)
                    items(if (filter=="all") found.take(2) else found) { p ->
                        WorkRow(p.str("name"),s.word("board." + p.stage()) + " · " + p.num("conversation_count") + (if (p.num("conversation_count")==1) " chat" else " chats"),
                            click = { go("project:" + p.str("id")) },trailing = {
                                Row { p.people(agents).forEach { Disc(it,28.dp) } }
                            })
                        if (p.dueDate().isNotEmpty()) Small(p.dueDate(),color = if (p.dueDate().startsWith("Late")) s.color("danger") else s.muted)
                        if (p.needs()) LinkButton("Needs you") { w.requestFor(session,p,go) }
                    }
                    if (write) item { LinkButton("+ Add a project") { w.edit("projects") } }
                }
            }
        } }
    }
}

/** Three in a row on a phone, two with large text, and more of the same size where there is room. */
internal fun tilesAcross(room: Float, large: Boolean) = maxOf(if (large) 2 else 3,((room+10)/(if (large) 180 else 150)).toInt())
@Composable private fun AppTile(session: Session,app: RowData,width: Dp,connected: Boolean,go: (String) -> Unit) {
    val w = session.client.work
    val open = rememberOpener(w)
    val sites = rememberSites(w.client)
    // A website needs only the internet, and a page that was open before is also on this device.
    val enabled = connected || app.needs() || app.isSite() || w.typed[app.id()]!=null
    Column(Modifier.width(width).combinedClickable(enabled = enabled,
        onLongClickLabel = "More about this app",onLongClick = if (app.knowsPages()) ({ w.about = app }) else null) {
        when {
            app.needs() -> w.requestFor(session,app,go)
            app.opens() -> open(app)
            app.knowsPages() -> w.about = app
            else -> w.message = app.openLabel()
        }
    }) {
        Cover(w,app,width)
        Text(app.str("name"),Modifier.padding(top = 5.dp),style = MaterialTheme.typography.titleMedium,maxLines = 2,overflow = TextOverflow.Ellipsis)
        Tiny(when {
            app.needs() -> "Needs you"
            app.obj("activity").str("is")=="working" -> "Being changed"
            !app.opens() -> if (app.str("found_url").isNotBlank()) "Has a web address" else app.openLabel()
            app.isSite() && sites.inBrowser(app.id()) -> "In your browser"
            app.time("used_at")>0 -> "Used " + clockText(app.time("used_at"))
            app.isSite() -> siteName(app.str("url"))
            else -> "Ready"
        })
    }
}

/** It is not in the list any more, but this device still has something that was typed in it. */
@Composable private fun DeletedApp(w: WorkStore, page: Typed) {
    var ask by rememberSaveable(page.id) { mutableStateOf(false) }
    Small("“${page.name}” was deleted. What you typed is still on this device.",Modifier.padding(horizontal = 16.dp).padding(top = 10.dp),style.ink)
    FlowRow(Modifier.padding(start = 4.dp)) {
        LinkButton("Show") { w.preview = row("id" to page.id,"name" to page.name) }
        LinkButton("Throw away") { ask = true }
    }
    if (ask) AlertDialog(onDismissRequest = { ask = false },title = { Text("Throw away your text?") },
        text = { Text("What you typed in “${page.name}” and Bob does not have yet is then gone.") },
        confirmButton = { LinkButton("Throw away") { ask = false; w.typed.drop(page.id) } },
        dismissButton = { LinkButton("Cancel") { ask = false } })
}
/** An older record: the link stands only in its text. */
@Composable private fun FoundAddress(w: WorkStore, app: RowData) {
    val found = app.str("found_url")
    if (found.isBlank() || app.opens()) return
    Small("This app has a web address in its text: ${siteName(found)}")
    if (w.canWrite()) Box(Modifier.offset(x = (-12).dp)) {
        LinkButton("Use this address") {
            w.about = null
            w.change("/library/${pathId(app.id())}","PATCH",row("url" to found,"revision" to app["revision"]),"${app.str("name")} opens ${siteName(found)} now")
        }
    }
}
@Composable fun AppSheet(w: WorkStore, app: RowData, go: (String) -> Unit) {
    val open = rememberOpener(w)
    val sites = rememberSites(w.client)
    val close = { w.about = null }
    val browser = sites.inBrowser(app.id())
    Sheet(app.str("name"),close,if (app.isSite()) siteName(app.str("url")) else "") {
        if (app.str("summary").isNotBlank()) Text(app.str("summary"))
        if (!app.opens() && app.str("found_url").isBlank())
            Small(if (app.str("opens")=="pc") "This app opens on your PC." else "This app has no page and no web address yet.")
        FoundAddress(w,app)
        if (app.isSite()) FlowRow(Modifier.padding(vertical = 6.dp),horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Choice("Opens in Bob",!browser,touch = Phone.tap) { sites.inBrowser(app.id(),false) }
            Choice("Opens in my browser",browser,touch = Phone.tap) { sites.inBrowser(app.id(),true) }
        }
        FlowRow(Modifier.offset(x = (-12).dp)) {
            if (app.opens()) LinkButton("Open") { close(); open(app) }
            if (w.canWrite()) LinkButton("Edit") { close(); w.edit("library",app) }
            if (app.str("project_id").isNotBlank()) LinkButton("Open project") { close(); go("project:" + app.str("project_id")) }
        }
    }
}
