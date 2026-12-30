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

import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.ui.geometry.*
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import kotlin.math.*

@Composable fun TodayPage(session: Session,data: RowData,agents: List<Agent>,now: Instant,query: String,clear: () -> Unit,go: (String) -> Unit) {
    val w = session.client.work
    val date = w.selected
    val month = w.month
    val write = w.canWrite()
    val zone = ZoneId.systemDefault()
    val s = style
    val state = rememberLazyListState()
    val scope = rememberCoroutineScope()
    val today = date == now.atZone(zone).toLocalDate()
    var earlier by rememberSaveable(date.toString()) { mutableStateOf(false) }
    val entries = data.obj("entries")
    val tasks = w.pages["/tasks"]?.items("items").orEmpty()
    val undated = remember(tasks) { tasks.noDateTasks() }
    var showUndated by rememberSaveable { mutableStateOf(false) }
    if (query.isNotBlank()) {
        val results = remember(data,w.calendarCopy,tasks,query,w.day) { calendarSearch(w.calendarCopy,data,tasks,query,w.day,zone) }
        LazyColumn(contentPadding = PaddingValues(horizontal = Phone.gutter)) {
            if (results.isEmpty()) item { Small("Nothing found.") }
            results.groupBy { it.str("day").takeIf(String::isNotEmpty)?.let(LocalDate::parse) }.forEach { (day,items) ->
                item { Text(when(day) { null -> "No date"; w.day -> "Today"; w.day.plusDays(1) -> "Tomorrow"; else -> day.shortDay() },
                    Modifier.padding(vertical = 8.dp),fontWeight = FontWeight.SemiBold) }
                items(items) { r ->
                    WorkRow(r.str("title"),r.str("description"),click = {
                        if (r.str("kind")=="task") w.editTask(r)
                        else if (day!=null) { w.selected = day; w.month = false; clear() }
                    })
                }
            }
        }
        return
    }
    val rows = remember(data,date,month,now,query) {
        data.items("items").filter { (!month || it.touches(date,zone)) && it.str("title").contains(query,true) }
            .withoutDuplicateRuns().map { it.with("state" to it.clockState(now,zone)) }
    }
    val past = rows.filter { !month && it.str("state") in endedStates + listOf("past","done") }
        .sortedBy { it.str("state") != "failed" }
    val remaining = if (month) rows.clockOrder()
        else rows.filterNot { it in past }
    val list = if (earlier || query.isNotEmpty()) past + remaining else remaining
    val line = if (month || !today) -1 else list.indexOfFirst {
        it.str("start").length > 10 && it.str("start").moment() > now
    }.let { if (it < 0) list.size else it }
    val showGrid = month || s.doc.obj("today").flag("week")
    val showMap = !month && s.doc.obj("today").flag("map") && data.items("map").isNotEmpty()
    val fold = past.isNotEmpty() && query.isEmpty()
    LaunchedEffect(date,month) { state.scrollToItem(0) }
    LaunchedEffect(w.scrollNow) {
        if (w.scrollNow>0 && line>=0) {
            state.animateScrollToItem(line + listOf(showGrid,showMap,fold,data.flag("cached") && !data.flag("missing")).count { it })
            w.scrollNow = 0
        }
    }
    LazyColumn(state = state,modifier = Modifier.fillMaxSize(),contentPadding = PaddingValues(bottom = 8.dp)) {
        if (data.flag("cached") && !data.flag("missing")) item {
            val at = Instant.ofEpochMilli(data.id("readAt").toLongOrNull() ?: 0).atZone(zone)
            val whenRead = when (at.toLocalDate()) { w.day -> "today"; w.day.minusDays(1) -> "yesterday"; else -> at.toLocalDate().shortDay() }
            Small("Saved $whenRead, " + at.format(DateTimeFormatter.ofPattern(clockPattern())),Modifier.padding(horizontal = Phone.gutter))
        }
        if (showGrid) item {
            DateGrid(date,month,data.items(if (month) "days" else "week")) { w.selected = it }
        }
        if (month) item {
            Text(date.format(DateTimeFormatter.ofPattern(if (s.text.large) "EEE d MMM" else "EEEE d MMMM")),
                Modifier.padding(horizontal = 16.dp,vertical = 8.dp),style = MaterialTheme.typography.titleMedium)
        }
        if (showMap) item {
            DayMap(session,data,agents,now) { target ->
                val all = past + remaining
                val index = all.indexOfFirst { it["id"] == target["id"] && it["kind"] == target["kind"] }
                if (index >= 0) {
                    if (index < past.size) earlier = true
                    val pos = if (earlier || !fold) index else index - past.size
                    val count = listOf(showGrid,showMap,fold,line >= 0 && target.str("from").moment() > now).count { it }
                    scope.launch { withFrameNanos { }; state.animateScrollToItem(count + pos) }
                }
            }
        }
        if (fold) item {
            val info = earlierText(past,data.obj("earlier"))
            FlowRow(Modifier.fillMaxWidth().clickable { earlier = !earlier }.padding(horizontal = 16.dp)) {
                Box(Modifier.heightIn(min = Phone.touch).then(if (s.text.large) Modifier.fillMaxWidth() else Modifier.width(68.dp)),
                    contentAlignment = Alignment.CenterStart) { Tiny("Earlier",color = s.muted) }
                Row(Modifier.weight(1f).heightIn(min = 48.dp),verticalAlignment = Alignment.CenterVertically) {
                    Box(Modifier.width(40.dp),contentAlignment = Alignment.CenterStart) { Glyph("clock",s.muted,18.dp) }
                    Text(buildAnnotatedString {
                        info.forEachIndexed { i,part ->
                            if (i>0) append(", ")
                            if (part.endsWith("failed")) withStyle(SpanStyle(color = s.color("danger"))) { append(part) }
                            else append(part)
                        }
                    },Modifier.weight(1f))
                    Glyph(if (earlier) "up" else "down",s.muted,15.dp)
                }
            }
        }
        for (i in 0..list.size) {
            if (line == i) item {
                Row(Modifier.fillMaxWidth().padding(start = 16.dp,top = 3.dp,bottom = 3.dp),verticalAlignment = Alignment.CenterVertically) {
                    TimeOfDay(now,Modifier.widthIn(min = 68.dp).padding(end = 4.dp),s.link)
                    HorizontalDivider(color = s.link,thickness = 2.dp)
                }
            }
            if (i < list.size) item {
                val r = list[i]
                val original = entries.obj(r.str("id"))
                DayItem(w,r,original,date,agents,write && "calendar.run" in w.available.value,{ w.run = original.with("date" to r["date"],"form" to formId()) }) {
                    when {
                        r.needs() -> w.requestFor(session,r,go)
                        r.str("kind") == "entry" && original.isNotEmpty() -> w.edit("calendar",original)
                        r.str("kind") == "task" -> w.editTask(r)
                        r.str("conversation_id").isNotBlank() -> go("conversation:" + r.str("conversation_id"))
                        r.str("project_id").isNotBlank() -> go("project:" + r.str("project_id"))
                        else -> w.detail = r
                    }
                }
            }
        }
        if (data.flag("missing")) item { Small("Not saved on this device. Connect to see this day.",Modifier.padding(16.dp)) }
        else if (rows.isEmpty()) item { Small(if (query.isBlank()) "Nothing planned for this day." else "No matches.",Modifier.padding(16.dp)) }
        if (write && rows.isEmpty()) item { LinkButton("Add entry") { w.edit("calendar") } }
        if (!month && today && undated.isNotEmpty()) {
            item {
                Row(Modifier.fillMaxWidth().clickable { showUndated = !showUndated }.heightIn(min = Phone.touch)
                    .padding(horizontal = Phone.gutter),verticalAlignment = Alignment.CenterVertically) {
                    Text("No date (${undated.size})",Modifier.weight(1f),fontWeight = FontWeight.Medium)
                    Glyph(if (showUndated) "up" else "down",s.muted,15.dp)
                }
            }
            if (showUndated) items(undated) { task ->
                Box(Modifier.padding(horizontal = Phone.gutter)) { TaskRow(session,task,go) }
            }
        }
    }
}

@Composable private fun DateGrid(date: LocalDate,month: Boolean,days: List<RowData>,pick: (LocalDate) -> Unit) {
    val s = style
    val first = if (month) date.withDayOfMonth(1).weekStart() else date.weekStart()
    val last = if (month) date.withDayOfMonth(date.lengthOfMonth()).weekStart().plusDays(6) else first.plusDays(6)
    val size = with(LocalDensity.current) { s.text.steps.getValue("tiny").map.dp.toSp() }
    val labels = DateTimeFormatter.ofPattern("EEE")
    Column(Modifier.fillMaxWidth().pointerInput(date,month) {
        var distance = 0f
        detectHorizontalDragGestures(onDragStart = { distance = 0f },onDragEnd = {
            if (abs(distance) > 40.dp.toPx()) {
                val amount = if (distance > 0) -1L else 1L
                pick(if (month) date.plusMonths(amount) else date.plusWeeks(amount))
            }
        }) { event,dx -> event.consume(); distance += dx }
    }.then(if (LocalConfiguration.current.screenWidthDp < 324) Modifier.horizontalScroll(rememberScrollState()) else Modifier)
        .padding(horizontal = 8.dp,vertical = 4.dp)) {
        val width = (LocalConfiguration.current.screenWidthDp.dp - (if (s.wide) 100.dp else 16.dp)).coerceAtLeast(308.dp)
        if (month) Row(Modifier.width(width)) {
            repeat(7) { Box(Modifier.weight(1f),contentAlignment = Alignment.Center) { Text(first.plusDays(it.toLong()).format(labels),
                fontSize = size,color = s.faint,style = MaterialTheme.typography.labelSmall) } }
        }
        first.daysThrough(last).toList().chunked(7).forEach { week ->
            Row(Modifier.width(width)) {
                for (day in week) {
                    val dots = days.find { it.str("date") == day.toString() }
                    val selected = day == date
                    val tint = when {
                        selected -> s.ink
                        day == LocalDate.now() -> s.link
                        month && day.month != date.month -> s.faint
                        else -> s.muted
                    }
                    val label = day.format(DateTimeFormatter.ofPattern("EEEE d MMMM")) +
                        (if (dots?.flag("you")==true) ", your entries" else "") +
                        (if (dots?.flag("agents")==true) ", agents and tasks" else "")
                    Column(Modifier.weight(1f).heightIn(min = if (month) 46.dp else 56.dp)
                        .then(if (selected) Modifier.background(s.color("raised"),MaterialTheme.shapes.medium)
                            .then(if (month) Modifier.border(1.dp,s.edge,MaterialTheme.shapes.medium) else Modifier) else Modifier)
                        .semantics { this.selected = selected; contentDescription = label }
                        .clickable { pick(day) },verticalArrangement = Arrangement.Center,horizontalAlignment = Alignment.CenterHorizontally) {
                        if (!month) Text(day.format(labels),fontSize = size,color = tint,style = MaterialTheme.typography.labelSmall)
                        Text(day.dayOfMonth.toString(),color = tint,fontWeight = FontWeight.SemiBold)
                        Row(Modifier.height(8.dp),verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                            if (dots?.flag("you")==true) Dot(s.color("own"))
                            if (dots?.flag("agents")==true) Dot(s.faint)
                        }
                    }
                }
            }
        }
        if (month) Row(verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Dot(s.color("own")); Tiny("You"); Dot(s.faint); Tiny("Agents and tasks")
        }
    }
    HorizontalDivider(color = s.color("line"))
}
@Composable private fun Dot(color: Color) { Spacer(Modifier.size(5.dp).background(color,CircleShape)) }

@Composable private fun DayMap(session: Session,data: RowData,agents: List<Agent>,now: Instant,jump: (RowData) -> Unit) {
    val s = style
    val bars = data.items("map")
    val chats by session.client.conversations.collectAsState()
    val owners = remember(data,agents,chats) {
        bars.filter { it.str("who") != "person" }.associateWith { bar ->
            val item = data.items("items").find { it["id"] == bar["id"] && it["kind"] == bar["kind"] } ?: bar
            item.doer(data.obj("entries").obj(bar.str("id")),chats,agents).let { (id,name) -> id.ifEmpty { name } }
        }
    }
    fun lane(b: RowData) = owners[b] ?: "You"
    val groups = (bars.map(::lane).distinct() - "You").sortedBy { id ->
        agents.indexOfFirst { it.id == id }.takeIf { it >= 0 } ?: Int.MAX_VALUE
    }
    fun laneName(id: String) = agents.find { it.id == id }?.let { s.look.agentName(it) } ?: id
    val lanes = listOf("You") + groups.take(5) + if (groups.size>5) listOf("+${groups.size-5}") else emptyList()
    val colors = lanes.map { if (it=="You") s.color("own") else Color(android.graphics.Color.parseColor(agentShades(s.look.agentColor(it),s.colors).bar)) }
    val font = s.text.steps.getValue("tiny").map
    val px = with(LocalDensity.current) { font.dp.toSp() }
    val laneHeight = (font*1.12).dp.coerceAtLeast(16.dp)
    val start = data.str("from").moment().toEpochMilli()
    val span = (data.str("to").moment().toEpochMilli()-start).toFloat()
    fun x(t: Instant) = (t.toEpochMilli()-start)/span
    fun y(b: RowData) = lanes.indexOf(lane(b)).takeIf { it>=0 } ?: lanes.lastIndex
    val short = s.text.large
    val use24 = when (s.doc.obj("thread").str("clock")) { "12" -> false; "24" -> true; else -> android.text.format.DateFormat.is24HourFormat(LocalContext.current) }
    Row(Modifier.padding(horizontal = 16.dp,vertical = 6.dp)) {
        Column(Modifier.width(if (short) 50.dp else 68.dp).padding(top = laneHeight)) {
            lanes.forEach { id ->
                val label = if (short && id != "You") laneName(id).take(2).uppercase() else laneName(id)
                Text(label,Modifier.height(laneHeight),color = if (id=="You") s.ink else s.muted,fontSize = px,lineHeight = px*1.08f,
                    maxLines = 1,overflow = TextOverflow.Ellipsis)
            }
        }
        Column {
            Row(Modifier.height(laneHeight)) {
                for (label in if (use24) listOf("00","06","12","18") else listOf("12 AM","6 AM","12 PM","6 PM"))
                    Text(label,Modifier.weight(1f),color = s.faint,fontSize = px,lineHeight = px*1.08f,maxLines = 1)
            }
            Canvas(Modifier.fillMaxWidth().height((laneHeight*lanes.size).coerceAtLeast(Phone.touch)).semantics {
                contentDescription = "Day map, " + lanes.joinToString { laneName(it) }
                onClick("Go to nearest event") { bars.minByOrNull { abs(x(it.str("from").moment())-x(now)) }?.let(jump); true }
            }.pointerInput(bars) {
                detectTapGestures { point ->
                    bars.minByOrNull {
                        abs(y(it)+.5f-point.y/laneHeight.toPx())*4 + abs(x(it.str("from").moment())-point.x/size.width)
                    }?.let(jump)
                }
            }) {
                repeat(4) { val a = size.width*it/4; drawLine(s.color("line"),Offset(a,0f),Offset(a,size.height),1.dp.toPx()) }
                for (bar in bars) {
                    val a = x(bar.str("from").moment())*size.width
                    val b = x(bar.str("to").takeIf { it.isNotBlank() }?.moment() ?: now)*size.width
                    val cy = laneHeight.toPx()*(y(bar)+.5f)
                    val h = 9.dp.toPx()
                    val width = max(6.dp.toPx(),b-a)
                    val left = min(a,size.width-width)
                    val planned = bar.str("from").moment()>now
                    drawRoundRect(colors[y(bar)],Offset(left,cy-h/2),Size(width,h),CornerRadius(2.dp.toPx()),
                        style = if (planned) Stroke(1.5.dp.toPx()) else androidx.compose.ui.graphics.drawscope.Fill)
                    if (bar.str("state")=="failed") for (i in listOf(-1,1)) {
                        val c = min(left+width+6.dp.toPx(),size.width-4.dp.toPx())
                        drawLine(s.color("danger"),Offset(c-3.dp.toPx(),cy+i*3.dp.toPx()),Offset(c+3.dp.toPx(),cy-i*3.dp.toPx()),2.dp.toPx())
                    }
                }
                if (x(now) in 0f..1f) drawLine(s.link,Offset(x(now)*size.width,0f),Offset(x(now)*size.width,size.height),2.dp.toPx())
            }
        }
    }
    HorizontalDivider(color = s.color("line"))
}

@Composable private fun DayItem(w: WorkStore, item: RowData, entry: RowData, date: LocalDate, agents: List<Agent>, run: Boolean, start: () -> Unit, click: () -> Unit) {
    val s = style
    val kind = item.str("kind")
    val state = item.str("state")
    val time = item.str("start")
    val own = kind=="entry" && item.str("who")=="person"
    val activity = item.obj("activity")
    val chats by w.client.conversations.collectAsState()
    val (face,group) = item.doer(entry,chats,agents)
    val doer = agents.find { it.id == face } ?: Agent(group,group,"")
    val note = when {
        item.needs() -> "Needs you"
        state == "working" || activity.str("is") == "working" -> "Working"
        state == "due" -> "Due now"
        kind == "task" -> listOf(when(state) { "late" -> "Late"; "done" -> "Done"; else -> "Task" },item.str("project_name")).filter { it.isNotBlank() }.joinToString(if (state == "task" || state == "open") " in " else ", ")
        state in endedStates || state in listOf("paused","ran") -> state.replaceFirstChar { it.uppercase() }
        kind == "entry" && item.str("who") == "agent" -> listOf(s.look.agentName(doer),
            if (state=="past") "Past" else "Starts when you say so").filter { it != "Agent" }.joinToString(" · ")
        else -> entry.listNote(item,w.zone)
    }
    val label: @Composable () -> Unit = {
        when {
            time.localDay(ZoneId.systemDefault()) != date -> Tiny(time.localDay(ZoneId.systemDefault()).format(DateTimeFormatter.ofPattern("d MMM")))
            time.length == 10 -> Tiny("All day")
            else -> TimeOfDay(time.moment())
        }
    }
    Column(Modifier.fillMaxWidth().clickable(onClick = click).padding(horizontal = 16.dp)) {
        if (s.text.large) label()
        Row(Modifier.heightIn(min = 48.dp),verticalAlignment = Alignment.CenterVertically) {
            if (!s.text.large) Box(Modifier.width(68.dp)) { label() }
            Row(Modifier.weight(1f).then(if (own) Modifier.clip(MaterialTheme.shapes.small).background(s.color("actionTint"))
                .drawStripe(s.color("own")).padding(horizontal = 12.dp) else Modifier).heightIn(min = 46.dp),
                verticalAlignment = Alignment.CenterVertically) {
                if (kind=="task") TaskBox(w,item)
                else if (!own) Box(Modifier.width(40.dp)) {
                    Disc(doer,28.dp)
                }
                Column(Modifier.weight(1f)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(item.str("title"),Modifier.weight(1f,false))
                        if (entry.id("remind").isNotBlank()) Box(Modifier.padding(start = 5.dp).semantics { contentDescription = "Reminder on" }) {
                            Glyph("bell",s.muted,14.dp)
                        }
                    }
                    val extra = activity.str("text",item.str("text"))
                    if (note.isNotBlank() || extra.isNotBlank()) ActivityNote(note,extra,when {
                        item.needs() -> s.color("attention")
                        note=="Working" -> s.link
                        state=="failed" || state=="late" -> s.color("danger")
                        else -> s.muted
                    })
                }
                if (state=="due" && run && entry.isNotEmpty()) Choice("Run now",false,click = start)
            }
        }
        HorizontalDivider(color = s.color("line"),thickness = Dp.Hairline)
    }
}
private fun Modifier.drawStripe(color: Color) = drawBehind { drawRect(color,size = Size(3.dp.toPx(),size.height)) }
