package app.bob.companion

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.*
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import kotlin.math.abs
import kotlin.math.roundToInt
import app.bob.companion.link.Status
import app.bob.companion.look.*
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

@Composable fun BobClient.connected() = this !is RealBob || link.status.collectAsState().value == Status.Connected

@Composable fun Agents(session: Session, agents: List<Agent>, chats: List<Conversation>, messages: Map<String,List<Message>>,
                      running: List<Running>, waiting: List<Waiting>, go: (String) -> Unit) {
    val s = style
    val client = session.client
    val real = client as? RealBob
    val scope = session.workScope
    val connected = client.connected()
    val hasNext = real?.hasNext?.collectAsState()?.value == true
    val loading = real?.loading?.collectAsState()?.value == true
    var filter by session::chatFilter
    var expanded by session::chatsExpanded
    val opened = session.chat.takeIf { s.wide }
    val query = session.search.trim()
    BackHandler(session.searching) { session.searching = false; session.search = "" }
    LaunchedEffect(hasNext,query,filter,loading) {
        if (hasNext && !loading) real.moreChats(true)
    }
    val byAgent = remember(agents,chats) { (chats.map { Agent(it.agent,"Removed agent","") } + agents).associateBy { it.id } }
    val missing = real?.missing?.collectAsState()?.value.orEmpty()
    val rows = remember(chats,waiting,running,messages) {
        val needs = waiting.associateBy { it.conversation }
        val active = running.associateBy { it.conversation }
        chats.map { c ->
            val work = active[c.id]
            val state = when {
                c.id in needs -> "needs_you"
                work != null -> "working"
                else -> c.activity
            }
            val failed = messages[c.id]?.lastOrNull()?.failure?.isNotEmpty() == true
            c.copy(activity = state,running = state != "needs_you" && (c.running || work != null),
                preview = if (failed) "Could not finish" else c.preview,
                note = needs[c.id]?.title ?: work?.trail?.lastOrNull()?.words() ?: c.note)
        }
    }
    val groups = remember(rows,query,filter,s,agents) {
        rows.filter { c ->
            val agent = byAgent[c.agent] ?: return@filter false
            val config = s.doc.obj("agents").obj(c.agent)
            (!config.flag("hidden") || c.priority() == 0) &&
            (filter == "Archived") == (c.archived && c.priority() != 0) &&
            when (filter) { "Working" -> c.running; "Unread" -> c.unread; else -> true } &&
            (query.isEmpty() || listOf(c.title,c.project,c.preview,s.look.agentName(agent)).any { it.contains(query,true) })
        }.groupBy { it.agent }.values.map { it.sortedWith(chatOrder) }.sortedWith(
            compareBy<List<Conversation>> { it.first().priority() }
                .thenByDescending { group -> group.any { it.pinned } || s.doc.obj("agents").obj(group.first().agent).flag("pinned") }
                .thenByDescending { group -> group.maxOf { it.updatedAt } })
    }
    val swipe = s.doc.obj("narrow").obj("swipe")
    fun open(c: Conversation) = go("conversation:" + c.id)
    fun action(c: Conversation, direction: String) {
        val op = swipe.str(direction)
        if (!connected || op == "none") return
        scope.launch {
            if (!client.changeChat(c.id,op)) return@launch
            val words = when (op) {
                "pin" -> if (c.pinned) "Unpinned" else "Pinned"
                "archive" -> if (c.archived) "Back in All" else if (c.priority() == 0) "Archived. It stays here until you answer." else "Archived"
                else -> return@launch
            }
            session.takeBack = "$words · ${c.title}" to { scope.launch { client.changeChat(c.id,op) }; Unit }
        }
    }
    Column {
        if ("chats" in missing) Missing("chats",client)
        else if ("agents" in missing) Missing("agents",client)
        if (session.searching) {
            DisposableEffect(Unit) { onDispose { session.searchFocused = false } }
            Entry(session.search,{ session.search = it },s.word("agents.search"),
                Modifier.padding(horizontal = Phone.gutter).onFocusChanged { session.searchFocused = it.hasFocus },search = true,asked = session.searchAsked)
        }
        FlowRow(Modifier.fillMaxWidth().padding(horizontal = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            for ((label,count) in listOf("All" to 0,"Working" to rows.count { it.running && !it.archived },
                "Unread" to rows.count { it.unread && !it.archived },"Archived" to 0)) {
                Choice(label + if (count > 0) " $count" else "",filter == label,6.dp) { filter = label }
            }
        }
        LazyColumn(Modifier.fillMaxSize(),session.chatsPlace,contentPadding = PaddingValues(horizontal = Phone.gutter)) {
            if (groups.isEmpty() && loading && connected) items(5) {
                Box(Modifier.padding(vertical = 8.dp).height(50.dp).fillMaxWidth().background(s.color("panel"),MaterialTheme.shapes.large))
            } else if (groups.isEmpty()) item {
                Empty(if (query.isBlank() && filter == "All") (if (agents.isEmpty()) s.word("agents.empty") else "No chats yet") else "No matches")
                LinkButton(s.word("thread.new")) { session.newChat = true }
            }
            for (group in groups) {
                val agent = byAgent.getValue(group.first().agent)
                val newest = group.maxBy { it.updatedAt }
                val unfolded = agent.id in expanded || query.isNotEmpty()
                item("agent:" + agent.id) {
                    val best = group.first()
                    val target = if (best.priority() == 0) best else newest
                    val unread = group.any { it.unread }
                    val working = group.count { it.running }
                    val last = messages[newest.id]?.lastOrNull()
                    val note = when {
                        best.priority() == 0 && working > 0 -> "and $working working"
                        best.priority() < 2 -> best.note
                        newest.preview.isNotBlank() -> newest.preview
                        else -> preview(last?.text.orEmpty().lineSequence().first())
                    }
                    val many = group.size > 1
                    val project = target.project.ifBlank { target.title }
                    val beside = !unfolded && !s.text.large && project.isNotBlank()
                    val line = note.ifBlank { if (beside) "" else project }
                    val active = if (unfolded && many) false else group.any { it.id == opened }
                    Swiped(target,swipe,connected,::action) {
                        Row(Modifier.fillMaxWidth().chatSelection(active).padding(start = 5.dp,end = if (s.wide) 10.dp else 5.dp).heightIn(min = Phone.row)
                            .clickable { open(target) }.padding(vertical = 5.dp),
                            verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(s.gap)) {
                            Disc(agent,Phone.touch,best.activity)
                            Column(Modifier.weight(1f)) {
                                // The name always has room first. The project uses what is left.
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Text(s.look.agentName(agent),Modifier.alignByBaseline(),maxLines = if (s.text.large) 2 else 1,
                                        overflow = TextOverflow.Ellipsis,fontWeight = if (unread) FontWeight.SemiBold else FontWeight.Medium)
                                    if (beside) Text(project,
                                        Modifier.weight(1f).alignByBaseline().padding(start = 8.dp),color = s.muted,
                                        style = MaterialTheme.typography.bodySmall,maxLines = 1,overflow = TextOverflow.Ellipsis)
                                }
                                if (!unfolded && s.text.large && project.isNotBlank() && line != project)
                                    Text(project,color = s.muted,style = MaterialTheme.typography.bodySmall,maxLines = 1,overflow = TextOverflow.Ellipsis)
                                Row(verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                    Text(buildAnnotatedString {
                                            if (best.priority() < 2) {
                                                withStyle(SpanStyle(color = if (best.priority() == 0) s.color("attention") else s.link,
                                                    fontWeight = FontWeight.Medium)) { append(if (best.priority() == 0) s.title("needs") else "Working") }
                                                if (line.isNotEmpty()) append(" · ")
                                            }
                                            append(line)
                                        },Modifier.weight(1f),color = if (unread) s.ink else s.muted,style = MaterialTheme.typography.bodySmall,
                                            maxLines = if (s.text.large) 2 else 1,overflow = TextOverflow.Ellipsis)
                                    if (group.any { it.pinned }) Glyph("pin",s.link,14.dp)
                                    if (unread) Box(Modifier.size(9.dp).background(s.link,CircleShape).semantics { contentDescription = "Unread" })
                                    TimeLabel(newest.updatedAt,unread)
                                }
                            }
                            if (many) Row(Modifier.sizeIn(minWidth = Phone.touch,minHeight = Phone.touch)
                                .clickable(onClickLabel = if (unfolded) "Fold chats" else "Show chats") {
                                    expanded = if (unfolded) expanded - agent.id else expanded + agent.id
                                },verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.End) {
                                val count = "${group.size} chats"
                                Text(if (s.text.large) group.size.toString() else count,
                                    Modifier.clearAndSetSemantics { contentDescription = count },
                                    color = s.muted,style = MaterialTheme.typography.labelSmall,fontSize = capped("tiny"))
                                Glyph(if (unfolded) "up" else "down",s.muted,14.dp)
                            }
                        }
                    }
                }
                if (unfolded && group.size > 1) items(group,key = { it.id }) { row ->
                    Swiped(row,swipe,connected,::action) { Row(Modifier.fillMaxWidth().chatSelection(row.id == opened).heightIn(min = Phone.touch)
                        .clickable { open(row) }.padding(end = if (s.wide) 10.dp else 0.dp),verticalAlignment = Alignment.CenterVertically) {
                        Canvas(Modifier.size(48.dp,Phone.touch)) {
                            val color = s.color("line")
                            val middle = center.y
                            drawLine(color,Offset(center.x,0f),Offset(center.x,if (group.last() == row) middle else size.height),1.dp.toPx())
                            drawLine(color,center,Offset(size.width - 6.dp.toPx(),middle),1.dp.toPx())
                        }
                        Mark(row.activity)
                        Column(Modifier.weight(1f).padding(horizontal = 8.dp,vertical = if (s.text.large) 3.dp else 0.dp)) {

                            Text(buildAnnotatedString {
                                withStyle(SpanStyle(fontWeight = if (row.unread) FontWeight.SemiBold else FontWeight.Medium)) {
                                    append(row.project.ifBlank { row.title })
                                }
                                withStyle(SpanStyle(color = s.muted)) { append("  " + row.note.ifBlank { row.preview.ifBlank { row.title } }) }
                            },style = MaterialTheme.typography.bodySmall,maxLines = if (s.text.large) 2 else 1,overflow = TextOverflow.Ellipsis)
                        }
                        if (row.pinned) Glyph("pin",s.link,16.dp)
                        TimeLabel(row.updatedAt,row.unread)
                    } }
                }
            }
        }
    }
}

@Composable private fun Modifier.chatSelection(active: Boolean) =
    if (active) background(style.color("selected"),MaterialTheme.shapes.medium).semantics { selected = true }
    else this

// The row follows the finger, with what will happen written behind it.
@Composable private fun Swiped(row: Conversation, config: JsonObject, enabled: Boolean, act: (Conversation,String) -> Unit,
                               content: @Composable () -> Unit) {
    val s = style
    val current by rememberUpdatedState(row)
    val run by rememberUpdatedState(act)
    var dx by remember(row.id) { mutableFloatStateOf(0f) }
    Box(Modifier.fillMaxWidth().then(if (!enabled) Modifier else Modifier.pointerInput(row.id,config) {
        val far = Phone.fold.toPx()
        detectHorizontalDragGestures(onDragStart = { dx = 0f },onDragCancel = { dx = 0f },onDragEnd = {
            val side = if (dx > 0) "right" else "left"
            if (abs(dx) > far) run(current,side)
            dx = 0f
        }) { _,distance ->
            val next = dx + distance
            dx = if (config.str(if (next > 0) "right" else "left") == "none") 0f else next.coerceIn(-far * 1.6f,far * 1.6f)
        }
    })) {
        if (dx != 0f) {
            val far = with(LocalDensity.current) { abs(dx) > Phone.fold.toPx() }
            val label = when (config.str(if (dx > 0) "right" else "left")) {
                "archive" -> if (row.archived) "Unarchive" else "Archive"
                "pin" -> if (row.pinned) "Unpin" else "Pin"
                else -> "Unread"
            }
            Small(label,Modifier.align(if (dx > 0) Alignment.CenterStart else Alignment.CenterEnd),if (far) s.link else s.muted,true)
        }
        Box(Modifier.offset { IntOffset(dx.roundToInt(),0) }.then(if (dx == 0f) Modifier else Modifier.background(s.color("canvas")))) { content() }
    }
}

@Composable fun Dock(session: Session, agents: List<Agent>, go: (String) -> Unit, tab: String = "agents", project: String = "", hint: String = "") {
    val s = style
    val agentId = s.look.dock(tab,agents.map { it.id }) ?: return
    val p = session.client.projects.collectAsState().value.find { it.str("id") == project }
    val key = tab + project
    val agent = agents.find { it.id == session.dockAgents[key] } ?: agents.find { it.id == (p?.str("default_face_id",agentId) ?: agentId) } ?: agents.firstOrNull() ?: return
    val starting = tab in (session.client as? RealBob)?.startingTabs?.collectAsState()?.value.orEmpty() && session.client.connected()
    Surface(color = s.color("panel")) {
        Column {
            HorizontalDivider(color = s.color("line"))
            Box(Modifier.heightIn(min = Phone.dock).padding(horizontal = s.gap),contentAlignment = Alignment.Center) {
                Row(Modifier.fillMaxWidth().background(s.color("raised"),MaterialTheme.shapes.large),
                    verticalAlignment = Alignment.CenterVertically) {
                    Row(Modifier.heightIn(min = Phone.field).clickable(onClickLabel = "Choose agent") {
                        session.dockTab = key
                        session.choosingAgent = true
                        session.newChat = true
                    }.padding(horizontal = 10.dp).semantics { contentDescription = s.look.agentName(agent) },
                        verticalAlignment = Alignment.CenterVertically) {
                        Disc(agent,28.dp)
                        Glyph("down",s.muted,15.dp)
                    }
                    Box(Modifier.weight(1f).heightIn(min = Phone.field).clickable {
                        session.startChat(agent.id,project,tab) { go("conversation:$it") }
                    },contentAlignment = Alignment.CenterStart) {
                        Text(if (starting) "Starting a chat…" else hint.ifBlank { if (p != null) "Ask about " + p.str("name") else s.word("dock.$tab") }.replace("{agent}",s.look.agentName(agent)),color = s.muted)
                    }
                }
            }
        }
    }
}

@Composable fun NewChat(session: Session, agents: List<Agent>, chats: List<Conversation>, go: (String) -> Unit) {
    val s = style
    val client = session.client
    val projects by client.projects.collectAsState()
    var project by rememberSaveable { mutableStateOf(session.newProject) }
    var menu by remember { mutableStateOf(false) }
    val online = client.connected()
    fun close() { session.newChat = false; session.choosingAgent = false; session.shared = ""; session.newProject = "" }
    fun start(id: String) {
        if (id.isBlank()) return
        if (session.shared.isNotBlank()) {
            val draft = (client as? RealBob)?.drafts?.value?.get(id) ?: session.draft(id)
            session.type(id,listOf(draft,session.shared).filter { it.isNotBlank() }.joinToString("\n"))
        }
        close()
        go("conversation:$id")
    }
    Sheet(if (session.choosingAgent) "Choose agent" else if (session.shared.isNotBlank()) "Share to Bob" else s.word("thread.new"),::close, footer = {
        if (client is RealBob && "projects" in client.missing.collectAsState().value) Missing("projects",client)
        if (projects.isNotEmpty() && !session.choosingAgent) {
            HorizontalDivider(color = s.color("line"))
            Row(Modifier.heightIn(min = Phone.header),verticalAlignment = Alignment.CenterVertically) {
                Small("Which project is it for?",Modifier.weight(1f))
                Box(Modifier.weight(1f),contentAlignment = Alignment.CenterEnd) {
                    Choice((projects.find { it.str("id") == project }?.str("name") ?: "None") + "  ⌄",false) { menu = true }
                    DropdownMenu(menu,{ menu = false }) {
                        DropdownMenuItem({ Text("None") },{ menu = false; project = "" })
                        projects.forEach { p -> DropdownMenuItem({ Text(p.str("name")) },{ menu = false; project = p.str("id") }) }
                    }
                }
            }
        }
    }) {
        if (session.shared.isNotBlank()) {
            Small("Recent chats")
            chats.filterNot { it.archived }.sortedByDescending { it.updatedAt }.take(4).forEach { c ->
                LinkButton(c.title) { start(c.id) }
            }
        }
        if (!online) Small("Sends when connected")
        val order = order(agents.map { it.id },field("order",s.doc.array("agentOrder")))
        for (agent in agents.sortedBy { order.indexOf(it.id) }) {
            if (s.doc.obj("agents").obj(agent.id).flag("hidden")) continue
            Row(Modifier.fillMaxWidth().heightIn(min = Phone.thread).clickable {
                if (session.choosingAgent) { session.dockAgents[session.dockTab] = agent.id; close() }
                else session.startChat(agent.id,project) { if (session.newChat) start(it) }
            },verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(s.gap)) {
                Disc(agent)
                Column(Modifier.weight(1f)) {
                    Text(s.look.agentName(agent),fontWeight = FontWeight.Medium)
                    if (agent.description.isNotBlank()) Small(agent.description)
                }
                Glyph("right",s.faint,16.dp)
            }
        }
    }
}
