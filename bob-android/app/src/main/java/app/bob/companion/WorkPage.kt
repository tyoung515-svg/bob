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
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.*
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.*
import app.bob.companion.link.id
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import java.time.*
import java.time.format.DateTimeFormatter

@Composable fun WorkStore.mayEdit(): Boolean = client !is RealBob || client.link.role.collectAsState().value == "approve"
@Composable fun WorkStore.canWrite(): Boolean = client.connected() &&
    (client !is RealBob || client.link.role.collectAsState().value == "approve")

@Composable fun WorkRow(title: String, note: String = "", time: String = "", click: (() -> Unit)? = null,
    leading: @Composable (() -> Unit)? = null, trailing: @Composable (() -> Unit)? = null,
    gap: Dp = style.gap) {
    val s = style
    Column {
        Row(Modifier.fillMaxWidth().then(if (click == null) Modifier else Modifier.clickable(onClick = click))
            .heightIn(min = if (note.isBlank()) Phone.touch else 48.dp),
            horizontalArrangement = Arrangement.spacedBy(gap),verticalAlignment = Alignment.CenterVertically) {
            leading?.invoke()
            Column(Modifier.weight(1f).padding(vertical = 3.dp)) {
                if (s.text.large && time.isNotBlank()) Tiny(time)
                Text(title)
                if (note.isNotBlank()) Small(note)
            }
            if (!s.text.large && time.isNotBlank()) Tiny(time)
            trailing?.invoke()
        }
        HorizontalDivider(color = s.color("line"),thickness = Dp.Hairline)
    }
}
@Composable fun ActivityNote(label: String, detail: String, color: Color) {
    val s = style
    Text(buildAnnotatedString {
        withStyle(SpanStyle(color = color,fontWeight = if (color==s.muted) null else FontWeight.Medium)) { append(label) }
        if (detail.isNotBlank()) append(" · $detail")
    },color = s.muted,style = MaterialTheme.typography.bodySmall)
}

@Composable fun Tiny(text: String, modifier: Modifier = Modifier, color: Color = style.faint) {
    Text(text,modifier,color = color,style = MaterialTheme.typography.labelSmall)
}
fun clockPattern(choice: String, context: android.content.Context) = when (choice) {
    "12" -> "h:mm a"
    "24" -> "HH:mm"
    else -> if (android.text.format.DateFormat.is24HourFormat(context)) "HH:mm" else "h:mm a"
}
@Composable fun clockPattern() = clockPattern(style.doc.obj("thread").str("clock"),LocalContext.current)
@Composable fun TimeOfDay(instant: Instant, modifier: Modifier = Modifier, color: Color = style.muted) {
    val format = clockPattern()
    Tiny(instant.atZone(ZoneId.systemDefault()).format(DateTimeFormatter.ofPattern(format)),modifier,color)
}

fun RowData.needs() = obj("activity").str("is") == "needs_you" || str("state") in listOf("needs_you","waiting")
fun WorkStore.requestFor(session: Session, item: RowData, go: (String) -> Unit) {
    val chat = item.obj("activity").str("conversation_id",item.str("conversation_id"))
    val id = item.str("proposal_id",item.str("id"))
    session.card = client.waiting.value.find { it.source.id() == id }?.key
        ?: client.waiting.value.find { chat.isNotBlank() && it.conversation == chat }?.key.orEmpty()
    session.decision = ""
    detail = null
    go("needs")
}

@Composable fun WorkFeedback(session: Session, go: (String) -> Unit) {
    val work = session.client.work
    val step = work.undo
    val pending = work.pending
    val write = work.canWrite()
    val at = step.id("at").toLongOrNull() ?: 0L
    val take = session.takeBack
    val newest = maxOf(at,work.messageAt,session.takeBackAt)
    val now = System.currentTimeMillis()
    LaunchedEffect(at,work.messageAt,session.takeBackAt) {
        if (at<newest) work.hideUndo(step)
        if (work.messageAt<newest && pending.isEmpty()) work.message = ""
        if (session.takeBackAt<newest) session.takeBack = null
    }
    LaunchedEffect(step) {
        if (step.isNotEmpty()) { delay(at+12000-System.currentTimeMillis()); work.hideUndo(step) }
    }
    LaunchedEffect(take) {
        if (take!=null) { delay(session.takeBackAt+12000-System.currentTimeMillis()); session.takeBack = null }
    }
    LaunchedEffect(work.messageAt,pending) {
        if (pending.isEmpty() && work.message.isNotEmpty()) {
            delay(work.messageAt+4000-System.currentTimeMillis())
            work.message = ""
        }
    }
    if (work.editor == null && work.run == null && work.move == null) {
        val action = when {
            session.undo!=null -> session.undo!!.second to session::undoSuggestion
            take!=null && session.takeBackAt==newest && now<newest+12000 -> take.first to { session.takeBack = null; take.second() }
            at==newest && now<at+12000 && write && !work.busy -> step.str("label") to { work.undo(step) }
            else -> null
        }
        if (action!=null || work.message.isNotEmpty() || pending.isNotEmpty() && !work.busy) {
            Surface(Modifier.padding(horizontal = 10.dp,vertical = 6.dp).fillMaxWidth(),shape = MaterialTheme.shapes.large,
                color = style.color("raised"),contentColor = style.ink,shadowElevation = 5.dp) {
                if (action==null || pending.isNotEmpty()) WorkStatus(work)
                else Row(Modifier.heightIn(min = Phone.touch).padding(start = Phone.gutter),verticalAlignment = Alignment.CenterVertically) {
                    Small(action.first,Modifier.weight(1f),style.ink,true)
                    LinkButton("Undo",action.second)
                }
            }
        }
    }
    work.editor?.let { key(it.str("form")) { EditWork(work,it,go) } }
    work.move?.let { MoveSheet(work,it) }
    work.run?.let { RunSheet(work,it) }
    work.about?.let { AppSheet(work,it,go) }
    InBrowserNote(work)
    work.detail?.let { data ->
        Sheet(data.str("title"),{ work.detail = null }) {
            if (data.str("text").isNotBlank()) Text(data.str("text"))
            WorkLinks(work,data,go) { work.detail = null }
        }
    }
    if (work.conflict != null) AlertDialog(onDismissRequest = {},title = { Text("This was changed on another device.") },
        text = { ConflictText(work) },
        dismissButton = { LinkButton("Keep the new one") { work.dismiss(); work.active.forEach { work.load(it) } } },
        confirmButton = { if (write) LinkButton("Use mine",work::useMine) })
}
@Composable fun WorkStatus(w: WorkStore) {
    val write = w.canWrite()
    if (w.busy) LinearProgressIndicator(Modifier.fillMaxWidth())
    else if (w.message.isNotEmpty() || w.pending.isNotEmpty()) {
        if (w.pending.isNotEmpty() && LocalDensity.current.fontScale>1.25f) {
            Column(Modifier.fillMaxWidth().padding(horizontal = 10.dp,vertical = 4.dp)) {
                Small(w.message.ifBlank { "Check the last change." })
                FlowRow {
                    if (write) LinkButton("Try again",w::retry)
                    LinkButton("Dismiss",w::dismiss)
                }
            }
        } else Row(Modifier.fillMaxWidth().padding(horizontal = 10.dp),verticalAlignment = Alignment.CenterVertically) {
            Small(w.message.ifBlank { "Check the last change." },Modifier.weight(1f))
            if (w.pending.isNotEmpty() && write) LinkButton("Try again",w::retry)
            if (w.pending.isNotEmpty()) LinkButton("Dismiss",w::dismiss)
            else IconAction("close","Dismiss") { w.message = "" }
        }
    }
}
internal fun RowData.workLinks(draft: RowData?, offers: List<String>): Map<String,String> = buildMap {
    val project = draft?.str("project") ?: str("project_id")
    val chat = draft?.str("chat") ?: str("conversation_id",obj("activity").str("conversation_id"))
    if (project.isNotBlank() && "projects.get" in offers) put("Open project","project:$project")
    if (chat.isNotBlank()) put("Open chat","conversation:$chat")
}

@Composable fun WorkLinks(work: WorkStore, data: RowData, go: (String) -> Unit, draft: RowData? = null, close: () -> Unit) {
    val offers by work.available.collectAsState()
    FlowRow {
        data.workLinks(draft,offers).forEach { (label,target) -> LinkButton(label) { close(); go(target) } }
    }
}

@Composable fun WorkPage(session: Session, route: String, agents: List<Agent>, more: List<String>, go: (String) -> Unit, back: () -> Unit) {
    val client = session.client
    val w = client.work
    val s = style
    val write = w.canWrite()
    val connected = client.connected()
    val offers by w.available.collectAsState()
    val project = route.startsWith("project:")
    val pid = route.substringAfter(':',"")
    val projects by client.projects.collectAsState()
    var menu by remember { mutableStateOf(false) }
    // A notification opens the day even when this tab last showed search results.
    val visit = if (route == "tasks") w.reminderVisit else 0
    var search by key(visit) { rememberSaveable { mutableStateOf(false) } }
    var query by key(visit) { rememberSaveable { mutableStateOf("") } }
    val date = w.selected
    val month = w.month && route == "tasks"
    val first = date.withDayOfMonth(1).weekStart()
    val paths = remember(route,date,month,w.zone,offers) {
        when {
            project -> listOf(projectPath(pid),"/tasks")
            route == "library" -> listOf("/library","/projects")
            route == "tasks" -> listOf(if (month) calendarPath(first,first.plusDays(41)) else todayPath(date))
            else -> listOf("/projects","/tasks")
        }.filterNot { it == "/tasks" && "tasks.list" !in offers || it == "/projects" && "projects.list" !in offers }
    }
    val path = paths.first()
    val cached = w.calendarCopy
    val page = w.pages[path]
    val data = page?.takeUnless { !connected && w.useSavedCalendar(path) } ?:
        if (route=="tasks" && (cached.isNotEmpty() || !connected || path in w.errors))
            cached.cachedDay(date,w.zone,w.pages["/tasks"]?.items("items").orEmpty(),page ?: empty) else null
    val p = data.takeIf { project } ?: projects.find { it.str("id") == pid } ?: empty
    val now by produceState(Instant.now()) {
        while (true) {
            delay(60000 - System.currentTimeMillis() % 60000)
            value = Instant.now()
            w.clockChanged()
        }
    }
    DisposableEffect(w,paths) {
        w.active = paths
        onDispose { if (w.active == paths) w.active = emptyList() }
    }
    LaunchedEffect(paths,offers,connected) {
        if (connected) paths.forEach { w.load(it) }
    }
    val mayEdit = w.mayEdit()
    fun add() {
        if (!connected) { w.message = "You can add this when Bob is connected."; return }
        when {
            project -> w.edit("tasks",project = pid)
            route == "tasks" -> w.edit("calendar")
            route == "library" -> { session.dockTab = "library"; session.newChat = true }
            else -> w.edit("projects")
        }
    }
    val label = when {
        project -> p.str("name","Project")
        month -> date.format(DateTimeFormatter.ofPattern(if (s.text.large) "MMM yyyy" else "MMMM yyyy"))
        route == "tasks" -> date.format(DateTimeFormatter.ofPattern(if (s.text.large) "EEE d MMM" else "EEE d MMMM"))
        else -> s.title(route)
    }
    val addLabel = when {
        project -> "Add task"
        route == "tasks" -> "Add entry"
        route == "library" -> s.word("thread.new")
        else -> "Add a project"
    }
    BackHandler(search || month) { if (search) { search = false; query = "" } else w.month = false }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.fillMaxWidth().heightIn(min = Phone.header).padding(start = if (project) 0.dp else Phone.gutter,end = 4.dp),
            verticalAlignment = Alignment.CenterVertically) {
            if (project) IconAction("back","Go back",back)
            if (search) Entry(query,{ query = it },"Search",Modifier.weight(1f),search = true)
            else Heading(label,Modifier.weight(1f))
            if (month && !search) {
                IconAction("left","Previous month") { w.selected = date.minusMonths(1) }
                IconAction("right","Next month") { w.selected = date.plusMonths(1) }
            }
            if (route == "tasks" && !search && "calendar.list" in offers) {
                Box(if (month) Modifier.background(s.color("raised"),MaterialTheme.shapes.medium) else Modifier) {
                    IconAction("month",if (month) "Week" else "Month") { w.month = !month }
                }
            }
            if (!project && !month) IconAction(if (search) "close" else "search",if (search) "Clear search" else "Search") {
                search = !search; query = ""
            }
            if (!search && (mayEdit || route=="library" && connected)) Box(Modifier.graphicsLayer { alpha = if (connected) 1f else .45f }) {
                IconAction("add",addLabel,::add)
            }
            Box {
                IconAction("more",s.title("more")) { menu = true }
                DropdownMenu(menu,{ menu = false }) {
                    if (write && project) DropdownMenuItem({ Text(addLabel) },{ menu = false; add() })
                    if (project && write) {
                        DropdownMenuItem({ Text("Rename") },{ menu = false; w.edit("projects",p) })
                        DropdownMenuItem({ Text("Move to") },{ menu = false; w.move = p.with("form" to formId()) })
                    }
                    if (route == "tasks" && date!=LocalDate.now()) DropdownMenuItem({ Text("Go to today") },{ menu = false; w.selected = LocalDate.now(); w.month = false })
                    more.forEach { id -> DropdownMenuItem({ Text(s.title(id)) },{ menu = false; go(id) }) }
                }
            }
        }
        if (paths.any { w.loading[it] == true }) LinearProgressIndicator(Modifier.fillMaxWidth().height(2.dp))
        paths.forEach { key ->
            if (connected && key in w.errors) Row(verticalAlignment = Alignment.CenterVertically) {
                Small(when (key) { "/projects" -> "Could not load your projects."; "/library" -> "Could not load your apps."; "/tasks" -> "Could not load your tasks."; else -> w.errors[key].orEmpty() },Modifier.weight(1f).padding(start = Phone.gutter))
                LinkButton("Try again") { w.load(key) }
            }
        }
        val tasks = w.pages["/tasks"]?.items("items").orEmpty()
        when {
            data == null && path in w.errors -> Unit
            data == null && connected -> {
                Small("Loading",Modifier.padding(horizontal = Phone.gutter))
                repeat(3) {
                    Spacer(Modifier.fillMaxWidth().padding(12.dp).height(36.dp).background(s.color("raised"),MaterialTheme.shapes.medium))
                }
            }
            data == null && !connected -> Small("This page isn’t on this device yet.",Modifier.padding(Phone.gutter))
            route == "tasks" && data != null -> TodayPage(session,data,agents,now,query,{ search = false; query = "" },go)
            project -> ProjectPage(session,p,agents,tasks,go)
            route == "library" -> ExplorePage(session,data?.items("items").orEmpty(),projects,agents,query,go)
            route in listOf("board","projects") -> BoardPage(session,projects,tasks,agents,query,go)
        }
    }
}

@Composable private fun ConflictText(w: WorkStore) {
    val remote = w.conflict ?: return
    val body = w.pending.obj("body")
    val format = DateTimeFormatter.ofPattern(clockPattern())
    val zone = w.zone
    val projects by w.client.projects.collectAsState()
    val chats by w.client.conversations.collectAsState()
    val labels = mapOf("title" to "Title","name" to "Name","start" to "Time","due" to "Due","minutes" to "Length",
        "notes" to "Notes","remind" to "Reminder","project_id" to "Project","conversation_id" to "Chat",
        "repeat" to "Repeat","every" to "Repeat","until" to "Ends","done" to "Done","who" to "For",
        "url" to "Web address","summary" to "About","team" to "Team","task" to "What to do","max_calls" to "Maximum steps","board_column" to "Stage")
    fun words(v: RowData,k: String): String {
        val raw = v.id(k)
        return when {
            k=="done" -> if (v.flag("done") || v["done"]==null && v.str("done_at").isNotBlank()) "Yes" else "No"
            raw.isBlank() -> "None"
            k in listOf("start","due","until") -> raw.localDay(zone).shortDay() +
                if (raw.length==10) "" else ", "+raw.moment().atZone(zone).format(format)
            k=="minutes" -> durationText(v.num(k)).ifBlank { "None" }
            k=="remind" -> reminderText(raw.toIntOrNull(),v.str("start").length==10)
            k=="project_id" -> projects.find { it.id()==raw }?.str("name") ?: "Project"
            k=="conversation_id" -> chats.find { it.id==raw }?.title ?: "Chat"
            k=="repeat" || k=="every" -> repeatText(v.str("repeat"),v.num("every",1))
            k=="who" -> if (raw=="agent") "Agent" else "You"
            k=="board_column" -> raw.replace('_',' ')
            else -> raw
        }
    }
    val base = JsonObject(remote + remote.obj("agent"))
    val patch = JsonObject(body + body.obj("agent"))
    val yours = JsonObject(base + patch)
    Column(Modifier.verticalScroll(rememberScrollState())) {
        if (remote.isEmpty() || remote.flag("deleted")) Text("There: deleted")
        for ((key,label) in labels) if (key in patch && words(base,key)!=words(yours,key) && !(key=="every" && "repeat" in patch)) {
            Text(label,Modifier.padding(top = 8.dp),fontWeight = FontWeight.SemiBold)
            if (remote.isNotEmpty() && !remote.flag("deleted")) Text("There: "+words(base,key),maxLines = 3,overflow = TextOverflow.Ellipsis)
            Text("Yours: "+words(yours,key),maxLines = 3,overflow = TextOverflow.Ellipsis)
        }
    }
}
