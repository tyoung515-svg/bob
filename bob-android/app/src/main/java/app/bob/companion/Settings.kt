package app.bob.companion

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.unit.dp
import app.bob.companion.look.*
import kotlinx.coroutines.launch
import kotlinx.serialization.json.*
import java.text.DateFormat
import java.util.Date

private fun edit(path: String, value: JsonElement): JsonObject =
    path.split('.').foldRight(value) { key, child -> field(key,child) }.jsonObject

@Composable
private fun Choices(label: String, selected: String, options: List<Pair<String,String>>, change: (String) -> Unit) {
    Text(label,style = MaterialTheme.typography.titleMedium)
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        options.forEach { (key,text) ->
            FilterChip(selected == key,{ change(key) },label = { Text(text) },
                leadingIcon = if (selected == key) ({ Glyph("check",style.link,16.dp) }) else null,
                shape = MaterialTheme.shapes.medium)
        }
    }
}

private val accents = listOf("" to "Recommended","#176aa0" to "Ocean","#08796a" to "Pine","#915174" to "Berry","#526c38" to "Moss")

@Composable
fun Settings(session: Session, history: LookHistory, tabs: Tabs) {
    val s = style
    val doc = s.doc
    val scope = session.workScope
    val context = LocalContext.current
    val width = if (s.wide) "wide" else "narrow"
    val client = session.client
    fun set(path: String, value: JsonElement, note: String) {
        scope.launch { client.saveLook(edit(path,value),note) }
    }
    @Composable fun choose(label: String, path: String, labels: Map<String,String> = emptyMap()) {
        fun at(from: JsonObject) = path.split('.').fold<String,JsonElement?>(from) { node, k -> (node as? JsonObject)?.get(k) }
        // What a choice means while the person has not made it. Picking it takes their value away.
        val unset = s.look.catalog.obj("settings").obj(path).str("unset")
        val value = if (unset.isNotEmpty() && at(s.look.mine) == null) "" else at(doc).string().orEmpty()
        val ids = s.look.catalog.obj("rules").ids(path).drop(1).map { it to (labels[it] ?: it.replaceFirstChar(Char::uppercase)) }
        Choices(label,value,if (unset.isEmpty()) ids else listOf("" to unset) + ids) {
            if (client is RealBob && path == "narrow.dynamic") {
                session.wallpaper(it)
                return@Choices
            }
            val key = if (path == "narrow.dynamic") "devices.phone.look.$path" else path
            set(key,if (it.isEmpty()) JsonNull else JsonPrimitive(it),"Changed " + label.lowercase())
        }
    }
    var historyOpen by rememberSaveable { mutableStateOf(false) }
    var licence by rememberSaveable { mutableStateOf(false) }
    val gap = s.gap
    LazyColumn(Modifier.fillMaxSize(),contentPadding = PaddingValues(gap * 1.25f),
        verticalArrangement = Arrangement.spacedBy(gap)) {
        item {
            Heading(s.title("settings"))
            if (client is RealBob && "look" in client.missing.collectAsState().value) Missing("settings",client)
            if (client is RealBob) {
                Text(client.link.status.collectAsState().value.label,color = s.muted)
                var leaving by rememberSaveable { mutableStateOf(false) }
                LinkButton("Disconnect this device") { leaving = true }
                if (leaving) AlertDialog({ leaving = false },title = { Text("Disconnect this device?") },
                    text = { Text("The chats saved here are removed. You need your PC to connect it again.") },
                    confirmButton = { TextButton({ session.route = ""; client.link.forget() }) {
                        Text("Disconnect",color = s.color("danger")) } },
                    dismissButton = { TextButton({ leaving = false }) { Text("Cancel") } })
            }
            else {
                Text("Sample data",color = s.muted)
                LinkButton("Connect to your Bob") { session.sampleMode = false; session.route = "" }
            }
            if (session.safe) Text("Use your look to make changes.")
            else if (history.newer) Text("Update the app to edit this look.")
            else FlowRow {
                LinkButton("Back to recommended") { scope.launch { client.resetLook() } }
                LinkButton(if (historyOpen) "Hide history" else "History") { historyOpen = !historyOpen }
            }
        }
        if (historyOpen && !session.safe && !history.newer) {
            if (history.revisions.isEmpty()) item { Text("No changes yet") }
            items(history.revisions.indices.reversed().toList()) { index ->
                val rev = history.revisions[index]
                Panel {
                    Text(rev.note,style = MaterialTheme.typography.titleMedium)
                    Text(rev.author + " · " + DateFormat.getDateTimeInstance(DateFormat.SHORT,DateFormat.SHORT).format(Date(rev.time)),color = s.muted)
                    LinkButton("Undo") { scope.launch { if (client is RealBob) client.undoRevision(rev.number) else client.undoLook(index) } }
                }
            }
        }
        if (s.look.problems.isNotEmpty() || warnings(s.colors).isNotEmpty()) item {
            Panel {
                s.look.problems.forEach { path ->
                    val name = path.substringAfterLast('.').replace(Regex("([A-Z])")," $1").lowercase()
                    Text("Using the recommended $name because the saved value is invalid.",color = s.color("warning"))
                }
                if (warnings(s.colors).isNotEmpty())
                    Text("Some text may be hard to read against the current colours.",color = s.color("warning"))
            }
        }
        if (!session.safe && !history.newer) {
            item { Text("Appearance",style = MaterialTheme.typography.titleMedium,color = s.link) }
            item {
                Panel {
                    choose("Theme","theme")
                    Text("Accent",style = MaterialTheme.typography.titleMedium)
                    val accent = s.look.accent(if (isSystemInDarkTheme()) "dark" else "light")
                    // A colour of the person's own stays here while they try the others.
                    var own by rememberSaveable { mutableStateOf("") }
                    if (accent.isNotEmpty() && accents.none { it.first == accent }) SideEffect { own = accent }
                    FlowRow {
                        (accents + if (own.isEmpty()) emptyList() else listOf(own to "Your colour")).forEach { (hex,name) ->
                            val active = accent == hex
                            IconButton({ if (!active) scope.launch { client.saveLook(s.look.withAccent(hex),"Changed accent") } },
                                Modifier.semantics { contentDescription = name; selected = active }) {
                                Box(Modifier.size(32.dp).background(if (hex.isEmpty()) s.color("raised") else Color(android.graphics.Color.parseColor(hex)),CircleShape),
                                    contentAlignment = Alignment.Center) {
                                    if (active) Glyph("check",if (hex.isEmpty()) s.link else Color(android.graphics.Color.parseColor(inkFor(hex))))
                                    else if (hex.isEmpty()) Glyph("star",s.muted)
                                }
                            }
                        }
                    }
                    choose("Wallpaper colours","narrow.dynamic",mapOf("surfaces" to "Surfaces only"))
                }
            }
            item {
                Panel {
                    Choices("Text size",s.look.forWidth(s.bars,"type").num("size").toString(),listOf(80,90,100,110,125,140,160).map { "$it" to "$it%" }) {
                        set("$width.type.size",JsonPrimitive(it.toInt()),"Changed text size to $it%")
                    }
                    Choices("Corners",s.look.forWidth(s.bars,"shape").num("radius").toString(),
                        listOf("0" to "Square","6" to "Soft","9" to "Phone","12" to "Round","28" to "Extra round")) {
                        set(if (s.wide) "shape.radius" else "narrow.shape.radius",JsonPrimitive(it.toInt()),"Changed corners")
                    }
                    choose("Spacing","shape.density")
                    choose("Borders","shape.border")
                    choose("Bubbles","shape.bubbles",mapOf("bubble" to "Filled"))
                    choose("Animation","motion")
                }
            }
            item {
                Panel {
                    choose("Agent letters","shape.disc",mapOf("one" to "One","two" to "Two"))
                    choose("Replies","thread.replies")
                    choose("Names","thread.names",mapOf("auto" to "Automatic"))
                    choose("Completed steps","thread.steps.done")
                    choose("Clock","thread.clock",mapOf("auto" to "Device","12" to "12 hour","24" to "24 hour"))
                }
            }
            item {
                Panel {
                    val suggest = doc.obj("composer").obj("suggest").flag("show")
                    Choices("Suggested replies",suggest.toString(),listOf("true" to "On","false" to "Off")) {
                        set("composer.suggest.show",JsonPrimitive(it.toBoolean()),"Changed suggested replies")
                    }
                    choose("Accept a suggestion","composer.accept.$width",mapOf("button" to "Send only","enter" to "Enter or Send"))
                    choose("Enter while typing","composer.enter.$width",mapOf("newline" to "New line"))
                    choose("Message box","composer.layout.$width")
                    val dock = doc.obj("narrow").obj("dock").flag("show")
                    Choices("New chat bar",dock.toString(),listOf("true" to "Show","false" to "Hide")) {
                        set("narrow.dock.show",JsonPrimitive(it.toBoolean()),"Changed new chat bar")
                    }
                    for (direction in listOf("left","right")) {
                        Choices("Swipe $direction",doc.obj("narrow").obj("swipe").str(direction),
                            listOf("archive" to "Archive","pin" to "Pin","unread" to "Mark unread","none" to "Nothing")) {
                            set("narrow.swipe.$direction",JsonPrimitive(it),"Changed swipe")
                        }
                    }
                }
            }
            item {
                Panel {
                    choose("Send button","narrow.hand",mapOf("auto" to "Automatic"))
                    if (!s.wide) choose("Tab bar","narrow.bar")
                    val visible = tabs.bar - "more"
                    val all = (visible + tabs.more + doc.items("actions").map { "action:" + it.str("id") } +
                        doc.items("pages").map { "page:" + it.str("id") }).distinct()
                    Choices("Start screen",tabs.start,all.map { it to s.title(it) }) {
                        set("narrow.tabs.start",JsonPrimitive(it),"Changed start screen")
                    }
                    Text("Tab order",style = MaterialTheme.typography.titleMedium)
                    fun arrange(next: List<String>, note: String) {
                        val setting = buildJsonObject {
                            put("order",strings(next))
                        }
                        set("narrow.tabs",setting,note)
                    }
                    visible.forEachIndexed { index,id ->
                        val title = s.title(id)
                        Row(Modifier.fillMaxWidth(),verticalAlignment = Alignment.CenterVertically) {
                            Text(title,Modifier.weight(1f))
                            fun move(to: Int) {
                                arrange(visible.toMutableList().apply { add(to,removeAt(index)) },"Moved $title")
                            }
                            if (index > 0) IconAction("send","Move $title up") { move(index - 1) }
                            if (index < visible.lastIndex) IconAction("down","Move $title down") { move(index + 1) }
                            IconAction("minus","Move $title to " + s.title("more")) {
                                arrange(visible - id,"Moved $title off the bar")
                            }
                        }
                    }
                    val others = all - visible.toSet()
                    if (others.isNotEmpty()) Text(s.title("more"),style = MaterialTheme.typography.titleMedium)
                    others.forEach { id ->
                        val title = s.title(id)
                        Row(Modifier.fillMaxWidth(),verticalAlignment = Alignment.CenterVertically) {
                            Text(title,Modifier.weight(1f))
                            IconAction("add","Put $title on the bar") {
                                val next = visible.take(4) + id
                                arrange(next,"Added $title to the bar")
                            }
                        }
                    }
                }
            }
        }
        item {
            Panel {
                Text("About Bob",style = MaterialTheme.typography.titleMedium)
                Text("A place for conversations, decisions and work in progress.")
                LinkButton(if (licence) "Hide licences" else "Licences") { licence = !licence }
                if (licence) {
                    val ofl = remember { listOf("Barlow-OFL.txt","Liberation-OFL.txt").joinToString("\n\n") { name ->
                        context.assets.open(name).bufferedReader().use { it.readText() }
                    } }
                    Text("Kotlin, AndroidX, ZXing, iroh, JNA and OkHttp use the Apache License 2.0.")
                    SelectionContainer { Text(ofl,style = MaterialTheme.typography.bodySmall) }
                }
            }
        }
    }
}
