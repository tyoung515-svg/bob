package app.bob.companion

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import java.util.UUID

enum class Delivery { Waiting, Next, Sent, Failed }
enum class Stage { Ready, Queued, Saved, Failed, Draft }

@Serializable
data class Letter(
    @SerialName("conversation_id") val chat: String,
    @SerialName("content") val text: String,
    @SerialName("request_id") val request: String,
    val time: Long,
    val stage: Stage = Stage.Ready,
    val retryAt: Long = 0,
    val attempted: Boolean = true,
    val refusal: String = "",
    val createAgent: String = "",
    val createProject: String = "",
    val createTab: String = ""
)

data class Target(val chat: String, val request: String)
@Serializable
data class Step(val tool: String, val start: Long, val duration: Long? = null,
                val n: Int = 0, val text: String = "", val ok: Boolean? = null) {
    fun words() = text.ifBlank { labels[tool.replaceFirst("pc.","pc_")] ?: "Used a tool" }
    fun label() = (labels[tool.replaceFirst(Regex("^pc[.]"),"pc_")] ?: "Used a tool") +
        (duration?.takeIf { it >= 1000 }?.let { " · ${it/1000} s" } ?: "")
}

data class Reply(val request: String, val since: Long, val last: Long = since,
                 val text: String = "", val steps: List<Step> = emptyList(), val seq: Long = 0, val ended: Boolean = false,
                 val question: Waiting? = null) {
    fun stale(now: Long) = now - last >= 60_000
    fun tool(name: String, phase: String, elapsed: Long?, now: Long): Reply {
        if (phase == "start") return copy(steps = steps + Step(name,now))
        val i = steps.indexOfLast { it.tool == name && it.duration == null }
        if (i < 0) return this
        return copy(steps = steps.mapIndexed { index, step ->
            if (index != i) step else step.copy(duration = elapsed ?: (now - step.start).coerceAtLeast(0))
        })
    }
}

// Single writer. Commit a draft, send or disposition before publishing it to the UI.
// Saved is a receipt kept only until the history page containing that request arrives.
open class Turns(saved: List<Letter>, private val persist: (List<Letter>) -> Unit) {
    var entries = saved
        private set
    val replies = mutableMapOf<String,Reply>()
    private val sending = mutableMapOf<String,String>()
    private var tagged = false
    var follows = false
        private set
    fun following() { follows = true; tagged = true }
    fun confirmedReplies() = replies.filter { (id,reply) -> !follows || !awaiting(Target(id,reply.request)) }
    fun awaiting(target: Target) = sending[target.chat] == target.request
    fun received(target: Target) {
        if (awaiting(target)) sending.remove(target.chat)
    }

    fun localChange(target: Target, action: String, text: String): Boolean {
        val old = entries.find { it.chat == target.chat && it.request == target.request &&
            it.stage == Stage.Ready && !it.attempted } ?: return false
        when (action) {
            "edit" -> change(old.request) { it.copy(text = text) }
            "remove" -> replace(entries - old)
            "now" -> replace(listOf(old) + (entries - old))
            else -> return false
        }
        return true
    }
    fun fail(target: Target) {
        received(target)
        change(target.request) { it.copy(stage = Stage.Failed, refusal = "") }
    }
    fun snapshot(target: Target, reply: Reply) {
        received(target)
        saved(target)
        replies[target.chat] = reply
    }
    private var legacy = false

    private fun replace(next: List<Letter>) {
        if (entries == next) return
        persist(next)
        entries = next
    }

    fun draft(chat: String) = entries.find { it.chat == chat && it.stage == Stage.Draft }
    fun edit(chat: String, text: String) {
        val old = draft(chat)
        if (text == old?.text) return
        val rest = entries.filterNot { it == old }
        replace(if (text.isEmpty()) rest else rest + letter(chat,text).copy(stage = Stage.Draft))
    }

    private fun letter(chat: String, text: String) =
        Letter(chat,text,UUID.randomUUID().toString(),System.currentTimeMillis(),attempted = false)

    fun enqueue(id: String, text: String, fromDraft: Boolean = false) {
        val old = if (fromDraft) draft(id)?.takeIf { it.text == text } else null
        replace(entries.filterNot { it == old } + (old ?: letter(id,text)).copy(stage = Stage.Ready))
    }

    // Persist the chat identity and its first letter in one vault write.
    fun startChat(draft: String,id: String,agent: String,project: String,tab: String,text: String) {
        require(text.isNotBlank() && agent.isNotBlank())
        val first = letter(id,text).copy(createAgent = agent,createProject = project,createTab = tab)
        replace(entries.filterNot { it.stage==Stage.Draft && it.chat==draft && it.text==text } + first)
    }
    // An older Bob gives the chat its own id. The letters and the draft move there.
    fun created(id: String, actual: String = id) {
        replace(entries.map { if (it.chat==id) it.copy(chat = actual,createAgent = "",createProject = "",createTab = "") else it })
    }
    fun forget(id: String) = replace(entries.filterNot { it.chat==id })
    fun pendingChats() = entries.filter { it.createAgent.isNotEmpty() }
    fun take(blocked: Set<String> = emptySet(), now: Long = System.currentTimeMillis()): Letter? {
        if (!tagged && (sending.isNotEmpty() || replies.values.any { it.request.isNotEmpty() })) return null
        val creating = pendingChats().map { it.chat }.toSet()
        val next = entries.asSequence().filter { it.stage == Stage.Ready && it.refusal.isEmpty() }.distinctBy { it.chat }
            .firstOrNull { it.chat !in creating && it.chat !in blocked && it.chat !in sending && it.retryAt <= now &&
                (follows || it.chat !in replies) } ?: return null
        if (!next.attempted) change(next.request) { it.copy(attempted = true) }
        sending[next.chat] = next.request
        replies.putIfAbsent(next.chat,Reply(next.request,now))
        return next
    }

    fun disconnected() {
        follows = false
        sending.clear()
        replies.clear()
        tagged = false
        legacy = false
    }

    fun route(chat: String, request: String, type: String): Target? {
        val id = chat.ifBlank {
            if (request.isNotBlank()) sending.entries.find { it.value == request }?.key
                ?: replies.entries.find { it.value.request == request }?.key.orEmpty()
            else sending.keys.singleOrNull() ?: replies.filterValues { it.request.isNotBlank() }.keys.singleOrNull().orEmpty()
        }
        if (id.isEmpty()) return null
        val key = request.ifBlank { sending[id] ?: replies[id]?.request.orEmpty() }
        // Older doors tag queued and replay frames too. Only direct live frames
        // with both identifiers prove that parallel unambiguous routing works.
        if (type !in setOf("queued","turn_state") && key.isNotEmpty()) {
            if (chat.isNotBlank() && request.isNotBlank()) tagged = !legacy
            else if (key == sending[id] || key == replies[id]?.request) {
                legacy = true
                tagged = false
            }
        }
        return Target(id,key)
    }

    private fun change(request: String, update: (Letter) -> Letter) =
        replace(entries.map { if (it.request == request) update(it) else it })

    fun acknowledge(request: String) {
        replace(entries.filterNot { it.request == request })
        sending.values.remove(request)
        // A direct acknowledgement outside a live turn releases the legacy slot.
        replies.entries.removeAll { it.value.request == request && it.value.text.isEmpty() && it.value.steps.isEmpty() }
    }

    fun history(chat: String, requests: Set<String>) {
        replace(entries.filterNot { it.chat == chat && it.request in requests })
        if (sending[chat] in requests) sending.remove(chat)
    }

    fun queued(target: Target) {
        if (sending[target.chat] == target.request) sending.remove(target.chat)
        change(target.request) { if (it.chat == target.chat) it.copy(stage = Stage.Queued) else it }
        if (replies[target.chat]?.request == target.request)
            replies[target.chat] = Reply("",System.currentTimeMillis())
    }

    fun saved(target: Target) {
        change(target.request) { if (it.chat == target.chat) it.copy(stage = Stage.Saved) else it }
    }

    fun progress(target: Target, now: Long, update: (Reply) -> Reply = { it }) {
        val (id,key) = target
        val old = replies[id]
        if (old != null && old.request.isNotEmpty() && old.request != key &&
            entries.none { it.chat == id && it.request == key && it.stage == Stage.Queued }) return
        if (sending[id] == key) sending.remove(id)
        saved(target)
        val reply = old?.takeIf { it.request == key } ?: Reply(key,now)
        replies[id] = update(reply.copy(last = now))
    }

    fun finish(target: Target): Reply? {
        val (id,key) = target
        if (sending[id] == key) sending.remove(id)
        val active = replies[id] ?: return null
        if (active.request != key && active.request.isNotBlank()) return null
        return replies.remove(id)
    }

    // An error can race a saved user row. Remember it even if the history
    // read is interrupted, then apply it only to requests still absent.
    fun recordError(target: Target, code: String) {
        change(target.request) {
            if (it.chat == target.chat && it.stage in setOf(Stage.Ready,Stage.Queued))
                it.copy(refusal = code.ifBlank { "refused" }) else it
        }
    }

    fun resolveErrors(id: String, now: Long) {
        entries.filter { it.chat == id && it.refusal.isNotEmpty() }.forEach {
            refused(Target(id,it.request),it.refusal,now)
        }
    }

    fun refused(target: Target, code: String, now: Long) {
        finish(target)
        val temporary = code in setOf("concurrency_limit","turn_storage_unavailable","offline_server","connection_lost")
        change(target.request) {
            when {
                it.chat != target.chat || it.stage == Stage.Saved -> it
                temporary -> it.copy(stage = Stage.Ready,retryAt = now + 5000,refusal = "")
                else -> it.copy(stage = Stage.Failed,refusal = "")
            }
        }
    }

    fun retry(request: String) = change(request) {
        if (it.stage == Stage.Failed) it.copy(stage = Stage.Ready,retryAt = 0) else it
    }

    // Called only after checking history and the server's running state.
    fun idle(id: String) {
        replies.remove(id)
        sending.remove(id)
        replace(entries.map {
            if (it.chat == id && it.stage == Stage.Queued) it.copy(stage = Stage.Ready) else it
        })
    }

    fun display(id: String, history: List<Message>): List<Message> {
        val reply = replies[id]
        var busy = reply != null
        val pending = entries.filter { it.chat == id && it.stage != Stage.Draft }.map { row ->
            val state = when {
                row.stage == Stage.Failed -> Delivery.Failed
                row.stage == Stage.Saved -> Delivery.Sent
                row.stage == Stage.Queued || busy && reply?.request != row.request -> Delivery.Next
                else -> Delivery.Waiting
            }
            if (row.stage != Stage.Failed) busy = true
            Message(row.text,true,row.time,request = row.request,delivery = state, editable = !row.attempted || row.stage == Stage.Queued)
        }
        // An older server saves the words before a question without saying so.
        val saved = if (follows || reply?.request.isNullOrBlank()) "" else history.filter { !it.mine && it.id.isNotBlank() && it.request == reply.request }.joinToString("") { it.text }
        val partial = reply?.let { it.text.removePrefix(saved.trim()) }?.takeIf { it.isNotBlank() }?.let {
            Message(it,false,reply.since,request = reply.request)
        }
        return history + pending.filter { it.delivery == Delivery.Sent } + listOfNotNull(partial) +
            pending.filterNot { it.delivery == Delivery.Sent }
    }
}

// Same simple labels as portal/ActivityTrail.tsx.
private val labels = mapOf(
    "web_search" to "Searched the web",
    "web_fetch" to "Read a page",
    "pc_run" to "Ran a command on this PC",
    "pc_read" to "Read a file on this PC",
    "pc_list" to "Listed a folder on this PC",
    "pc_write" to "Wrote a file on this PC",
    "pc_open" to "Opened something on this PC",
    "pc_info" to "Checked this PC's hardware",
    "pc_local" to "Used the local model engines",
    "pc_search" to "Searched files on this PC",
    "pc_edit" to "Changed a file on this PC",
    "result_read" to "Read more of an earlier result",
    "memory_save" to "Saved a memory",
    "memory_recall" to "Looked in memory",
    "conversations_find" to "Looked through past conversations",
    "conv_search" to "Looked through past conversations",
    "conv_expand" to "Looked through past conversations",
    "list_backends" to "Checked available models",
    "get_server_time" to "Checked the time",
    "skill_list" to "Read its instructions",
    "skill_view" to "Read its instructions",
    "ask_operator" to "Asked you a question",
    "fs_read" to "Read project files",
    "fs_list" to "Read project files",
    "fs_search" to "Read project files",
    "fs_write" to "Changed a project file",
    "fs_edit" to "Changed a project file",
    "fs_delete" to "Changed a project file",
    "shell_run" to "Ran a command in the project",
    "preview_file" to "Looked at the result",
    "task_finish" to "Finished",
)
