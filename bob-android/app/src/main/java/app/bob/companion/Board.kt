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

import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.foundation.pager.*
import androidx.compose.ui.geometry.*
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.*
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.alpha
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.ui.hapticfeedback.HapticFeedbackType

fun RowData.stage() = str("board_column","backlog")
fun RowData.dueDate(long: Boolean = false): String {
    val date = str("due").takeIf { it.isNotBlank() }?.localDay(ZoneId.systemDefault()) ?: return ""
    val today = LocalDate.now()
    if (stage()=="done") return ""
    if (date < today) return "Late, " + date.format(DateTimeFormatter.ofPattern("d MMM"))
    return "Due " + when {
        date == today -> "today"
        date > today && date < today.plusDays(7) && !long -> date.format(DateTimeFormatter.ofPattern("EEE"))
        else -> date.format(DateTimeFormatter.ofPattern(if (long) "EEE d MMM" else "d MMM"))
    }
}
// Empty without a priority, and with a Bob that does not send one yet.
fun RowData.priorityWords() = str("priority").let { if (it.isBlank()) "" else teamName(it) + " priority" }
fun RowData.people(agents: List<Agent>): List<Agent> = ids("faces").ifEmpty { listOf(str("default_face_id","assistant")) }
    .mapNotNull { id -> agents.find { it.id == id } }

private class DragBoard {
    val bounds = mutableMapOf<String,Rect>()
    var held by mutableStateOf<RowData?>(null)
    var anchor = Offset.Zero
    var root = Offset.Zero
    var target by mutableStateOf("")
    var point by mutableStateOf<Offset?>(null)
    fun hit(p: Offset) {
        point = p
        target = bounds.entries.firstOrNull { it.value.contains(p) && !it.key.startsWith("column:") }?.key
            ?: bounds.entries.firstOrNull { it.value.contains(p) }?.key.orEmpty()
    }
    fun clear() { held = null; point = null; target = "" }
}
@Composable private fun Modifier.drop(drag: DragBoard,key: String): Modifier {
    DisposableEffect(key) { onDispose { drag.bounds.remove(key) } }
    return onGloballyPositioned { drag.bounds[key] = it.boundsInRoot() }
}
private fun WorkStore.placeCard(p: RowData, stage: String, before: String?, label: String) {
    val count = p.obj("tasks").num("open")
    val note = if (stage=="done" && count>0) " · $count still open" else ""
    change("/projects/${pathId(p.str("id"))}/board","PATCH",row("column" to stage,"before_id" to before),
        p.str("name") + (if (p.stage()==stage) " moved" else " moved to $label$note"),p)
}

fun WorkStore.setPriority(p: RowData, key: String?) = change("/projects/${pathId(p.id())}","POST",row("priority" to key),
    p.str("name") + " now has ${key ?: "no"} priority",p)

// One tap for each. Nothing is shown with a Bob that does not know priorities yet.
@Composable fun PriorityRow(w: WorkStore, p: RowData) {
    if ("priority" !in p) return
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Box(Modifier.heightIn(min = Phone.touch),contentAlignment = Alignment.CenterStart) { Small("Priority") }
        for (key in listOf("high","medium","low",null)) {
            val current = p.str("priority")==key.orEmpty()
            Choice(teamName(key ?: "none"),current) { if (!current && !w.busy) w.setPriority(p,key) }
        }
    }
}

internal fun List<RowData>.boardMatches(query: String) = if (query.isBlank()) emptyMap() else
    filter { it.str("project_id").isNotBlank() && it.str("title").contains(query,true) }.groupBy { it.str("project_id") }

internal fun RowData.matchesBoard(query: String, matches: Map<String,List<RowData>>) =
    str("name").contains(query,true) || id() in matches

@Composable fun BoardPage(session: Session,projects: List<RowData>,tasks: List<RowData>,agents: List<Agent>,query: String,go: (String) -> Unit) {
    val s = style
    val work = session.client.work
    val openApp = rememberOpener(work)
    val write = work.canWrite()
    val columns = s.look.stages()
    val matches = remember(tasks,query) { tasks.boardMatches(query) }
    val groups = remember(projects,query,matches) {
        projects.filter { it.matchesBoard(query,matches) }.groupBy { it.stage() }.mapValues { (_,rows) ->
            rows.sortedWith(compareBy<RowData> { it.id("board_position").toDoubleOrNull() ?: Double.MAX_VALUE }
                .thenByDescending { it.time("updated_at") })
        }
    }
    val byProject = remember(tasks) { tasks.groupBy { it.str("project_id") } }
    val initial = "in_progress".takeIf { it in columns && !groups[it].isNullOrEmpty() }
        ?: columns.firstOrNull { !groups[it].isNullOrEmpty() }
    val pager = rememberPagerState(initialPage = columns.indexOf(initial.orEmpty()).coerceAtLeast(0)) { columns.size }
    val scope = rememberCoroutineScope()
    val drag = remember { DragBoard() }
    val strip = rememberLazyListState()
    val density = LocalDensity.current
    val haptic = LocalHapticFeedback.current
    val lists = remember(columns) { columns.associateWith { LazyListState() } }
    val hitColumn = columns.firstOrNull { stage -> groups[stage].orEmpty().any { it.id() in matches } }
    LaunchedEffect(query,hitColumn,initial) {
        if (query.isNotBlank() && initial != null) {
            val current = columns.getOrNull(pager.currentPage)
            if (hitColumn!=null || groups[current].isNullOrEmpty()) pager.scrollToPage(columns.indexOf(hitColumn ?: initial))
            lists.forEach { (stage,list) ->
                val index = groups[stage].orEmpty().indexOfFirst { it.id() in matches }
                list.requestScrollToItem(index + 1) // The column heading is item zero.
            }
        }
    }
    val edge = with(density) { 48.dp.toPx() }
    val scroll = with(density) { 9.dp.toPx() }
    val gesture = if (!write) Modifier else Modifier.pointerInput(drag,projects,columns) {
        awaitEachGesture {
            val down = awaitFirstDown(requireUnconsumed = false)
            val point = down.position+drag.root
            val box = drag.bounds.entries.find { it.key.startsWith("card:") && it.value.contains(point) }
                ?: return@awaitEachGesture
            val card = projects.find { it.id()==box.key.substringAfter(':') } ?: return@awaitEachGesture
            // Children can consume the initial press for their normal click.
            // Leave ordinary scrolling and taps alone until the hold has elapsed.
            val canceled = withTimeoutOrNull(viewConfiguration.longPressTimeoutMillis) {
                while (true) {
                    val event = awaitPointerEvent(PointerEventPass.Initial)
                    val move = event.changes.singleOrNull() ?: break
                    if (move.id != down.id || !move.pressed || move.isConsumed ||
                        (move.position - down.position).getDistance() > viewConfiguration.touchSlop) break
                }
                true
            }
            if (canceled==true) return@awaitEachGesture
            drag.held = card
            drag.anchor = point-box.value.topLeft
            drag.hit(point)
            haptic.performHapticFeedback(HapticFeedbackType.LongPress)
            try {
                // Once picked up, claim movement before the pager and column see it.
                while (true) {
                    val event = awaitPointerEvent(PointerEventPass.Initial)
                    val change = event.changes.singleOrNull { it.id==down.id } ?: return@awaitEachGesture
                    if (change.isConsumed || event.changes.size!=1) return@awaitEachGesture
                    drag.hit(change.position+drag.root)
                    change.consume()
                    if (!change.pressed) break
                }
                val target = drag.target
                val before = target.takeIf { it.startsWith("card:") }?.substringAfter(':')
                val dest = if (before!=null) projects.find { it.id()==before }?.stage() else target.substringAfter(':')
                if (dest!=null && dest in columns && before!=card.id())
                    work.placeCard(card,dest,before,s.word("board.$dest"))
            } finally { drag.clear() }
        }
    }
    var expanded by rememberSaveable { mutableStateOf("") }
    val current = pager.currentPage.coerceIn(columns.indices)
    LaunchedEffect(current) {
        if (strip.layoutInfo.visibleItemsInfo.none { it.index == current && it.offset>=0 && it.offset+it.size <= strip.layoutInfo.viewportEndOffset })
            strip.animateScrollToItem((current-1).coerceAtLeast(0))
    }
    Column {
        LazyRow(state = strip,contentPadding = PaddingValues(horizontal = 8.dp)) {
            itemsIndexed(columns) { i,key ->
                val active = current==i
                val cards = groups[key].orEmpty()
                val tint = if (active) s.ink else s.muted
                val hover = drag.target=="stage:$key"
                Column(Modifier.drop(drag,"stage:$key").widthIn(min = 74.dp).heightIn(min = 62.dp)
                    .then(if (active || hover) Modifier.background(s.color("raised"),MaterialTheme.shapes.medium)
                        .border(1.dp,if (hover) s.link else s.edge,MaterialTheme.shapes.medium) else Modifier)
                    .semantics { selected = active }.clickable { scope.launch { pager.animateScrollToPage(i) } }
                    .padding(horizontal = 9.dp,vertical = 3.dp),horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(s.word("board.$key"),style = MaterialTheme.typography.labelSmall,color = tint)
                    Text(cards.size.toString(),fontWeight = FontWeight.SemiBold,color = tint)
                    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        for (chunk in cards.take(10).chunked(5)) Row(horizontalArrangement = Arrangement.spacedBy(2.dp)) {
                            for (card in chunk) {
                                val color = s.look.agentColor(card.people(agents).firstOrNull()?.id ?: "assistant")
                                Spacer(Modifier.size(8.dp,4.dp).background(Color(android.graphics.Color.parseColor(agentShades(color,s.colors).bar)),MaterialTheme.shapes.small))
                            }
                        }
                    }
                }
            }
        }
        BoxWithConstraints(Modifier.weight(1f).fillMaxWidth().onGloballyPositioned { drag.root = it.positionInRoot() }.then(gesture)) {
            val bounds = constraints
            LaunchedEffect(drag.held) {
                while (drag.held!=null) {
                    delay(24)
                    val point = drag.point ?: break
                    val local = point-drag.root
                    if (local.x in 0f..bounds.maxWidth.toFloat() && local.y in 0f..bounds.maxHeight.toFloat()) {
                        if (local.x<edge) pager.scrollBy(-scroll)
                        if (local.x>bounds.maxWidth-edge) pager.scrollBy(scroll)
                        val stage = drag.bounds.entries.find { it.key.startsWith("column:") && it.value.contains(point) }
                        val list = lists[stage?.key?.substringAfter(':')]
                        if (local.y<edge) list?.scrollBy(-scroll)
                        if (local.y>bounds.maxHeight-edge) list?.scrollBy(scroll)
                        drag.point?.let(drag::hit)
                    }
                }
            }
            val width = minOf(318.dp,maxWidth-32.dp)
            HorizontalPager(pager,pageSize = PageSize.Fixed(width),pageSpacing = 16.dp,verticalAlignment = Alignment.Top,
                contentPadding = PaddingValues(start = 16.dp,end = (maxWidth-width-16.dp).coerceAtLeast(16.dp))) { i ->
                val stage = columns[i]
                LazyColumn(Modifier.fillMaxSize().drop(drag,"column:$stage"),state = lists.getValue(stage),
                    verticalArrangement = Arrangement.spacedBy(8.dp),contentPadding = PaddingValues(vertical = 10.dp)) {
                    item { Text(s.word("board.$stage"),style = MaterialTheme.typography.titleMedium) }
                    items(groups[stage].orEmpty(),key = { it.str("id") }) { p ->
                        val id = p.str("id")
                        val open = expanded==id
                        val over = drag.target=="card:$id"
                        val move = { work.move = p.with("form" to formId()) }
                        val actions = if (!write) Modifier else Modifier.semantics {
                            customActions = listOf(CustomAccessibilityAction("Move to") { move(); true })
                        }
                        Column(Modifier.fillMaxWidth().drop(drag,"card:$id").alpha(if (drag.held?.id()==id) .4f else 1f).clip(MaterialTheme.shapes.large)
                            .background(s.color("panel")).border(if (over) 2.dp else 1.dp,
                                if (over) s.link else if (open) s.edge else s.color("line"),MaterialTheme.shapes.large).then(actions)) {
                            Column(Modifier.fillMaxWidth().semantics { contentDescription = p.str("name") }
                                .clickable { expanded = if (open) "" else id }
                                .heightIn(min = 74.dp).padding(start = 12.dp,end = 4.dp,top = if (write && !s.text.large) 0.dp else 10.dp,bottom = 6.dp)) {
                                val priority = p.priorityWords()
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Column(Modifier.weight(1f)) {
                                        if (s.text.large && priority.isNotEmpty()) Tiny(priority)
                                        if (s.text.large && p.dueDate().isNotBlank()) Tiny(p.dueDate(),color = if (p.dueDate().startsWith("Late")) s.color("danger") else s.faint)
                                        Text(p.str("name"),Modifier.clearAndSetSemantics { },fontWeight = FontWeight.Medium,maxLines = 2,overflow = TextOverflow.Ellipsis)
                                    }
                                    if (!s.text.large && p.dueDate().isNotBlank()) Tiny(p.dueDate(),color = if (p.dueDate().startsWith("Late")) s.color("danger") else s.faint)
                                    if (write) IconAction("more","Move to for " + p.str("name"),move)
                                }
                                Row(Modifier.then(if (p.needs()) Modifier.heightIn(min = 44.dp).clickable {
                                    work.requestFor(session,p,go)
                                } else Modifier),verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    p.people(agents).firstOrNull()?.let { Disc(it,26.dp) }
                                    Box(Modifier.weight(1f)) { ActivityLine(p,p.obj("next_task").str("title","No open tasks")) }
                                    if (!s.text.large && priority.isNotEmpty()) Tiny(priority,Modifier.padding(end = 8.dp))
                                }
                            }
                            val hits = matches[id].orEmpty()
                            if (hits.isNotEmpty()) Column(Modifier.padding(horizontal = 12.dp)) {
                                hits.forEach { TaskRow(session,it,go) }
                            }
                            if (open) Column(Modifier.padding(horizontal = 12.dp)) {
                                HorizontalDivider(color = s.color("line"))
                                val path = projectPath(id)
                                val connected = work.client.connected()
                                LaunchedEffect(path,connected) {
                                    if (connected && "projects.get" in work.available.value) work.load(path)
                                }
                                val app = work.pages[path]?.obj("app") ?: empty
                                val all = byProject[id].orEmpty()
                                if (work.pages["/tasks"]==null) Small(if ("/tasks" in work.errors) "Could not load your tasks." else "Loading")
                                else if (all.isEmpty()) Small("No tasks yet.")
                                all.filter { it.str("done_at").isBlank() && it !in hits }.forEach { TaskRow(session,it,go) }
                                FlowRow(verticalArrangement = Arrangement.Center) {
                                    if (write) LinkButton("+ Task") { work.edit("tasks",project = id) }
                                    val done = p.obj("tasks").num("done")
                                    Box(Modifier.heightIn(min = Phone.touch),contentAlignment = Alignment.CenterStart) { Tiny("$done of ${done+p.obj("tasks").num("open")} done") }
                                    LinkButton("Open project") { go("project:$id") }
                                    if (app.opens() && (connected || app.isSite())) LinkButton("Open app") { openApp(app) }
                                }
                            }
                        }
                    }
                    if (groups[stage].isNullOrEmpty()) item { Small(if (query.isEmpty()) "No projects here yet." else "No matches.") }
                    if (write) item { LinkButton("+ Add a project") { work.edit("projects",project = stage) } }
                }
            }
            drag.held?.let { p ->
                val point = drag.point ?: return@let
                val destination = drag.bounds[drag.target]
                if (destination!=null) {
                    val line = if (drag.target.startsWith("column:")) {
                        val stage = drag.target.substringAfter(':')
                        groups[stage].orEmpty().mapNotNull { drag.bounds["card:"+it.id()]?.bottom }.maxOrNull() ?: (destination.top+edge)
                    } else destination.top
                    Spacer(Modifier.offset { IntOffset((destination.left-drag.root.x).toInt(),(line-drag.root.y).toInt()) }
                        .width(width).height(2.dp).background(s.link))
                }
                Surface(Modifier.offset { (point-drag.root-drag.anchor).round() }.width(width).clearAndSetSemantics {},
                    color = s.color("raised"),contentColor = s.ink,shape = MaterialTheme.shapes.large,shadowElevation = 8.dp) {
                    Column(Modifier.heightIn(min = 74.dp).padding(12.dp)) {
                        Text(p.str("name"),fontWeight = FontWeight.Medium,maxLines = 2,overflow = TextOverflow.Ellipsis)
                        Row(verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            p.people(agents).firstOrNull()?.let { Disc(it,26.dp) }
                            ActivityLine(p,p.obj("next_task").str("title","No open tasks"))
                        }
                    }
                }
            }
        }
    }
}

@Composable fun ActivityLine(data: RowData, fallback: String) {
    val activity = data.obj("activity")
    val state = activity.str("is")
    val label = if (data.needs()) "Needs you" else if (state=="working") "Working" else fallback
    ActivityNote(label,activity.str("text"),if (data.needs()) style.color("attention") else if (state=="working") style.link else style.muted)
}

@Composable fun TaskRow(session: Session,t: RowData,go: (String) -> Unit) {
    val w = session.client.work
    val title = t.str("title")
    WorkRow(title,if (t.needs()) "Needs you" else "",t.dueDate(),{
        if (t.needs()) w.requestFor(session,t,go) else w.edit("tasks",t)
    },gap = 0.dp,leading = {
        TaskBox(w,t)
    },trailing = { if (t.obj("activity").isNotEmpty()) Mark(t.obj("activity").str("is")) })
}

@Composable fun MoveSheet(w: WorkStore,p: RowData) {
    val s = style
    val projects by w.client.projects.collectAsState()
    val write = w.canWrite()
    var position by remember { mutableStateOf(false) }
    val open = p.obj("tasks").num("open")
    Sheet("Move ${p.str("name")} to",{ w.move = null },"Or hold a card and drag it",footer = { WorkStatus(w) }) {
        for (key in s.look.stages()) {
            val current = p.stage()==key
            val label = s.word("board.$key")
            Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).semantics { selected = current }
                .clickable(enabled = write && !w.busy) { w.placeCard(p,key,null,label) },
                horizontalArrangement = Arrangement.spacedBy(14.dp),verticalAlignment = Alignment.CenterVertically) {
                Pick(current)
                Text(label,Modifier.weight(1f),fontWeight = if (current) FontWeight.SemiBold else null)
                if (current) Small("Now")
                else if (key=="done" && open>0) Small(if (open==1) "1 task is still open" else "$open tasks are still open",Modifier.weight(1f))
            }
        }
        LinkButton("Place before a card") { position = !position }
        if (position) for (target in projects.filter { it["id"] != p["id"] && it.stage() in s.look.stages() }) {
            val label = s.word("board." + target.stage())
            WorkRow(target.str("name"),label,click = { w.placeCard(p,target.stage(),target.str("id"),label) })
        }
        if (write) PriorityRow(w,p)
    }
}

@Composable fun TaskBox(w: WorkStore, t: RowData) {
    val done = w.checking[t.id()] ?: (t.str("done_at").isNotBlank() || t.str("state")=="done")
    val write = w.canWrite()
    val title = t.str("title")
    Box(Modifier.size(44.dp).semantics {
        toggleableState = androidx.compose.ui.state.ToggleableState(done)
        contentDescription = if (done) "Reopen $title" else "Finish $title"
    }.clickable(enabled = write && !w.busy && w.pending.isEmpty(),role = Role.Checkbox) { w.tick(t,done) },
        contentAlignment = Alignment.Center) {
        Glyph(if (done) "check" else "box",style.muted.copy(alpha = if (write) 1f else .45f),20.dp)
    }
}
