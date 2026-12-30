package app.bob.companion

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.*
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.bob.companion.link.*
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.json.*
import java.util.Base64
import java.util.UUID

/**
 * What each reply changed. Bob keeps the record and sends the words, the phone only shows them.
 * It goes through the two addresses a phone already uses for cards. The ids come from Bob.
 */
class ChangeStore(private val scope: CoroutineScope, private val online: () -> Boolean, private val pause: Long = 2000,
                  private val call: suspend (String,RowData,Long) -> RowData) {
    private val lists = mutableStateMapOf<String,RowData>()
    val said = mutableStateMapOf<String,String>() // What Bob answered to the last press, by reply.
    var busy by mutableStateOf("")
        private set
    private val reading = mutableMapOf<String,Job>()
    private val again = mutableSetOf<String>()
    private val tries = mutableMapOf<String,Int>()
    private val order = Mutex()

    fun replies(chat: String) = lists[chat]?.items("replies").orEmpty()
    fun revision(chat: String) = lists[chat]?.str("revision").orEmpty()
    fun project(chat: String) = lists[chat]?.obj("project")?.str("name").orEmpty()

    private suspend fun get(id: String, limit: Long = 15_000) =
        call("/api/builder/approval.get",row("contract_version" to 2,"approval_id" to id),limit)
    suspend fun whole(id: String) = get("change-$id").items("replies").firstOrNull()
    suspend fun lines(id: String, file: Int) = get("lines-$id-$file",60_000)

    // One answer after the other, so that an old one never covers a newer one.
    private suspend fun fetch(chat: String) = order.withLock {
        try {
            val list = get("changes-$chat")
            if (list.str("kind") == "changes" && list.str("conversation_id") == chat) lists[chat] = list
        } catch (e: Exception) {
            currentCoroutineContext().ensureActive()
            if (e is GatewayError && e.status == 404) lists -= chat // A Bob that is not updated yet has no record.
        }
    }

    // Asks at once, and then at most every two seconds. The last change is always read.
    // The end of a reply can be here before the record knows of it. Then it is read a few times more, for the Undo button.
    fun read(chat: String, ended: Boolean = false) {
        if (ended) tries[chat] = 3
        if (reading[chat]?.isActive == true) { again += chat; return }
        reading[chat] = scope.launch {
            do {
                again -= chat
                fetch(chat)
                val left = tries.remove(chat) ?: 0
                if (left > 0 && replies(chat).any { it.flag("running") }) { tries[chat] = left - 1; again += chat }
                if (replies(chat).any { it.flag("pressing") }) again += chat // An Undo from another device ends without a word here.
                delay(pause)
            } while (chat in again && online())
        }
    }

    // Undo and Bring it back: the person's own button, so there is no card after it.
    fun press(chat: String, action: String) {
        val reply = action.split('-').getOrNull(1) ?: return
        if (busy.isNotEmpty() || !online()) return
        busy = action
        said -= reply
        scope.launch {
            try {
                said[reply] = try {
                    call("/api/builder/approve",row("contract_version" to 2,"approval_id" to action,"decision" to "allow_once",
                        "request_key" to UUID.randomUUID().toString().replace("-","")),660_000)
                        .obj("result").str("detail").ifBlank { "Bob did not say how it went. Look at the files." }
                } catch (e: Exception) {
                    currentCoroutineContext().ensureActive()
                    e.pressProblem()
                }
                fetch(chat)
            } finally { busy = "" }
        }
    }
}

private fun Exception.pressProblem() = when {
    this is GatewayError && status == 403 -> "This device can’t do that. Use your computer."
    this is GatewayError && status == 404 -> "Bob has no record of this any more."
    this is GatewayError -> detail.ifBlank { "Bob could not do this. Try again." }
    else -> "The connection was lost. Look at the files before you press again."
}

// The steps after which the files may be different.
private val lookers = setOf("fs_read","fs_list","fs_search")
private val changers = setOf("shell_run","checkpoint_restore","pc_write","pc_edit","pc_files","pc_run")
internal fun changesFiles(tool: String) = tool.replaceFirst("pc.","pc_").let { it in changers || it.startsWith("fs_") && it !in lookers }

// Which message carries the line of which record: the last one Bob wrote for that request, or the request itself.
internal fun List<Message>.changesAt(replies: List<RowData>, running: String = ""): Map<Int,RowData> = replies.asReversed().mapNotNull { reply ->
    val request = reply.str("reply")
    if (request.isBlank() || request == running) return@mapNotNull null
    val at = indexOfLast { !it.mine && it.request == request }.takeIf { it >= 0 } ?: indexOfLast { it.request == request }
    if (at < 0) null else at to reply
}.toMap()

// '+' came, '-' went, ' ' stayed, '@' is the line where a part begins, '\' is a remark.
internal data class DiffLine(val kind: Char, val text: String)
private val hunk = Regex("""^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*""")
// Marks that turn the direction of a text around could make it read differently from what is written.
private val turning = Regex("[\\u202a-\\u202e\\u2066-\\u2069]")
private const val LONG_LINE = 2000

internal fun diffLines(diff: String): List<DiffLine> {
    val out = mutableListOf<DiffLine>()
    var old = 0
    var new = 0
    for (raw in diff.removeSuffix("\n").split('\n')) {
        val start = if (old > 0 || new > 0) null else hunk.find(raw)
        if (start != null) {
            fun number(i: Int, blank: Int) = start.groupValues[i].toIntOrNull() ?: blank
            old = number(2,1)
            new = number(4,1)
            val line = if (new > 0) number(3,1) else number(1,1)
            if (out.isNotEmpty() || line > 1) out += DiffLine('@',"Line $line")
            continue
        }
        val kind = raw.firstOrNull() ?: ' '
        if (kind == '\\') { out += DiffLine(kind,"No line break at the end of the file"); continue }
        // Outside a part there are only the names of the file.
        if (old <= 0 && new <= 0) continue
        if (kind != '+') old--
        if (kind != '-') new--
        val text = raw.drop(1).removeSuffix("\r").replace("\t","    ")
        out += DiffLine(if (kind == '+' || kind == '-') kind else ' ',
            turning.replace(if (text.length > LONG_LINE) text.take(LONG_LINE) + " …" else text) { "\\u{" + it.value[0].code.toString(16) + "}" })
    }
    return out
}

private fun RowData.undoable(file: RowData) = str("undo").isNotBlank() && file.str("state") != "undone" &&
    file.str("now") in setOf("","same","other_lines")
private fun RowData.kept() = str("state") != "too_old"

@Composable private fun Counts(row: RowData) {
    val added = row.num("added")
    val removed = row.num("removed")
    if (added == 0 && removed == 0) return
    Text(buildAnnotatedString {
        if (added > 0) withStyle(SpanStyle(color = style.color("good"))) { append("+$added") }
        if (added > 0 && removed > 0) append(" ")
        if (removed > 0) withStyle(SpanStyle(color = style.color("danger"))) { append("−$removed") }
    },Modifier.clearAndSetSemantics { contentDescription = "$added ${if (added == 1) "line" else "lines"} added, $removed removed" },
        style = MaterialTheme.typography.bodySmall,fontWeight = FontWeight.SemiBold,maxLines = 1)
}

// The buttons of a record. A phone that may only look gets none.
private fun RowData.buttons() = listOfNotNull(str("undo").takeIf { it.isNotBlank() }?.let { "Undo" to it },
    str("back").takeIf { it.isNotBlank() }?.let { "Bring it back" to it })
private fun doing(action: String) = if (action.startsWith("back-")) "Bringing it back…" else "Undoing…"
@Composable private fun Session.mayPress() = client.connected() &&
    (client !is RealBob || (client as RealBob).link.role.collectAsState().value == "approve")
private fun Session.pressChange(store: ChangeStore, action: String) {
    if (!pressGuard.start()) return
    pressGuard.end()
    store.press(chat,action)
}

@Composable internal fun ChangeLine(session: Session, store: ChangeStore, reply: RowData, open: () -> Unit) {
    val s = style
    val busy = store.busy.takeIf { reply.id() in it }
    val press = session.mayPress()
    Column(Modifier.fillMaxWidth().padding(top = 4.dp)) {
        FlowRow(itemVerticalAlignment = Alignment.CenterVertically) {
            Row(Modifier.padding(end = 4.dp),verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                Glyph("file",s.muted,16.dp)
                Small(reply.str("line"),Modifier.weight(1f,fill = false),s.ink,true)
                if (reply.str("state") != "undone") Counts(reply)
            }
            // The buttons stay together where the words leave no room for them.
            FlowRow(itemVerticalAlignment = Alignment.CenterVertically) {
                if (reply.kept()) LinkButton("See changes",open)
                if (busy != null) Small(doing(busy),Modifier.padding(horizontal = 12.dp,vertical = 14.dp),s.link,true)
                else if (press && !reply.flag("running")) reply.buttons().forEach { (label,action) ->
                    LinkButton(label) { session.pressChange(store,action) }
                }
            }
        }
        store.said[reply.id()]?.let { Small(it,Modifier.padding(bottom = 6.dp).semantics { liveRegion = LiveRegionMode.Polite }) }
    }
}

private data class FileLines(val rows: List<DiffLine>, val pictures: List<Pair<String,ImageBitmap?>>, val words: String)
private suspend fun ChangeStore.fileLines(id: String, n: Int): FileLines {
    val data = lines(id,n)
    return withContext(Dispatchers.Default) {
        val pictures = listOf("before" to "Before","after" to "After").mapNotNull { (key,label) ->
            data.obj(key).takeIf { it.isNotEmpty() }?.let { part ->
                label to runCatching { decodePicture(Base64.getDecoder().decode(part.str("data")),1600)?.asImageBitmap() }.getOrNull()
            }
        }
        FileLines(diffLines(data.str("diff")),pictures,
            listOf(data.str("text"),if (data.flag("cut")) "This is only the first part. See the rest on your computer." else "")
                .filter { it.isNotBlank() }.joinToString("\n"))
    }
}

@Composable internal fun ChangeSheet(session: Session, store: ChangeStore, id: String, close: () -> Unit) {
    val s = style
    val chat = session.chat
    val online = session.client.connected()
    val press = session.mayPress()
    val listed = store.replies(chat).find { it.id() == id }
    val revision = store.revision(chat)
    var checked by remember(id) { mutableStateOf<RowData?>(null) }
    var failed by remember(id) { mutableStateOf(false) }
    var attempt by remember { mutableIntStateOf(0) }
    // The list does not look at the files. This answer says what became of each one since.
    LaunchedEffect(id,revision,online,attempt) {
        if (!online) return@LaunchedEffect
        try {
            checked = store.whole(id) ?: checked
            failed = false
        } catch (_: Exception) { ensureActive(); failed = true }
    }
    val reply = listed ?: checked
    if (reply == null) { LaunchedEffect(Unit) { close() }; return }
    val files = (checked ?: reply).items("files")
    val pc = reply.str("where") == "pc"
    var shown by rememberSaveable(id) { mutableStateOf(if (files.size == 1 && !pc) listOf(files[0].num("n")) else emptyList()) }
    val loaded = remember(id) { mutableStateMapOf<String,FileLines>() }
    val broken = remember(id) { mutableStateMapOf<String,Boolean>() }
    // While Bob still works a file can get more lines, so its counts are part of the name.
    fun name(file: RowData) = listOf(file.num("n"),file.num("added"),file.num("removed")).joinToString(":")
    for (file in files) if (file.num("n") in shown) key(name(file)) {
        val name = name(file)
        LaunchedEffect(online,broken[name]) {
            if (!online || name in loaded || broken[name] == true) return@LaunchedEffect
            try { loaded[name] = store.fileLines(id,file.num("n")) }
            catch (_: Exception) { ensureActive(); broken[name] = true }
        }
    }
    val busy = store.busy.takeIf { id in it }
    Sheet(reply.str("line"),close,(listOf(clockText(reply.time("at"))) + store.project(chat)).filter { it.isNotBlank() }.joinToString(" · "),
        scroll = false,footer = {
            val buttons = reply.buttons()
            when {
                reply.flag("running") -> Unit
                busy != null -> Small(doing(busy),Modifier.padding(vertical = 14.dp),s.link,true)
                buttons.isEmpty() -> Unit
                !online -> Small("Connect to Bob to change this.",Modifier.padding(vertical = 10.dp))
                !press -> Small("This device may only look. Use your computer to change this.",Modifier.padding(vertical = 10.dp))
                else -> Row(Modifier.fillMaxWidth().padding(top = 8.dp),horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    buttons.forEach { (label,action) -> DecisionButton(label,Modifier.weight(1f)) { session.pressChange(store,action) } }
                }
            }
        }) {
        LazyColumn(Modifier.fillMaxWidth(),contentPadding = PaddingValues(bottom = 8.dp)) {
            val words = listOfNotNull(store.said[id]) + reply.array("notes").mapNotNull { it.string() } +
                listOf(reply.str("why_not")).filter { it.isNotBlank() }
            items(words) { Small(it,Modifier.padding(bottom = 8.dp),s.ink) }
            if (failed) item { Row(verticalAlignment = Alignment.CenterVertically) {
                Small("Could not check the files.",Modifier.weight(1f))
                LinkButton("Try again") { attempt++ }
            } }
            for (file in files) {
                val n = file.num("n")
                val name = name(file)
                val open = n in shown
                item("file:$n") {
                    ChangedFile(file,if (pc) null else open) { shown = if (open) shown - n else shown + n }
                }
                if (!open || pc) continue
                val lines = loaded[name]
                when {
                    lines != null -> {
                        items(lines.rows) { ChangedLine(it) }
                        items(lines.pictures) { (label,picture) ->
                            Small(label,Modifier.padding(top = 6.dp,bottom = 4.dp),bold = true)
                            if (picture == null) Small("Bob can’t display this kind of file.")
                            else Image(picture,"$label: ${file.str("path")}",Modifier.fillMaxWidth().heightIn(max = 260.dp))
                        }
                        val words = lines.words.ifBlank { if (lines.rows.isEmpty() && lines.pictures.isEmpty()) "Bob can’t show lines for this file." else "" }
                        if (words.isNotEmpty()) item { Small(words,Modifier.padding(vertical = 8.dp)) }
                    }
                    broken[name] == true -> item { Row(verticalAlignment = Alignment.CenterVertically) {
                        Small("Could not load the lines.",Modifier.weight(1f))
                        LinkButton("Try again") { broken -= name }
                    } }
                    else -> item { Small(if (online) "Opening…" else "Connect to Bob to see the lines.",Modifier.padding(vertical = 10.dp)) }
                }
                if (press && busy == null && !reply.flag("running") && files.size > 1) item {
                    if (reply.undoable(file)) LinkButton("Undo this file") { session.pressChange(store,reply.str("undo") + "-$n") }
                    else if (reply.str("back").isNotBlank() && file.str("state") == "undone")
                        LinkButton("Bring this file back") { session.pressChange(store,reply.str("back") + "-$n") }
                }
            }
            val more = (checked ?: reply).num("more")
            if (more > 0) item { Small("And $more more " + if (more == 1) "file" else "files",Modifier.padding(vertical = 10.dp)) }
        }
    }
}

@Composable private fun ChangedFile(file: RowData, open: Boolean?, click: () -> Unit) {
    val s = style
    val path = file.str("path")
    val cut = path.lastIndexOfAny(charArrayOf('/','\\'))
    val what = when (file.str("what")) {
        "new" -> "New"
        "deleted" -> "Deleted"
        "moved" -> "Moved from " + file.str("from")
        else -> ""
    }
    HorizontalDivider(color = s.color("line"))
    Row(Modifier.fillMaxWidth().then(if (open == null) Modifier else Modifier.clickable(
        onClickLabel = if (open) "Hide lines" else "Show lines",onClick = click)).heightIn(min = Phone.tap).padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        if (open != null) Glyph(if (open) "down" else "right",s.muted,16.dp)
        Column(Modifier.weight(1f)) {
            Text(path.substring(cut + 1),style = MaterialTheme.typography.bodyMedium,fontWeight = FontWeight.Medium,
                maxLines = 2,overflow = TextOverflow.Ellipsis)
            val line = listOf(path.take(cut.coerceAtLeast(0)),what).filter { it.isNotBlank() }.joinToString(" · ")
            if (line.isNotEmpty()) Small(line)
            if (file.str("text").isNotBlank()) Small(file.str("text"),color = s.ink)
        }
        Counts(file)
    }
}

@Composable private fun ChangedLine(line: DiffLine) {
    val s = style
    if (line.kind == '@' || line.kind == '\\') return Small(line.text,Modifier.padding(vertical = 5.dp),s.faint)
    val tint = when (line.kind) { '+' -> "good"; '-' -> "danger"; else -> "" }
    // The sign stands there as well: the colour alone does not say it.
    Row(Modifier.fillMaxWidth().background(if (tint.isEmpty()) Color.Transparent else lerp(s.color("panel"),s.color(tint),.26f))
        .semantics(mergeDescendants = true) { if (tint.isNotEmpty()) stateDescription = if (line.kind == '+') "Added" else "Removed" }
        .padding(horizontal = 6.dp,vertical = 1.dp)) {
        val font = MaterialTheme.typography.bodySmall
        Text(when (line.kind) { '+' -> "+"; '-' -> "−"; else -> " " },Modifier.widthIn(min = 16.dp).clearAndSetSemantics {},
            color = s.ink,style = font,fontFamily = s.mono)
        Text(line.text,Modifier.weight(1f),color = if (tint.isEmpty()) s.muted else s.ink,style = font,fontFamily = s.mono)
    }
}
