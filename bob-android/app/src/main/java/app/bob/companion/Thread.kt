package app.bob.companion

import android.content.ClipData
import android.content.ClipboardManager
import android.widget.Toast
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.text.input.*
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import app.bob.companion.look.*
import kotlinx.coroutines.launch
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.key.*
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.foundation.shape.RoundedCornerShape
import android.os.SystemClock
import kotlinx.serialization.json.*
import kotlinx.coroutines.delay

internal val Style.readingWidth: Dp get() = when (doc.obj("thread").str("width")) {
    "narrow" -> 520.dp
    "comfortable" -> 740.dp
    else -> Dp.Infinity
}

@Composable
fun ThreadScreen(session: Session, agents: List<Agent>, chats: List<Conversation>, messages: List<Message>,
                 running: Running?, go: (String) -> Unit, back: () -> Unit,
                 open: Boolean, toggle: () -> Unit, start: Modifier, end: Modifier) {
    val s = style
    val id = session.chat
    val client = session.client
    val real = client as? RealBob
    val draftChat = session.newThread?.takeIf { it.id==id }
    val chat = draftChat ?: chats.find { it.id == id }
    @Composable fun navigation() {
        if (!s.wide) IconAction("back","Go back",back)
        else if (open) IconAction("expand","Full screen",toggle)
        else IconAction("chats","Show chats",toggle)
    }
    if (chat == null) {
        Column { navigation(); Empty(if (chats.isEmpty()) "Choose an agent" else "This chat isn’t available.") }
        return
    }
    val more = real != null && id in real.more.collectAsState().value
    val agent = agents.find { it.id == chat.agent } ?: Agent(chat.agent,"Bob","")
    val name = s.look.agentName(agent)
    val thread = s.doc.obj("thread")
    val online = client.connected()
    val waiting by client.waiting.collectAsState()
    val cards = waiting.filter { it.conversation == id }
    val sending = real?.sending?.collectAsState()?.value.orEmpty()
    val needs = cards.isNotEmpty()
    val awaitingPerson = cards.any { it.key !in sending }
    // The box answers the card right above it. A phone that may only chat writes messages.
    val role = real?.link?.role?.collectAsState()?.value
    val question = cards.lastOrNull { it.kind == "question" }?.takeIf { role == null || role == "approve" }
    val decided = real?.decided?.collectAsState()?.value.orEmpty().filter { it.str("conversation_id") == id }
    val resumed = id in real?.resumed?.collectAsState()?.value.orEmpty()
    val missing = real?.missing?.collectAsState()?.value.orEmpty()
    val cramped = WindowInsets.ime.getBottom(androidx.compose.ui.platform.LocalDensity.current) > 0 &&
        androidx.compose.ui.platform.LocalConfiguration.current.screenHeightDp < 500
    // The app this chat is about, to open it from here.
    val work = client.work
    val offers by work.available.collectAsState()
    val maybe = "library.list" in offers && draftChat == null && (chat.title.startsWith("App · ") || chat.projectId.isNotBlank())
    LaunchedEffect(id,maybe,online) { if (maybe && online) work.load("/library") }
    val app = if (maybe) work.pages["/library"]?.items("items")?.of(chat) else null
    val openApp = rememberOpener(work)
    var sheet by rememberSaveable(id) { mutableStateOf("") }
    var selected by rememberSaveable(id) { mutableStateOf("") }
    var trail by remember { mutableStateOf(emptyList<Step>()) }
    val list = rememberLazyListState()
    val scope = session.workScope
    val maxWidth = s.readingWidth
    val queued = messages.filter { it.delivery == Delivery.Next }
    val ordinary = messages.filterNot { it.delivery == Delivery.Next }
    val partial = ordinary.lastOrNull()?.takeIf { running != null && it.id.isBlank() && !it.mine && it.request == running.request }
    val rows = if (partial == null) ordinary else ordinary.dropLast(1)
    var followBottom by rememberSaveable(id) { mutableStateOf(true) }
    LaunchedEffect(list) {
        snapshotFlow { list.isScrollInProgress to (list.firstVisibleItemIndex == 0 && list.firstVisibleItemScrollOffset == 0) }
            .collect { (scrolling,bottom) -> if (scrolling) followBottom = bottom }
    }
    // The list measures from its end. Hold the growing reply while the person reads further up,
    // and keep the place when the finished message takes over.
    val held = remember(id,followBottom,running?.request) { partial }
    val live = if (followBottom) partial else held ?: partial
    LaunchedEffect(list) {
        var old = -1 to 0
        snapshotFlow { list.firstVisibleItemIndex.let { i -> i to (list.layoutInfo.visibleItemsInfo.find { it.index == i }?.size ?: 0) } }.collect { next ->
            if (!followBottom && next.first == old.first && !list.isScrollInProgress) list.dispatchRawDelta((next.second - old.second).toFloat())
            old = next
        }
    }
    val jump = session.jumpTo
    LaunchedEffect(jump,rows.firstOrNull()?.id,more,online) {
        if (jump.isBlank()) return@LaunchedEffect
        val index = rows.indexOfLast { it.id == jump }
        if (index >= 0) {
            followBottom = false
            list.scrollToItem(cards.size + queued.size + (if (running == null) 0 else 1) + rows.lastIndex - index)
            session.jumpTo = ""
        } else if (online && more) real.older(id)
        else if (online && rows.isNotEmpty()) {
            session.jumpTo = ""
            session.feedback = "This message isn’t available."
        }
    }
    LaunchedEffect(messages.lastOrNull(),running != null,queued.size,cards) {
        if (jump.isBlank() && followBottom && !list.isScrollInProgress) list.scrollToItem(0)
    }
    val reply = rows.lastOrNull { !it.mine && it.id.isNotBlank() }
    val following = real?.followingLive?.collectAsState()?.value == true
    LaunchedEffect(id,reply,chat.unread,online,following) {
        if (reply != null && chat.unread && online && real != null && following) {
            snapshotFlow { list.layoutInfo.visibleItemsInfo.any { it.key == reply.id } }.collect {
                if (it) real.onScreen(id,reply.id)
            }
        }
    }
    fun change(action: String, title: String = chat.title) {
        scope.launch {
            if (client.changeChat(id,action,title)) {
                sheet = ""
                if ((action == "delete" || action == "archive") && session.route == "thread" && session.chat == id)
                    session.go("agents",s.look,true)
            }
        }
    }
    fun showSteps(items: List<Step>) { trail = items; sheet = "steps" }
    val close = { sheet = "" }
    // What each reply changed, under the message it belongs to.
    val changes = real?.changes
    val records = changes?.replies(id).orEmpty()
    val changedRows = rows.changesAt(records,running?.request.orEmpty())
    fun showChanges(reply: JsonObject) { selected = reply.str("id"); sheet = "changes" }
    val prefs = client.models.collectAsState().value[id] ?: empty
    val project = real?.projectDetails?.collectAsState()?.value?.get(id) ?: empty
    val stage = s.word("board." + project.str("board_column"))
    val due = runCatching { java.time.LocalDate.parse(project.str("due").take(10))
        .format(java.time.format.DateTimeFormatter.ofPattern("EEE")) }.getOrNull()
    when (sheet) {
        "steps" -> Sheet("Steps taken",close) { trail.forEach { StepRow(it,true) } }
        "changes" -> if (changes != null) ChangeSheet(session,changes,selected,close)
        "model" -> ModelSheet(session,id,prefs,close)
        "chats" -> Sheet(name,close) {
            chats.filter { it.agent == chat.agent }.sortedWith(chatOrder).forEach { row ->
                LinkButton(row.title) { close(); go("conversation:" + row.id) }
            }
            if (online) LinkButton(s.word("thread.new")) {
                session.startChat(chat.agent) { close(); go("conversation:$it") }
            }
        }
        "rename","edit" -> {
            val rename = sheet == "rename"
            var value by rememberSaveable { mutableStateOf(if (rename) chat.title else queued.find { it.request == selected }?.text.orEmpty()) }
            Sheet(if (rename) "Rename chat" else "Edit message",close,footer = {
                LinkButton("Save") {
                    if (value.isNotBlank()) {
                        if (rename) change("rename",value)
                        else scope.launch { if (client.changeQueue(id,selected,"edit",value)) close() }
                    }
                }
            }) { Entry(value,{ value = it },if (rename) "Name" else "Message",lines = if (rename) 1 else 5) }
        }
        "now" -> Sheet("Runs next",close) {
            LinkButton("Stop and send this") { scope.launch { client.changeQueue(id,selected,"now"); close() } }
        }
    }
    Column(Modifier.fillMaxSize(),horizontalAlignment = Alignment.CenterHorizontally) {
        if (!cramped) {
            Row(Modifier.fillMaxWidth().heightIn(min = Phone.thread).padding(vertical = 6.dp),verticalAlignment = Alignment.CenterVertically) {
                Row(start.weight(1f),verticalAlignment = Alignment.CenterVertically) {
                    navigation()
                    Disc(agent,state = if (awaitingPerson) "needs_you" else if (running != null) "working" else "")
                    Column(Modifier.weight(1f).heightIn(min = Phone.touch).clickable(onClickLabel = "Show chats with $name") { sheet = "chats" }
                        .padding(start = s.gap),verticalArrangement = Arrangement.Center) {
                        Text(name,style = MaterialTheme.typography.titleMedium)
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            val caption = chat.project.ifBlank { chat.title }
                            val info = if (s.text.large) caption else listOfNotNull(caption,stage.takeIf { it.isNotBlank() },due?.let { "due $it" }).joinToString(" · ")
                            Text(info,Modifier.weight(1f,fill = false),color = s.muted,style = MaterialTheme.typography.labelSmall,
                                maxLines = 2,overflow = TextOverflow.Ellipsis)
                            Glyph("down",s.faint,14.dp)
                        }
                    }
                }
                var menu by remember { mutableStateOf(false) }
                if (draftChat==null) Box(end) {
                    IconAction("more","Chat menu") { menu = true }
                    DropdownMenu(menu,{ menu = false }) {
                        val pid = project.str("id").ifEmpty { chat.projectId }
                        if (pid.isNotBlank() && "projects.get" in client.work.available.value)
                            DropdownMenuItem({ Text("Open project") },{ menu = false; go("project:$pid") })
                        val actions = listOf("rename" to "Rename","pin" to if (chat.pinned) "Unpin" else "Pin",
                            "archive" to if (chat.archived) "Unarchive" else "Archive","delete" to "Delete")
                        for ((key,label) in actions) DropdownMenuItem({ Column {
                            Text(label)
                            if (key == "delete" && real != null) Small("Archives on all devices")
                        } },{
                            menu = false
                            if (key == "rename") sheet = key else change(key)
                        },enabled = online)
                        if (prefs.isNotEmpty() && "model" in s.look.box(s.bars).behind)
                            DropdownMenuItem({ Text("Model") },{ menu = false; sheet = "model" })
                    }
                }
            }
            if (app != null && (online || app.isSite() || work.typed[app.str("id")] != null))
                Row(start.fillMaxWidth().padding(start = Phone.gutter,end = Phone.gutter,bottom = 6.dp)) {
                    OutlinedButton({ openApp(app) },Modifier.heightIn(min = Phone.tap),shape = MaterialTheme.shapes.medium,
                        border = BorderStroke(1.dp,s.edge),colors = ButtonDefaults.outlinedButtonColors(contentColor = s.ink)) {
                        Glyph("window",s.muted,18.dp)
                        Text("Open ${app.str("name")}",Modifier.padding(start = 8.dp),maxLines = 1,overflow = TextOverflow.Ellipsis)
                    }
                }
            // The divider spans the viewport behind both sliding panels.
            HorizontalDivider(Modifier.then(if (s.wide) Modifier.graphicsLayer { scaleX = 4f } else Modifier),
                color = s.color("line"))
        }
        if (id in missing && (online || messages.isEmpty())) Missing("messages",client)
        else if ("next:$id" in missing) Missing("waiting messages",client)
        else if ("waiting" in missing && chat.activity == "needs_you") Missing("requests",client)
        val compact = s.look.messages().agent == "compact"
        val gap = if (compact) s.gap / 2 else s.gap
        LazyColumn(Modifier.weight(1f).widthIn(max = maxWidth).fillMaxWidth(),state = list,
            reverseLayout = true,contentPadding = PaddingValues(horizontal = Phone.gutter,vertical = gap),
            verticalArrangement = Arrangement.spacedBy(gap,Alignment.Top)) {
            items(cards.asReversed(),key = { "waiting:" + it.key }) { item ->
                WaitingCard(session,item,chats,agents)
            }
            items(queued.asReversed(),key = { "queue:" + it.request }) { row ->
                Queued(row,online) { action ->
                    selected = row.request
                    if (action == "remove") scope.launch { client.changeQueue(id,row.request,action) } else sheet = action
                }
            }
            if (running != null) item("working") {
                Column {
                    if (!needs && thread.str("activity") != "off") Steps(running.trail.ifEmpty { running.steps.asTrail() },true,::showSteps)
                    if (live != null) Bubble(live)
                    records.find { running.request.isNotBlank() && it.str("reply") == running.request }
                        ?.let { ChangeLine(session,changes!!,it) { showChanges(it) } }
                }
            }
            if (draftChat==null && rows.isEmpty() && running == null && !needs && id !in missing) item { Small(s.word("composer.placeholder").replace("{agent}",name)) }
            items(rows.size,key = { n -> rows[rows.lastIndex - n].let { it.id.ifBlank { "local:${it.request}:$n" } } }) { n ->
                val message = rows[rows.lastIndex - n]
                Column(Modifier.fillMaxWidth(),horizontalAlignment = if (message.mine) Alignment.End else Alignment.Start) {
                    if (thread.str("names") == "always") Small(if (message.mine) "You" else name)
                    if (message.question.isNotEmpty()) {
                        val asked = message.asked.ifBlank { decided.find { it.decisionKey() == "question:" + message.question }?.str("title").orEmpty() }
                        if (asked.isNotBlank()) Small("You answered: $asked",Modifier.padding(start = 62.dp,bottom = 4.dp))
                    }
                    if (message.steps.isNotEmpty() && thread.str("activity") != "off")
                        Steps(message.trail.ifEmpty { message.steps.asTrail() },false,::showSteps)
                    if (message.text.isNotBlank() && (message.failure.isEmpty() || message.failure.flag("partial"))) Bubble(message)
                    changedRows[rows.lastIndex - n]?.let { ChangeLine(session,changes!!,it) { showChanges(it) } }
                    when {
                        message.delivery == Delivery.Failed -> Row(verticalAlignment = Alignment.CenterVertically) {
                            Small("Not sent",color = s.color("danger"))
                            if (real != null) LinkButton("Try again") {
                                if (message.id.isBlank()) real.retry(id,message.request) else real.submit(id,message.text,false)
                            }
                        }
                        message.pending -> Small(if (online) "Waiting to send" else "Sends when connected")
                        message.failure.isNotEmpty() || message.stopped -> {
                            val previous = rows.subList(0,rows.lastIndex - n)
                            val last = previous.askedFor(message)
                            ReplyProblem(message,n == 0 && running == null && !needs && queued.isEmpty(),last != null,online) { action ->
                                when (action) {
                                    "model" -> sheet = "model"
                                    "new_chat" -> session.startChat(chat.agent) { go("conversation:$it") }
                                    else -> {
                                        val text = if (action == "continue") "continue" else last?.text
                                        if (text != null) scope.launch { client.send(id,text) }
                                    }
                                }
                            }
                        }
                        !message.mine && n == 0 && running == null && !needs && !resumed -> {
                            val context = LocalContext.current
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                TimeLabel(message.time)
                                IconAction("copy","Copy reply") {
                                    context.getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Reply",message.text))
                                }
                                val last = rows.askedFor(message)
                                if (last != null) IconAction("memory","Ask again") { scope.launch { client.send(id,last.text) } }
                            }
                            val options = remember(message.text) { options(message.text) }
                            options.forEach { option -> LinkButton(option) { scope.launch { client.send(id,option) } } }
                        }
                    }
                    // What was approved or denied stands where it happened.
                    val next = rows.getOrNull(rows.size - n)?.time ?: Long.MAX_VALUE
                    if (message.id.isNotBlank()) decided.filter { it.str("kind") != "question" && it.time("at") >= message.time && it.time("at") < next }
                        .reversed().forEach { Small("You ${it.outcome().lowercase()}: ${it.str("title").removeSuffix("?")}",
                            Modifier.align(Alignment.Start).padding(top = 8.dp)) }
                }
            }
            if (more) item("older") {
                LaunchedEffect(rows.firstOrNull()?.id) { if (online) real.older(id) }
                LinkButton("Earlier messages") { real.older(id) }
            }
        }
        when {
            awaitingPerson -> Small("Waiting for you",start.fillMaxWidth().padding(horizontal = Phone.gutter,vertical = 6.dp),s.ink,true)
            !needs && running != null -> Working(session,running,online,start,end)
            resumed -> Small("Bob is doing it now",start.fillMaxWidth().padding(horizontal = Phone.gutter,vertical = 6.dp),s.link,true)
        }
        val suggestion = rows.lastOrNull()?.takeIf { it.finishedNormally() && !needs && !resumed && running == null && queued.isEmpty() &&
            session.undo == null && s.doc.obj("composer").obj("suggest").flag("show") && it.suggestion.isNotBlank() }
        Composer(session,name,maxWidth,cramped,running != null,question,prefs,suggestion,go,{ sheet = "model" }) {
            followBottom = true
            list.requestScrollToItem(0)
        }
    }
}

// An answer to Bob's question is saved under the id of the request, after it.
internal fun List<Message>.askedFor(reply: Message) = firstOrNull { it.mine && it.request.isNotBlank() && it.request == reply.request }
    ?: lastOrNull { it.mine && it.question.isEmpty() } ?: lastOrNull { it.mine }

private fun List<String>.asTrail() = filter { it != "Working" }.mapIndexed { i,text -> Step("",0,n = i+1,text = text) }
private fun duration(ms: Long) = when {
    ms >= 60000 -> "${ms/60000} min"
    ms >= 1000 -> "${ms/1000} s"
    else -> "0 s"
}
@Composable private fun Steps(steps: List<Step>, working: Boolean, open: (List<Step>) -> Unit) {
    if (steps.isEmpty()) return
    val s = style
    val config = s.doc.obj("thread").obj("steps")
    val count = config.num("working")
    var expanded by rememberSaveable { mutableStateOf(if (working) count > 0 else config.str("done") == "open") }
    val shown = if (working && count > 0) steps.takeLast(count) else steps
    val total = steps.sumOf { it.duration ?: 0 }
    val label = "${steps.size} " + (if (steps.size == 1) "step" else "steps") +
        (if (working) " so far" else " taken") +
        (if (working && expanded && shown.size < steps.size) ", last $count shown"
        else if (!working && total >= 1000 && config.flag("times")) " · " + duration(total) else "")
    Row(Modifier.fillMaxWidth().heightIn(min = Phone.touch).clickable { expanded = !expanded },
        verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Glyph(if (expanded) "down" else "right",s.muted,16.dp)
        Small(label)
    }
    if (expanded) Column(Modifier.fillMaxWidth().heightIn(min = Phone.touch).clickable(onClickLabel = "See all steps") { open(steps) }) {
        shown.forEach { StepRow(it,false) }
    }
}

@Composable private fun StepRow(step: Step, full: Boolean) {
    val s = style
    val busy = step.duration == null && step.start > 0
    Row(Modifier.fillMaxWidth().heightIn(min = if (full) Phone.header else Phone.step),verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(s.gap)) {
        if (busy) Mark("working") else Glyph(when {
            step.ok == false -> "warning"
            "search" in step.tool -> "search"
            "read" in step.tool -> "file"
            else -> "check"
        },if (step.ok == false) s.color("danger") else s.muted,16.dp)
        Column(Modifier.weight(1f)) {
            Small(step.words(),color = if (busy) s.ink else s.muted)
            if (full && step.start > 0) Small(clockText(step.start) + when (step.ok) {
                true -> " · Finished"; false -> " · Failed"; else -> " · Working"
            })
        }
        if (s.doc.obj("thread").obj("steps").flag("times") && (busy || (step.duration ?: 0) >= 1000)) {
            val label = if (!busy) duration(step.duration!!) else {
                val now by produceState(System.currentTimeMillis(),step.start) {
                    while (true) { delay(1000); value = System.currentTimeMillis() }
                }
                "${(now-step.start).coerceAtLeast(0)/1000} s"
            }
            Text(label,style = MaterialTheme.typography.labelSmall,color = s.faint)
        }
    }
}

@Composable private fun ReplyProblem(message: Message, newest: Boolean, hasPrompt: Boolean, online: Boolean, act: (String) -> Unit) {
    val s = style
    val action = message.action()
    val reason = when {
        message.failure.isNotEmpty() -> message.failure.str("text","Could not finish")
        action == "resend" -> "This reply was cut short."
        else -> "Stopped"
    }
    Small(reason,color = if (message.failure.isEmpty()) s.muted else s.color("danger"))
    if (!newest) return
    val label = when (action) {
        "retry","later" -> "Try again"
        "resend" -> "Send again"
        "continue" -> "Continue"
        "model" -> "Choose model"
        "new_chat" -> "New chat"
        "settings" -> { Small("Fix this in Bob on the PC",bold = true); return }
        else -> return
    }
    if (!hasPrompt && action in setOf("retry","later","resend")) return
    val deadline = if (action == "later") message.retryTime() else 0L
    val ready by produceState(System.currentTimeMillis() >= deadline,deadline) {
        delay((deadline-System.currentTimeMillis()).coerceAtLeast(0))
        value = true
    }
    if (!ready) Small("Try again at " + java.text.DateFormat.getTimeInstance(java.text.DateFormat.SHORT).format(java.util.Date(deadline)))
    TextButton(onClick = { act(action) },enabled = ready && (online || action !in setOf("model","new_chat")),
        colors = ButtonDefaults.textButtonColors(contentColor = s.link,disabledContentColor = s.faint)) {
        Text(label,color = if (ready) androidx.compose.ui.graphics.Color(android.graphics.Color.parseColor(
            until(s.colors.getValue("link"),s.colors.getValue("ink"),listOf(s.colors.getValue("canvas"),s.colors.getValue("panel")),4.5))) else s.faint)
    }
}

@Composable private fun Working(session: Session, run: Running, online: Boolean, start: Modifier, end: Modifier) {
    val client = session.client
    val scope = session.workScope
    val now by produceState(System.currentTimeMillis(),run.lastFrame) {
        while (true) { value = System.currentTimeMillis(); delay(1000) }
    }
    HorizontalDivider(color = style.color("line"))
    Row(Modifier.fillMaxWidth().heightIn(min = Phone.field).padding(horizontal = Phone.gutter),
        verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(7.dp)) {
        Box(start) { Mark("working") }
        if ((run.stale || now - run.lastFrame >= 60000) && client is RealBob) {
            Small("No update for 1 min",Modifier.weight(1f).then(start))
            Box(end) { LinkButton("Check again") { client.checkAgain(run.key) } }
        } else {
            Text(buildAnnotatedString {
                withStyle(SpanStyle(color = style.ink,fontWeight = FontWeight.SemiBold)) { append("Working " + duration(now - run.since)) }
                append(" · last update ${(now-run.lastFrame).coerceAtLeast(0)/1000} s ago")
            },Modifier.weight(1f).then(start),color = style.muted,style = MaterialTheme.typography.bodySmall)
        }
        Box(end.heightIn(min = Phone.touch).clickable(enabled = online) { scope.launch { client.stop(run.key) } },
            contentAlignment = Alignment.Center) {
            Row(Modifier.border(1.dp,style.edge,MaterialTheme.shapes.medium).padding(horizontal = 12.dp,vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Box(Modifier.size(9.dp).background(style.color("danger")))
                Small("Stop",color = style.ink,bold = true)
            }
        }
    }
}

@Composable private fun Queued(row: Message, online: Boolean, action: (String) -> Unit) {
    val s = style
    Column(Modifier.fillMaxWidth(),horizontalAlignment = Alignment.End) {
        val hold = if (row.editable && online) Modifier.combinedClickable(onClick = { action("edit") },
            onLongClickLabel = "Stop and send this",onLongClick = { action("now") }) else Modifier
        Text(row.text,hold.drawBehind {
            val r = (s.radius * 4 / 3).toPx()
            drawRoundRect(s.edge,cornerRadius = CornerRadius(r,r),style = Stroke(1.dp.toPx(),
                pathEffect = PathEffect.dashPathEffect(floatArrayOf(4.dp.toPx(),3.dp.toPx()))))
        }.heightIn(min = Phone.touch).padding(s.gap))
        FlowRow {
            Small("Runs next",Modifier.align(Alignment.CenterVertically))
            if (row.editable && online) {
                LinkButton("Edit") { action("edit") }
                LinkButton("Remove") { action("remove") }
            }
        }
    }
}

@Composable private fun ModelSheet(session: Session, id: String, prefs: JsonObject, close: () -> Unit) {
    val client = session.client
    val scope = session.workScope
    val online = client.connected()
    val choices = prefs.items("choices")
    val effective = prefs.obj("effective")
    val automatic = effective.str("source") != "conversation"
    val effort = prefs.obj("effort")
    fun save(patch: JsonObject) { scope.launch { client.model(id,patch) } }
    Sheet("Model for this chat",close,"Starts with the next reply",footer = {
        if (effort.ids("choices").isNotEmpty()) {
            HorizontalDivider(color = style.color("line"))
            Small("Effort   More thinking takes longer")
            Row(Modifier.horizontalScroll(rememberScrollState()),horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                for (value in listOf("") + effort.ids("choices")) {
                    val name = when (value) {
                        "" -> "Normal"; "xhigh","extra_high" -> "Extra high"
                        else -> value.replaceFirstChar(Char::uppercase)
                    }
                    Choice(name,effort.str("value") == value) {
                        if (online) save(field("effort",if (value.isEmpty()) JsonNull else JsonPrimitive(value)))
                    }
                }
            }
        }
    }) {
        if (prefs.isEmpty() || client is RealBob && "model:$id" in client.missing.collectAsState().value) {
            Small("Could not load the models.")
            LinkButton("Try again") { scope.launch { client.model(id) } }
            return@Sheet
        }
        @Composable fun option(choice: JsonObject?) {
            val active = if (choice == null) automatic else !automatic &&
                choice.str("backend") == effective.str("backend") && choice.str("model") == effective.str("model")
            val enabled = choice == null || choice["available"] != JsonPrimitive(false)
            Row(Modifier.fillMaxWidth().heightIn(min = Phone.thread).semantics { selected = active; role = Role.RadioButton }
                .clickable(enabled = online && enabled) { save(modelPatch(choice)) },verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(style.gap)) {
                Pick(active)
                Column {
                    Text(choice?.displayName(choices) ?: "Automatic",fontWeight = FontWeight.Medium,
                        color = if (enabled) style.ink else style.muted)
                    if (choice == null) {
                        val model = prefs.obj("automatic").displayName(choices)
                        Small(if (model.isBlank()) "Bob picks" else "Bob picks, now $model")
                    } else if (choice.str("reason").isNotBlank()) Small(choice.str("reason"))
                }
            }
        }
        option(null)
        for ((where,group) in choices.groupBy { it.str("where") }) {
            if (where.isNotEmpty()) Small(if (where == "home") "At home" else "Online",bold = true)
            for (choice in group) option(choice)
        }
    }
}

@Composable private fun Composer(session: Session, agent: String, maxWidth: Dp, cramped: Boolean, working: Boolean, question: Waiting?,
                                 prefs: JsonObject, suggestion: Message?, go: (String) -> Unit, model: () -> Unit, sent: () -> Unit) {
    val s = style
    val id = session.chat
    val real = session.client as? RealBob
    val saved = real?.drafts?.collectAsState()?.value?.get(id) ?: session.draft(id)
    val editor = remember(id) { TextFieldState(saved) }
    val draft = editor.text.toString()
    LaunchedEffect(id,real) {
        if (real != null) session.migrateDraft(id,real)
        snapshotFlow { editor.text.toString() }.collect { text ->
            if (text != (real?.drafts?.value?.get(id) ?: session.draft(id))) {
                val next = pageAfterEdit(session.route,session.chat,id)
                if (next != session.route) session.go("conversation:$id",s.look)
                session.type(id,text)
            }
        }
    }
    LaunchedEffect(saved) {
        if (saved != editor.text.toString() && draft == editor.text.toString()) editor.setTextAndPlaceCursorAtEnd(saved)
    }
    val scope = session.workScope
    val composer = s.doc.obj("composer")
    val controls = s.look.box(s.bars).shown
    val enter = composer.obj("enter").str(s.bars) == "send"
    val keyboard = composer.obj("accept").str(s.bars) == "enter"
    val layout = if (cramped) "line" else composer.obj("layout").str(s.bars)
    val left = s.doc.obj("narrow").str("hand") == "left"
    val offer = suggestion?.takeIf { draft.isEmpty() }
    val since = remember(id,offer) { SystemClock.elapsedRealtime() }
    var lines by remember(offer) { mutableIntStateOf(3) }
    val focus = remember { FocusRequester() }
    val ime = LocalSoftwareKeyboardController.current
    var editing by remember(id) { mutableStateOf(false) }
    fun fill() {
        if (offer == null) return
        editing = true
        editor.setTextAndPlaceCursorAtEnd(offer.suggestion)
        focus.requestFocus()
        ime?.show()
    }
    fun send(byEnter: Boolean = false) {
        if (offer != null) {
            when (acceptance(SystemClock.elapsedRealtime()-since,byEnter,keyboard,offer.canSend,lines)) {
                Acceptance.Fill -> fill()
                Acceptance.Delay -> {
                    editing = false
                    ime?.hide()
                    session.suggest(id,offer.suggestion)
                    sent()
                }
                Acceptance.Ignore -> Unit
            }
            return
        }
        if (draft.isBlank()) return
        if (question != null) {
            if (real != null && question.key in real.sending.value) return
            if (real != null && real.drafts.value[id] != draft) real.edit(id,draft)
            if (session.decide(question,true,draft,composer = true)) sent()
            return
        }
        val newChat = session.newThread?.takeIf { it.id==id }
        if (newChat!=null) {
            val text = editor.text.toString()
            if (text.isBlank() || session.chat!=id) return // Already sent by the tap before.
            if (real!=null && real.drafts.value[id]!=text) real.edit(id,text)
            session.sendFirst(newChat,text)
            editor.clearText() // This box must not save the sent text again.
        } else if (real != null) {
            val text = editor.text.toString()
            if (text.isBlank()) return // Already sent by the tap before.
            if (real.drafts.value[id] != text) real.edit(id,text)
            real.submit(id,text,true)
            if (id !in real.drafts.value) editor.clearText() // Kept when it could not be sent.
        }
        else scope.launch { session.client.send(id,draft); session.type(id,"") }
        sent()
    }
    val keys = WindowInsets.ime
    val density = androidx.compose.ui.platform.LocalDensity.current
    LaunchedEffect(id) {
        val started = id==session.justStarted
        session.justStarted = ""
        if (started || id==session.newThread?.id) {
            editing = !started || keys.getBottom(density) > 0 // After a first message the keyboard stays as it was.
            focus.requestFocus()
            if (editing) ime?.show()
        }
    }
    // Focus the real editor without raising the IME. Android otherwise spends
    // the first hardware Enter moving focus from touch mode to the Back button.
    LaunchedEffect(id,offer) {
        // Leave the keyboard alone while the person writes, also when the box is emptied again.
        if (offer != null && !editing) {
            focus.requestFocus()
            ime?.hide()
        }
    }
    val label = s.word("composer.send")
    val shape = MaterialTheme.shapes.large
    val answering = question != null && question.key in real?.sending?.collectAsState()?.value.orEmpty()
    val enabled = !answering && (draft.isNotBlank() || offer != null)
    val box = Modifier.background(s.color("panel"),shape).border(1.dp,s.edge,shape)
    val action: @Composable () -> Unit = {
        Box(Modifier.size(Phone.touch).semantics { contentDescription = label }
            .clickable(enabled = enabled,role = Role.Button) { send() },contentAlignment = Alignment.Center) {
            Box(Modifier.size(Phone.send).then(if (offer != null) Modifier.border(1.dp,s.link,MaterialTheme.shapes.medium)
                else Modifier.background(s.color(if (enabled) "action" else "raised"),MaterialTheme.shapes.medium)),
                contentAlignment = Alignment.Center) {
                Glyph("send",when { offer != null -> s.link; enabled -> s.color("actionInk"); else -> s.faint })
            }
        }
    }
    val input: @Composable (Modifier) -> Unit = { modifier ->
        val hint = offer?.suggestion ?: when {
            question != null -> "Your answer"
            working -> "Write the next message"
            else -> s.word("composer.placeholder").replace("{agent}",agent)
        }
        // A tap opens the keyboard with the suggestion still a hint: the first letter replaces it.
        val uiScope = rememberCoroutineScope()
        BasicTextField(editor,modifier.keepCursor(editor).focusRequester(focus)
            .pointerInput(id) { awaitEachGesture { awaitFirstDown(false,PointerEventPass.Initial); editing = true } }
            .semantics { contentDescription = hint }
            .onPreviewKeyEvent {
                val hardware = it.nativeKeyEvent.flags and android.view.KeyEvent.FLAG_SOFT_KEYBOARD == 0
                val down = it.type == KeyEventType.KeyDown && it.nativeKeyEvent.repeatCount == 0
                when {
                    it.key != Key.Enter && it.key != Key.NumPadEnter -> false
                    hardware && it.isShiftPressed -> {
                        if (down) editor.edit { replace(selection.min,selection.max,"\n") }
                        true
                    }
                    it.isShiftPressed -> false
                    hardware || offer != null || enter || session.undo?.first == id && editor.text.isEmpty() -> {
                        if (down) send(true)
                        true
                    }
                    else -> false
                }
            },textStyle = MaterialTheme.typography.bodyLarge.copy(color = s.ink),cursorBrush = SolidColor(if (offer != null) Color.Transparent else s.link),
            inputTransformation = InputTransformation {
                if (acceptLineBreak(originalText.toString(),asCharSequence().toString(),offer!=null,keyboard,question!=null)) {
                    revertAllChanges()
                    uiScope.launch {
                        withFrameNanos { }
                        if (editor.text.isEmpty() && session.undo==null && session.client.waiting.value.none { it.conversation==id })
                            send(true)
                    }
                }
            },
            lineLimits = TextFieldLineLimits.MultiLine(maxHeightInLines = if (cramped) 2 else 5),
            keyboardOptions = KeyboardOptions(showKeyboardOnFocus = editing,imeAction = if (enter) ImeAction.Send else ImeAction.Default),
            onKeyboardAction = { send(true) },
            decorator = { field ->
                Box(Modifier.fillMaxWidth().heightIn(min = Phone.touch).padding(horizontal = 8.dp),
                    contentAlignment = Alignment.CenterStart) {
                    field()
                    if (draft.isEmpty()) Text(hint,color = if (offer != null) s.color("suggest") else s.muted,maxLines = 2,overflow = TextOverflow.Ellipsis,
                        onTextLayout = { lines = if (it.hasVisualOverflow) 3 else it.lineCount })
                }
            })
    }
    val tools: @Composable (Modifier) -> Unit = { modifier ->
        Row(modifier.horizontalScroll(rememberScrollState()),verticalAlignment = Alignment.CenterVertically) {
            for (key in controls) {
                if (key == "model" && (prefs.isNotEmpty() || real != null && "model:$id" in real.missing.collectAsState().value) && s.doc.obj("thread").obj("show").flag("model")) {
                    val name = prefs.obj("effective").displayName(prefs.items("choices"))
                    Box(Modifier.heightIn(min = Phone.touch).clickable(onClickLabel = "Choose model",onClick = model),
                        contentAlignment = Alignment.Center) {
                        Row(Modifier.background(s.color("raised"),MaterialTheme.shapes.medium).padding(horizontal = 9.dp,vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically) {
                            Text(name.ifBlank { if (prefs.isEmpty()) "Models unavailable" else "Automatic" },style = MaterialTheme.typography.labelSmall,fontWeight = FontWeight.Medium)
                            Glyph("down",s.ink,14.dp)
                        }
                    }
                }
                if (':' in key) LinkButton(s.title(key)) { go(key) }
            }
        }
    }
    Column(Modifier.widthIn(max = maxWidth).fillMaxWidth().onSizeChanged { session.composerHeight = it.height }.padding(horizontal = 10.dp,vertical = 6.dp)
        .then(if (layout == "below") Modifier else box).padding(horizontal = 6.dp,vertical = 3.dp)) {
        // The box has one place for both layouts. Moving it would take the cursor away and close the keyboard.
        val line = layout == "line"
        Row(Modifier.fillMaxWidth(),verticalAlignment = Alignment.CenterVertically) {
            if (line && left) action()
            if (line) tools(Modifier.widthIn(max = 104.dp))
            input(Modifier.weight(1f).then(if (layout == "below") box else Modifier))
            if (line && !left) action()
        }
        if (!line) Row(Modifier.fillMaxWidth(),verticalAlignment = Alignment.CenterVertically) {
            if (left) action()
            tools(Modifier.weight(1f))
            if (offer != null) Text(s.word("composer.suggested"),Modifier.weight(1.3f).clickable { fill() }
                .heightIn(min = Phone.touch).padding(top = 10.dp),color = s.muted,style = MaterialTheme.typography.labelSmall)
            if (!left) action()
        }
    }
}

@Composable private fun Bubble(message: Message) {
    val s = style
    val look = s.look.messages()
    val bubble = (if (message.mine) look.you else look.agent) == "bubble"
    val background = if (!bubble) Color.Transparent else if (message.mine) s.color("userBubble") else s.color("agentBubble")
    val ink = if (bubble && message.mine) s.color("userBubbleInk") else s.ink
    val compact = !message.mine && look.agent == "compact"
    val r = s.radius * 4 / 3
    if (look.lines) HorizontalDivider(color = s.color("line"))
    val modifier = if (message.mine) Modifier.padding(start = 62.dp) else Modifier.fillMaxWidth()
    val shape = if (message.mine) RoundedCornerShape(r,r,s.radius / 3,r) else MaterialTheme.shapes.large
    Column(modifier.background(background,shape).padding(horizontal = if (bubble) s.gap else 0.dp,
        vertical = if (bubble) 8.dp else 0.dp),verticalArrangement = Arrangement.spacedBy(if (compact) s.gap / 4 else s.gap / 2)) {
        CompositionLocalProvider(LocalContentColor provides ink,LocalTextStyle provides
            (if (compact) MaterialTheme.typography.bodySmall else MaterialTheme.typography.bodyLarge)) {
            SelectionContainer {
                Column(verticalArrangement = Arrangement.spacedBy(if (compact) s.gap / 4 else s.gap / 2)) {
                    if (message.mine) Text(message.text) else Markdown(message.text)
                }
            }
        }
    }
}

@Composable
fun Code(value: String) {
    val s = style
    val context = LocalContext.current
    Surface(Modifier.fillMaxWidth(),shape = MaterialTheme.shapes.medium,color = s.color("code"),contentColor = s.color("ink")) {
        Column(Modifier.padding(horizontal = s.gap).padding(bottom = s.gap)) {
            Box(Modifier.align(Alignment.End)) {
                DisableSelection {
                    LinkButton("Copy") {
                        context.getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Code",value))
                    }
                }
            }
            SelectionContainer {
                Text(value,Modifier.horizontalScroll(rememberScrollState()),softWrap = false,style = MaterialTheme.typography.bodyMedium,fontFamily = s.mono)
            }
        }
    }
}

internal val spans = Regex("""\*\*(.+?)\*\*|`([^`]+)`|\[([^]]+)]\((https?://(?:[^()\s]|\([^()\s]*\))+)\)|(?<![\w*])\*([^*\s](?:[^*]*[^*\s])?)\*(?![\w*])|~~(.+?)~~|(https?://(?:[^()\s<>|]|\([^()\s<>|]*\))*(?:[^()\s<>|.,;:!?'"\]]|\([^()\s<>|]*\)))""")

@Composable
private fun inline(text: String): AnnotatedString {
    val s = style
    return buildAnnotatedString {
        var pos = 0
        for (match in spans.findAll(text)) {
            append(text.substring(pos,match.range.first))
            val (_,bold,mono,label,url) = match.groupValues
            val (italic,struck,plain) = match.groupValues.drop(5)
            when {
                bold.isNotEmpty() -> withStyle(SpanStyle(fontWeight = FontWeight.SemiBold)) { append(bold) }
                mono.isNotEmpty() -> withStyle(SpanStyle(fontFamily = s.mono)) { append(mono) }
                italic.isNotEmpty() -> withStyle(SpanStyle(fontStyle = androidx.compose.ui.text.font.FontStyle.Italic)) { append(italic) }
                struck.isNotEmpty() -> withStyle(SpanStyle(textDecoration = androidx.compose.ui.text.style.TextDecoration.LineThrough)) { append(struck) }
                plain.isNotEmpty() -> withLink(LinkAnnotation.Url(plain,TextLinkStyles(SpanStyle(color = s.link)))) { append(plain) }
                else -> withLink(LinkAnnotation.Url(url,TextLinkStyles(SpanStyle(color = s.link)))) { append("$label ($url)") }
            }
            pos = match.range.last + 1
        }
        append(text.substring(pos))
    }
}

// A block for the app itself, such as the data of a card. The card shows it; as text it is no use to a person.
internal fun forTheApp(line: String) = line.trimStart().startsWith("```bob-")

@Composable
internal fun Markdown(text: String) {
    val lines = text.lines()
    var i = 0
    while (i < lines.size) {
        val line = lines[i++].trim()
        when {
            line.startsWith("```") -> {
                val start = i
                while (i < lines.size && !lines[i].trimStart().startsWith("```")) i++
                val body = lines.subList(start,i).joinToString("\n")
                val action = if (line.startsWith("```bob-action")) suggested(body) else null
                // Half a block while Bob is still writing is not worth reading either.
                if (action != null) Panel {
                    Text(action.first,style = MaterialTheme.typography.titleMedium)
                    action.second.forEach { Text(it) }
                } else if (!forTheApp(line)) Code(body)
                i++
            }
            line.startsWith('|') -> {
                val start = i - 1
                while (i < lines.size && lines[i].trimStart().startsWith('|')) i++
                val rows = lines.subList(start,i).map { it.trim().trim('|').split('|').map(String::trim) }
                    .filterNot { row -> row.all { it.trim(':','-').isEmpty() } }
                Table(rows)
            }
            line.startsWith("#") -> Text(inline(line.trimStart('#',' ')),style = MaterialTheme.typography.titleLarge)
            line.startsWith("- ") || line.startsWith("* ") -> Text(inline("•  " + line.drop(2)))
            line.startsWith("> ") -> Text(inline(line.drop(2)),Modifier.padding(start = 12.dp),color = style.muted)
            line.isNotBlank() -> Text(inline(line))
        }
    }
}

@Composable
private fun Table(rows: List<List<String>>) {
    if (rows.isEmpty()) return
    val measurer = rememberTextMeasurer()
    val density = androidx.compose.ui.platform.LocalDensity.current
    val heading = MaterialTheme.typography.labelSmall
    val body = MaterialTheme.typography.bodyMedium
    val columns = rows.maxOf { it.size }
    // Share a measured width across each column. Longer tables can still pan as one unit.
    val widths = remember(rows, density, heading, body) {
        List(columns) { col ->
            val widest = rows.mapIndexed { n, row ->
                measurer.measure(row.getOrNull(col).orEmpty().replace("**",""), if (n == 0) heading else body.copy(fontWeight = FontWeight.SemiBold)).size.width
            }.max()
            with(density) { widest.toDp() } + 12.dp
        }
    }
    BoxWithConstraints(Modifier.fillMaxWidth()) {
        val extra = maxOf(0.dp, maxWidth - widths.fold(0.dp) { a, b -> a + b }) / columns
        Column(Modifier.horizontalScroll(rememberScrollState()).width(IntrinsicSize.Max)) {
            rows.forEachIndexed { n, row ->
                Row {
                    row.forEachIndexed { col, text ->
                        Text(inline(text),Modifier.width(widths[col] + extra).padding(5.dp),
                            style = if (n == 0) heading else body)
                    }
                }
                HorizontalDivider(color = style.color("line"))
            }
        }
    }
}

internal fun acceptLineBreak(before: String, after: String, offered: Boolean, keyboard: Boolean, waiting: Boolean) =
    before.isEmpty() && after=="\n" && offered && keyboard && !waiting
