package app.bob.companion

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.lazy.grid.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.bob.companion.look.*
import app.bob.companion.link.Status
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import java.text.SimpleDateFormat
import java.util.*

@Composable
fun clockText(time: Long): String {
    val today = java.time.LocalDate.now()
    val date = java.time.Instant.ofEpochMilli(time).atZone(java.time.ZoneId.systemDefault()).toLocalDate()
    if (date != today) return SimpleDateFormat(if (date > today.minusDays(7)) "EEE" else "d MMM",Locale.getDefault()).format(Date(time))
    val format = when (style.doc.obj("thread").str("clock")) {
        "12" -> SimpleDateFormat("h:mm a",Locale.getDefault())
        "24" -> SimpleDateFormat("HH:mm",Locale.getDefault())
        else -> android.text.format.DateFormat.getTimeFormat(LocalContext.current)
    }
    return format.format(Date(time))
}

@Composable
private fun Feed(title: String, body: LazyListScope.() -> Unit) {
    val gap = style.gap
    LazyColumn(Modifier.fillMaxSize(),contentPadding = PaddingValues(gap * 1.25f),
        verticalArrangement = Arrangement.spacedBy(gap)) {
        item { Heading(title) }
        body()
    }
}

@Composable
fun RunningScreen(session: Session, running: List<Running>, go: (String) -> Unit) {
    val s = style
    val client = session.client
    val waiting by client.waiting.collectAsState()
    val scope = session.workScope
    val now by produceState(System.currentTimeMillis()) {
        while (true) { delay(1000); value = System.currentTimeMillis() }
    }
    Feed(s.title("running")) {
        if (running.isEmpty()) item { Empty(s.word("running.empty")) }
        items(running, key = { it.key }) { item ->
            Panel {
                val seconds = (now - item.since) / 1000
                val needs = waiting.any { it.conversation.isNotBlank() && it.conversation == item.conversation }
                if (needs) Text("Waiting for you")
                else if (item.stale && client is RealBob) {
                    Text("No update for 1 min")
                    LinkButton("Check again") { client.checkAgain(item.key) }
                } else Text("●  Working for ${seconds / 60}m ${seconds % 60}s",color = s.color("working"))
                Text(item.title,style = MaterialTheme.typography.titleLarge)
                if (!needs && !item.stale) Text(item.steps.last(),color = s.muted)
                FlowRow(Modifier.fillMaxWidth(),horizontalArrangement = Arrangement.SpaceBetween) {
                    if (item.conversation.isNotBlank()) Button({ go("conversation:" + item.conversation) }) { Text("Open") }
                    if (!needs) TextButton({ scope.launch { client.stop(item.key) } },Modifier.tapOnly()) {
                        Text("Stop",color = s.color("danger"))
                    }
                }
            }
        }
    }
}

@Composable
fun More(more: List<String>, count: Int, go: (String) -> Unit) {
    val s = style
    Feed(s.title("more")) {
        items(more) { id ->
            Panel(click = { go(id) }) {
                Row(verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(s.gap)) {
                    Glyph(s.look.icon(id),s.link)
                    Text(s.title(id),Modifier.weight(1f),style = MaterialTheme.typography.titleLarge)
                    if (id == "needs") Count(count)
                    Glyph("right",s.muted)
                }
            }
        }
    }
}

private val tasks = listOf("Review the field guide","Choose a notebook","Pack a sketch bag")
private val memories = listOf("Keep mornings free for writing.","Use a pocket notebook for walks.","Review the week before the weekend.")

@Composable
fun Page(route: String, waiting: List<Waiting>, running: List<Running>, chats: List<Conversation>, agents: List<Agent>, sample: Boolean, go: (String) -> Unit) {
    val s = style
    val title = s.title(route)
    val tasks = if (sample) tasks else emptyList()
    val memories = if (sample) memories else emptyList()
    if (route != "home" && !route.startsWith("page:")) {
        var query by rememberSaveable { mutableStateOf("") }
        Feed(title) {
            when (route) {
                "tasks" -> items(tasks) { task ->
                    var done by rememberSaveable { mutableStateOf(false) }
                    Panel(click = { done = !done }) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Checkbox(done,null,colors = CheckboxDefaults.colors(checkedColor = s.color("action")))
                            Text(task,Modifier.padding(start = s.gap))
                        }
                    }
                }
                "memory" -> {
                    if (!sample) item { Small("Open Memory on your computer to search saved memories.") }
                    else item { Entry(query,{ query = it },"Search memories",search = true) }
                    val found = memories.filter { it.contains(query,true) }
                    if (sample && found.isEmpty()) item { Empty("No matches") }
                    items(found) { Panel { Text(it) } }
                }
                else -> item { Empty("Nothing here yet") }
            }
        }
        return
    }
    val page = if (route == "home") s.doc.obj("home") else s.look.item(route) ?: empty
    val sizes = s.look.catalog.obj("tile_sizes")
    val columns = sizes.obj("columns").num(s.width)
    val kinds = s.look.catalog.obj("tiles")
    val tiles = shown(page.items("tiles"))
    fun size(tile: JsonObject) = sizes.array(tile.str("size",kinds.obj(tile.str("kind")).str("size")))
    LazyVerticalGrid(GridCells.Fixed(columns),contentPadding = PaddingValues(s.gap),
        horizontalArrangement = Arrangement.spacedBy(s.gap),verticalArrangement = Arrangement.spacedBy(s.gap)) {
        item(span = { GridItemSpan(columns) }) {
            Heading(if (route == "home") s.word("home.greeting").ifEmpty { title } else title)
        }
        if (tiles.isEmpty()) item(span = { GridItemSpan(columns) }) { Empty("No tiles yet") }
        items(tiles,span = { tile ->
            val n = size(tile).firstOrNull()?.jsonPrimitive?.intOrNull ?: columns
            GridItemSpan(minOf(n,columns))
        }) { tile ->
            val kind = tile.str("kind")
            val options = tile.obj("options")
            val target = when (kind) {
                "needs","running","agents","tasks" -> kind
                "action" -> "action:" + options.str("action",tile.str("id")).removePrefix("action:")
                else -> null
            }
            val rows = size(tile).getOrNull(1)?.jsonPrimitive?.intOrNull ?: 1
            Panel(if (s.width == "narrow") Modifier else Modifier.heightIn(min = 80.dp * rows),click = target?.let { { go(it) } }) {
                Text(tile.str("title",kinds.obj(kind).str("word")),style = MaterialTheme.typography.titleLarge,
                    color = if (kind == "needs" && waiting.isNotEmpty()) s.color("attention") else s.link)
                when (kind) {
                    "needs" -> if (waiting.isEmpty()) Text(s.word("needs.empty")) else waiting.forEach { Text(it.title) }
                    "running" -> if (running.isEmpty()) Text(s.word("running.empty")) else running.forEach { Text(it.title) }
                    "agents" -> agents.forEach { agent ->
                        val ids = chats.filter { it.agent == agent.id }.map { it.id }
                        val needs = waiting.any { it.conversation in ids }
                        if (needs || !s.doc.obj("agents").obj(agent.id).flag("hidden")) {
                            val state = when {
                                needs -> s.title("needs")
                                running.any { it.conversation in ids && it.stale } -> "No update for 1 min"
                                running.any { it.conversation in ids } -> "Working"
                                else -> "Ready"
                            }
                            Text(s.look.agentName(agent) + " · " + state)
                        }
                    }
                    "threads" -> chats.take(3).forEach { LinkButton(it.title) { go("conversation:" + it.id) } }
                    "tasks" -> if (tasks.isEmpty()) Text("No tasks here yet") else tasks.forEach { Text(it) }
                    "note" -> Text(options.str("text"))
                    "list" -> options.ids("items").forEach { Text(it) }
                    "usage" -> Text("${chats.size} conversations")
                    "action" -> Text(s.title(target!!))
                    else -> Text("This tile needs a newer app")
                }
            }
        }
    }
}
