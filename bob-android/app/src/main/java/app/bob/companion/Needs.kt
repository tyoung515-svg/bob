package app.bob.companion

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import app.bob.companion.link.id
import app.bob.companion.look.*
import androidx.activity.compose.BackHandler
import kotlinx.serialization.json.JsonObject
import kotlinx.coroutines.launch
import java.text.DateFormat
import java.time.ZoneId
import java.util.Date

@Composable fun Needs(session: Session, waiting: List<Waiting>, chats: List<Conversation>, agents: List<Agent>) {
    val s = style
    val client = session.client
    val state = rememberLazyListState()
    val scope = rememberCoroutineScope()
    val online = client.connected()
    val real = client as? RealBob
    val decisions = real?.decisions?.collectAsState()?.value.orEmpty()
    val sorted = waiting.longestFirst()
    var expanded by rememberSaveable { mutableStateOf(false) }
    var opened by session::decision
    val offers = real?.offers?.collectAsState()?.value.orEmpty()
    val missing = real?.missing?.collectAsState()?.value.orEmpty()
    val detail = decisions.find { it.decisionKey() == opened }
    LaunchedEffect(detail,opened) { if (detail == null) opened = "" }
    val look = s.look
    fun showChat(row: JsonObject) {
        val id = row.str("conversation_id")
        if (chats.none { it.id == id }) {
            session.feedback = "This chat isn’t available."
            return
        }
        session.go("conversation:$id",look)
        session.jumpTo = row.str("message_id")
    }
    if (detail != null && real != null && session.card.isBlank()) {
        BackHandler { opened = "" }
        DecisionPage(real,detail,agents,{ opened = "" },::showChat)
        return
    }
    val loading = real?.loading?.collectAsState()?.value == true
    LaunchedEffect(session.card,sorted,loading) {
        if (session.card.isBlank()) return@LaunchedEffect
        val index = sorted.indexOfFirst { it.key == session.card }
        if (index >= 0) { opened = ""; state.scrollToItem(index); session.card = "" }
        else if (!loading && online) {
            session.feedback = "This request changed or was answered elsewhere."
            session.card = ""
        }
    }
    // The cards arrive one after another. A list that stands at its top stays there.
    DisposableEffect(sorted.map { it.key }) {
        if (state.firstVisibleItemIndex == 0 && state.firstVisibleItemScrollOffset == 0) state.requestScrollToItem(0)
        onDispose { }
    }
    LazyColumn(Modifier.fillMaxSize(),state = state,contentPadding = PaddingValues(horizontal = s.gap,vertical = 4.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp)) {
        if (sorted.isEmpty() && loading) items(3) {
            Box(Modifier.fillMaxWidth().height(144.dp).background(s.color("panel"),MaterialTheme.shapes.large))
        } else if (sorted.isEmpty() && "waiting" !in missing) item { Empty(s.word("needs.empty")) }
        items(sorted,key = { it.key }) { item ->
            WaitingCard(session,item,chats,agents)
        }
        if ("waiting" in missing) item { Missing("requests",client) }
        if ("decisions" in missing && "decided.list" in offers) item { Missing("decisions",client) }
        if (decisions.isNotEmpty() && "decided.list" in offers) {
            item("decided") {
                Row(Modifier.fillMaxWidth().heightIn(min = Phone.touch).clickable {
                    expanded = !expanded
                    if (expanded) scope.launch {
                        // The rows open below the edge of the screen. Bring the first ones into view.
                        withFrameNanos { }
                        state.layoutInfo.visibleItemsInfo.find { it.key == "decided" }?.let { state.animateScrollToItem(it.index) }
                    }
                }.padding(horizontal = 6.dp),verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Glyph(if (expanded) "down" else "right",s.muted,16.dp)
                    Small("${decisions.size} decided today",bold = true)
                }
            }
            if (expanded) items(decisions,key = { it.decisionKey() }) { row ->
                val click: (() -> Unit)? = when {
                    "decided.open" in offers -> ({ opened = row.decisionKey() })
                    row.str("conversation_id").isNotBlank() -> ({ showChat(row) })
                    else -> null
                }
                val agent = agents.find { it.id == row.str("face_id") }
                val who = agent?.let { s.look.agentName(it) } ?: "Bob"
                val answer = row.str("answer").let { if (it.isBlank()) row.outcome() else "Answered: $it" }
                WorkRow(row.str("title"),"$who · $answer",clockText(row.time("at")),click)
            }
        }
    }
}

internal fun JsonObject.decisionKey() = str("kind") + ":" + id()
internal fun JsonObject.outcome() = when (str("decision")) {
    "denied","rejected","deny" -> "Denied"
    "approved","allowed","approve" -> "Approved"
    "answered" -> "Answered"
    else -> "Decided"
}

@Composable private fun DecisionPage(client: RealBob, summary: JsonObject, agents: List<Agent>,
                                    back: () -> Unit, open: (JsonObject) -> Unit) {
    val s = style
    var row by remember(summary) { mutableStateOf<JsonObject?>(null) }
    var attempt by remember { mutableIntStateOf(0) }
    var loading by remember { mutableStateOf(true) }
    val online = client.connected()
    LaunchedEffect(summary,attempt,online) {
        loading = true
        if (online) row = client.decisionDetails(summary)
        loading = false
    }
    Column(Modifier.fillMaxSize()) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            IconAction("back","Back to decisions",back)
            Heading("Decision")
        }
        Column(Modifier.verticalScroll(rememberScrollState()).padding(Phone.gutter),
            verticalArrangement = Arrangement.spacedBy(s.gap)) {
            val data = row
            val item = data?.waitingItem()
            if (data == null || item == null) {
                if (loading) Small("Loading decision…") else {
                    Text("Could not load this decision.")
                    LinkButton("Try again") { attempt++ }
                }
            } else {
                val agent = agents.find { it.id == data.str("face_id") } ?: Agent("","Bob","")
                val time = DateFormat.getDateTimeInstance(DateFormat.MEDIUM,DateFormat.SHORT).format(Date(data.time("at")))
                Small("${data.outcome()} · $time",bold = true)
                CardBody(item,agent,data.str("chat_title"),true) {
                    val answer = data.str("answer")
                    item.options.forEachIndexed { i, label ->
                        val chosen = answer == item.values.getOrNull(i) || answer == label
                        HorizontalDivider(color = s.color("line"))
                        Text(if (chosen) "✓ $label" else label,color = if (chosen) s.link else s.muted)
                    }
                    if (answer.isNotBlank() && answer !in item.options && answer !in item.values)
                        Text("Your answer · $answer")
                    val changes = if (item.written().isEmpty()) item.changes() else ""
                    if (changes.isNotBlank()) SelectionContainer { Text(changes,fontFamily = s.mono) }
                }
                if (data.str("result").isNotBlank()) {
                    Small("Result",bold = true)
                    SelectionContainer { Text(data.str("result")) }
                } else if (data.outcome() == "Approved") Small("Bob has no result for this.")
                if (data.str("conversation_id").isNotBlank()) LinkButton("Open chat") { open(data) }
            }
        }
    }
}

@Composable fun Missing(what: String, client: BobClient) {
    Row(Modifier.padding(start = Phone.gutter),verticalAlignment = Alignment.CenterVertically) {
        Small("Could not load $what.",Modifier.weight(1f))
        if (client is RealBob) LinkButton("Try again",client::reload)
    }
}

@Composable private fun CardBody(item: Waiting, agent: Agent, title: String, whole: Boolean = false,
                                 content: @Composable ColumnScope.() -> Unit) {
    val s = style
    val low = item.risk == "Low risk"
    val question = item.kind == "question"
    Panel {
        Row(Modifier.fillMaxWidth(),verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(7.dp)) {
            Disc(agent,26.dp)
            Small(s.look.agentName(agent) + if (title.isBlank()) "" else " · $title",Modifier.weight(1f))
            if (!low && !question) Glyph("warning",s.color("danger"),16.dp)
            Small(if (question) "Question" else item.risk,color = if (!low && !question) s.color("danger") else s.muted,bold = !low)
        }
        Text(item.title,style = MaterialTheme.typography.titleMedium)
        if (!question) Facts(item,whole)
        if (item.says.isNotBlank()) SelectionContainer { Small("${s.look.agentName(agent)} says “${item.says}”") }
        content()
    }
}

@Composable fun WaitingCard(session: Session, item: Waiting, chats: List<Conversation>, agents: List<Agent>) {
    val s = style
    val client = session.client
    val online = client.connected()
    val permitted = client !is RealBob || client.link.role.collectAsState().value == "approve"
    val sending = (client as? RealBob)?.sending?.collectAsState()?.value?.get(item.key)
    var selected by rememberSaveable { mutableStateOf("") }
    var ask by rememberSaveable { mutableStateOf(false) }
    val current = item.takeIf { it.key == selected }
    fun decide(item: Waiting, approve: Boolean, question: String = "") {
        if (session.decide(item,approve,question = question)) selected = ""
    }
    if (selected.isNotEmpty() && current == null) LaunchedEffect(selected) {
        selected = ""
        session.feedback = "This request changed or was answered elsewhere."
    }
    if (current != null) {
        val key = "answer:" + current.key
        val command = current.raw.isNotBlank()
        val text = session.draft(key)
        Sheet(if (ask) "Ask first" else current.title,{ selected = "" },footer = {
            if (!online) Small("Connect to Bob to respond")
            else if (permitted) DecisionButton(when {
                ask -> "Deny and ask"
                command -> "Run this command"
                current.kind in listOf("flag","proposal") -> current.approveLabel()
                else -> current.title.removeSuffix("?").ifBlank { "Apply this change" }
            },Modifier.fillMaxWidth(),primary = ask || current.risk == "Low risk",danger = !ask && current.risk != "Low risk",
                enabled = !ask || text.isNotBlank()) {
                decide(current,!ask,question = if (ask) text else "")
            }
        }) {
            Column(verticalArrangement = Arrangement.spacedBy(s.gap)) {
                if (ask) {
                    Small("This declines the request. The agent will need to ask again.")
                    Entry(text,{ session.type(key,it) },"Your question",lines = 4)
                } else {
                    Facts(current,true)
                    val details = if (current.written().isEmpty()) current.changes() else ""
                    if (details.isNotEmpty()) SelectionContainer { Text(details,fontFamily = s.mono) }
                }
            }
        }
    }
    val chat = chats.find { it.id == item.conversation }
    val info = item.source.obj("chat")
    val face = info.str("face_id",chat?.agent.orEmpty())
    val agent = agents.find { it.id == face } ?: Agent("","Bob","")
    val title = chat?.project.orEmpty().ifBlank { info.str("title",chat?.title.orEmpty()) }
    val low = item.risk == "Low risk" && item.complete
    val question = item.kind == "question"
    val command = item.raw.isNotBlank()
    CardBody(item,agent,title) {
        when {
            sending != null -> Small(sending,color = s.link,bold = true)
            !online -> Small("Connect to Bob to respond")
            !permitted || !item.actionable -> Small("Review this on your computer.")
            question -> Answers(session,item)
            else -> {
                val buttons: @Composable (Modifier) -> Unit = { m ->
                    if (item.kind !in setOf("proposal","flag")) {
                        DecisionButton("Deny",m,inverse = !low) { decide(item,false) }
                        if (item.conversation.isNotBlank()) DecisionButton("Ask first",m,plain = !s.text.large) {
                            if (session.pressGuard.available()) { ask = true; selected = item.key }
                        }
                    }
                    DecisionButton(when {
                        low -> item.approveLabel()
                        command -> "Check and run"
                        else -> "Check changes"
                    },m,primary = low) {
                        if (low) decide(item,true) else if (session.pressGuard.available()) { ask = false; selected = item.key }
                    }
                }
                if (s.text.large) Column(verticalArrangement = Arrangement.spacedBy(8.dp)) { buttons(Modifier.fillMaxWidth()) }
                else Row(Modifier.fillMaxWidth(),horizontalArrangement = Arrangement.spacedBy(6.dp)) { buttons(Modifier.weight(1f)) }
            }
        }
    }
}

@Composable fun Answers(session: Session, item: Waiting) {
    val s = style
    var chosen by rememberSaveable(item.key) { mutableIntStateOf(-1) }
    val key = "answer:" + item.key
    LaunchedEffect(key) {
        if (chosen == -1 && session.draft(key).isNotEmpty()) chosen = -2
    }
    item.options.forEachIndexed { index, label ->
        HorizontalDivider(color = s.color("line"))
        Row(Modifier.fillMaxWidth().heightIn(min = Phone.touch).semantics {
            this.selected = chosen == index; role = Role.RadioButton
        }.clickable { if (session.pressGuard.available()) chosen = index },verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(s.gap)) {
            Pick(chosen == index)
            Text(label)
        }
    }
    if (chosen == -2 || item.options.isEmpty()) Entry(session.draft(key),{ session.type(key,it) },"Your answer",lines = 4)
    else LinkButton("Write another answer") { if (session.pressGuard.available()) chosen = -2 }
    val value = item.values.getOrNull(chosen) ?: session.draft(key).takeIf { chosen == -2 || item.options.isEmpty() }
    if (!value.isNullOrBlank()) DecisionButton(s.word("composer.send"),Modifier.fillMaxWidth(),primary = true) {
        session.decide(item,true,value)
    }
}

@Composable private fun Facts(item: Waiting, whole: Boolean) {
    val s = style
    Small(item.risk_reason,color = s.ink)
    for ((label,value,old) in item.details(ZoneId.systemDefault(),clockPattern(),whole)) {
        if (label in listOf("Command","Arguments") && item.raw.isNotBlank()) continue
        @Composable fun valueText(modifier: Modifier = Modifier) {
            val mono = label.lowercase() in listOf("file","files","folder","path","command","arguments","directory")
            Column(modifier) {
                Text(value,color = s.ink,style = MaterialTheme.typography.bodySmall,fontFamily = if (mono) s.mono else null)
                if (old.isNotEmpty()) Small("Was: $old")
            }
        }
        if (s.text.large || label.isBlank()) {
            if (label.isNotBlank()) Small(label)
            valueText()
        } else Row {
            Small(label,Modifier.width(74.dp))
            valueText(Modifier.weight(1f))
        }
    }
    if (item.raw.isNotBlank()) {
        Column(Modifier.fillMaxWidth().background(s.color("field"),MaterialTheme.shapes.medium)
            .border(1.dp,s.color("line"),MaterialTheme.shapes.medium).padding(s.gap)) {
            SelectionContainer { Text(item.raw,style = MaterialTheme.typography.bodySmall,fontFamily = s.mono) }
            if (item.raw.any { it in "*?[" } || item.risk_reason.contains("delete",true))
                Small("Bob can’t list what this matches.",color = s.color("attention"))
        }
    }
    if (whole) Spacer(Modifier.height(8.dp))
}

@Composable internal fun DecisionButton(label: String, modifier: Modifier, primary: Boolean = false, inverse: Boolean = false,
                                       plain: Boolean = false, danger: Boolean = false, enabled: Boolean = true, click: () -> Unit) {
    val s = style
    Surface(modifier = modifier,shape = MaterialTheme.shapes.medium,
        color = when { !enabled -> s.color("raised"); primary -> s.color("action"); inverse -> s.ink; else -> s.color("panel") },
        contentColor = when { !enabled -> s.muted; primary -> s.color("actionInk"); inverse -> s.color("canvas"); plain -> s.muted; danger -> s.color("danger"); else -> s.ink },
        border = if (plain || primary || inverse) null else BorderStroke(1.dp,if (danger) s.color("danger") else s.edge)) {
        Box(Modifier.tapOnly().clickable(enabled = enabled,role = Role.Button,onClick = click).heightIn(min = Phone.touch)
            .padding(4.dp),contentAlignment = Alignment.Center) {
            Text(label,style = MaterialTheme.typography.labelMedium,textAlign = TextAlign.Center)
        }
    }
}
