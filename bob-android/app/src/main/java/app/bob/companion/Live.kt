package app.bob.companion

import app.bob.companion.link.id
import app.bob.companion.look.*
import kotlinx.serialization.json.*

fun JsonObject.step() = Step(str("tool"),time("since"),
    id("ms").toLongOrNull() ?: id("elapsed_ms").toLongOrNull(),num("n"),
    str("step",str("text")), (get("ok") as? JsonPrimitive)?.booleanOrNull)

// One sequence per (chat, request). A follow with a different set of visible
// chats can repeat the snapshot at the same sequence with different text.
fun Reply.frame(event: JsonObject, now: Long): Reply {
    val next = event.id("seq").toLongOrNull() ?: return this
    val type = event.str("type")
    if (next < seq) return this
    if (type == "reply_so_far") {
        val start = event.time("started_at").takeIf { it > 0 } ?: since
        val last = event.time("updated_at").takeIf { it > 0 } ?: now
        return Reply(request,start,last,event.str("text"),event.items("steps").map { it.step() },
            next,ended && next == seq,event.obj("question").liveQuestion(event.str("conversation_id")))
    }
    if (next == seq) return this
    val more = copy(seq = next,last = now,ended = ended || event.flag("final"))
    return when (type) {
        "question" -> more.copy(question = event.liveQuestion(event.str("conversation_id")))
        "chunk" -> more.copy(text = text + event.str("content"))
        "tool_activity" -> {
            val step = event.step()
            val answered = step.tool == "ask_operator" && (event.str("phase") == "result" || step.duration != null)
            more.copy(question = if (answered) null else question, steps = (steps.filterNot { it.n == step.n } + step).sortedBy { it.n })
        }
        else -> more
    }
}

class PressGuard(private val clock: () -> Long) {
    private var next = 0L
    private var active = false
    fun available() = !active && clock() >= next
    fun start(): Boolean {
        if (!available()) return false
        active = true
        return true
    }
    fun end() { next = clock() + 1000; active = false }
}

fun Conversation.priority() = when {
    activity == "needs_you" -> 0
    running || activity == "working" -> 1
    else -> 2
}
val chatOrder = compareBy<Conversation> { it.priority() }.thenByDescending { it.pinned }.thenByDescending { it.updatedAt }

fun conversationRead(newest: Long?, seen: Long?) = newest == null || seen != null && seen >= newest
fun advanceSeen(old: Long?, new: Long) = maxOf(old ?: new,new)

fun modelPatch(choice: JsonObject?) = field("model",choice?.let {
    buildJsonObject { put("backend",it.str("backend")); put("model",it.str("model")) }
} ?: JsonNull)
fun JsonObject.displayName(all: List<JsonObject>): String {
    val name = str("name")
    return if (name.isBlank() || all.count { it.str("name") == name } > 1) str("label",name) else name
}
