package app.bob.companion

import app.bob.companion.link.*
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.*
import java.util.UUID
import android.os.SystemClock
import java.time.LocalDate
import java.time.ZoneId

@Serializable
internal data class Snapshot(
    val time: Long = 0, val agents: List<Agent> = emptyList(), val chats: List<Conversation> = emptyList(),
    val messages: Map<String,List<Message>> = emptyMap(), val waiting: List<Waiting> = emptyList(),
    val running: List<Running> = emptyList(), val look: LookHistory = LookHistory(),
    val more: Set<String> = emptySet(), val sent: Set<Pair<String,String>> = emptySet(),
    val queued: Map<String,List<Message>> = emptyMap(), val decided: List<JsonObject> = emptyList()
)

internal fun restoreSnapshot(vault: Vault): Snapshot = runCatching {
    vault.read("snapshot")?.let { BobInfo.json.decodeFromJsonElement<Snapshot>(it) }
}.getOrNull() ?: Snapshot()

// One instance per paired device, shared by the activity and the foreground service.
// State changes run on the main dispatcher. Snapshot serialization and disk writes run off the UI thread.
class RealBob internal constructor(val link: Link, internal val scope: CoroutineScope, internal val alerts: Alerts,
                                   saved: Snapshot, workData: JsonObject = empty) : BobClient {
    private val vault = link.vault
    private val queue = Outbox(link.savedOutbox) { vault.write("outbox",it) }
    private var history = saved.messages.mapValues { (_,rows) -> rows.filter { it.id.isNotBlank() && !it.pending } }
    override val agents = MutableStateFlow(saved.agents)
    override val conversations = MutableStateFlow(saved.chats)
    override val messages = MutableStateFlow(history)
    override val waiting = MutableStateFlow(saved.waiting)
    // 0.4.0 cached a running clock before the first receipt. Match the outbox
    // request exactly so that a different active reply in the same chat stays.
    private val restoredRuns = saved.running.filterNot { run ->
        queue.entries.any { it.chat == run.conversation && it.request == run.request && it.stage == Stage.Ready }
    }
    override val running = MutableStateFlow(restoredRuns)
    override val look = MutableStateFlow(saved.look)
    val answers = androidx.compose.runtime.mutableStateMapOf<String,String>().apply {
        runCatching { vault.read("answers")?.jsonObject }.getOrNull()?.forEach { (key,value) -> put(key,value.string().orEmpty()) }
    }
    fun editAnswer(key: String, text: String) {
        if (text.isBlank()) answers.remove(key) else answers[key] = text
        vault.write("answers",JsonObject(answers.mapValues { JsonPrimitive(it.value) }))
    }
    private var pendingDecisions = runCatching { vault.read("pendingDecisions")?.jsonObject }.getOrNull() ?: empty
    private fun pending(id: String, text: String?) {
        pendingDecisions = JsonObject(if (text == null) pendingDecisions - id else pendingDecisions + (id to JsonPrimitive(text)))
        vault.write("pendingDecisions",pendingDecisions)
    }
    val drafts = MutableStateFlow(emptyMap<String,String>())
    val more = MutableStateFlow(saved.more)
    val updated = MutableStateFlow(saved.time)
    val error = MutableStateFlow("")
    val notice = MutableStateFlow<JsonObject?>(null)
    val hasNext = MutableStateFlow(false)
    override val models = MutableStateFlow(emptyMap<String,JsonObject>())
    override val projects = MutableStateFlow(emptyList<JsonObject>())
    val sharedWork = WorkStore(this,scope,workData)
    val projectDetails = MutableStateFlow(emptyMap<String,JsonObject>())
    val decisions = MutableStateFlow(emptyList<JsonObject>())
    val decided = MutableStateFlow(saved.decided) // Also from earlier days, for the line in the chat.
    val followingLive = MutableStateFlow(false)
    val changes = ChangeStore(scope,{ online }) { path,body,limit -> link.call(path,"POST",body,limit).jsonObject }
    val offers = MutableStateFlow(emptyList<String>())
    val loading = MutableStateFlow(true)
    private val pagesByPath = mutableMapOf<String,JsonObject>()
    private val remote = saved.queued.toMutableMap()
    private val ended = mutableMapOf<Target,Long>()
    private val receipts = mutableMapOf<Target,Job>()
    private val finishing = mutableMapOf<String,Message>()
    private var negotiation = CompletableDeferred<Unit>()
    private var lastRefresh = 0L
    private var flags = runCatching { vault.read("chatFlags")?.jsonObject }.getOrNull() ?: empty
    private var offset = 0
    private var sent = saved.sent
    private var openId = ""
    private var visible = false
    private var answered = runCatching { vault.read("answered")?.jsonPrimitive?.long }.getOrNull() ?: 0L
    private var seen = runCatching { vault.read("seen")?.jsonObject }.getOrNull() ?: empty
    private var titles = runCatching { vault.read("titles")?.jsonObject }.getOrNull() ?: empty
    private val sync = Mutex()
    private val pages = mutableMapOf<String,Mutex>()
    private val edits = Mutex()
    private val deciding = mutableMapOf<String,Waiting>()
    val sending = MutableStateFlow(emptyMap<String,String>())
    val resumed = MutableStateFlow(emptySet<String>())
    // Chats whose next message should notify, also when the app is restarted before the work ends.
    private var awaited = runCatching { vault.read("awaited")?.jsonObject?.keys }.getOrNull().orEmpty()
    private fun await(id: String, on: Boolean) {
        awaited = if (on) awaited + id else awaited - id
        vault.write("awaited",JsonObject(awaited.associateWith { JsonPrimitive(true) }))
        if (!on) resumed.value -= id
    }
    private val settled = mutableSetOf<String>()
    val missing = MutableStateFlow(emptySet<String>())
    private val changedChats = mutableSetOf<String>()
    private var feed = saved.waiting
    private val resolved = mutableSetOf<String>() // Answered from this phone.

    private fun publishWaiting() {
        val live = queue.replies.values.mapNotNull { it.question }
        waiting.value = (deciding.values + feed + live)
            .filterNot { it.kind == "question" && it.source.id() in resolved }
            .distinctBy { it.kind to it.source.id() }
            .longestFirst()
    }

    private suspend fun read(place: String, block: suspend () -> Unit): Boolean {
        val ok = guarded(true,block)
        missing.value = if (ok) missing.value - place else missing.value + place
        return ok
    }
    private var ready = false
    private var lastCache = saved
    private var cacheJob: Job? = null
    private var dirty = false
    private var refreshJob: Job? = null
    private var refreshAgain = false
    private var retryJob: Job? = null
    private var poll: Job? = null
    private var rosterNeeded = true
    private var lookNeeded = true
    private val blocked = mutableSetOf<String>()
    private var again: Job? = null
    private var tries = 0
    private var jobs = restoredRuns.filter { it.key.startsWith("run:") }
    private val watching = restoredRuns.filter { !it.key.startsWith("run:") }.map { it.key }.toMutableSet()
    private val checks = mutableMapOf<String,Job>()
    private val cursors = mutableMapOf<String,String>()
    private val online get() = link.status.value == Status.Connected

    val startingTabs = MutableStateFlow(emptySet<String>())
    val creating = MutableStateFlow<List<Conversation>>(emptyList())
    val moved = MutableStateFlow(emptyMap<String,String>()) // New chats that got another id from Bob.
    private val inFlight = mutableSetOf<String>()
    init {
        if (pendingDecisions.isNotEmpty()) {
            error.value = "A decision was interrupted. Check the chat before trying again."
            val kept = pendingDecisions.values.mapNotNull { it.string() }.filter { it.isNotBlank() }
            if (kept.isNotEmpty()) {
                link.note.value = (listOf(link.note.value) + kept).filter { it.isNotBlank() }.distinct().joinToString("\n\n")
                vault.write("note",JsonPrimitive(link.note.value))
            }
            pendingDecisions = empty
            vault.delete("pendingDecisions")
        }
        (remote.keys + queue.entries.map { it.chat }).forEach { render(it) }
        scope.launch {
            link.status.collect { status ->
                if (status == Status.Connected) {
                    if (error.value in listOf("Connect to Bob and try again.","Could not load")) error.value = ""
                    // A network handoff can restore the same socket without a new hello.
                    if (ready) pump()
                }
            }
        }
        link.run(::connected,::onEvent) {
            ready = false
            receipts.values.forEach { it.cancel() }
            receipts.clear()
            resumed.value = emptySet()
            followingLive.value = false
            offers.value = emptyList()
            poll?.cancel()
            refreshJob?.cancel()
            watching += queue.replies.keys
            checks.values.forEach { it.cancel() }
            checks.clear()
            queue.disconnected()
        }
    }

    fun close() {
        scope.cancel()
        alerts.clear()
    }

    fun visible(value: Boolean) {
        visible = value
        if (visible) {
            markRead(openId)
            if (ready) changed(openId)
            if (ready && online && (blocked.isNotEmpty() || rosterNeeded || lookNeeded)) refreshSoon()
        }
        schedulePoll()
    }

    private fun schedulePoll() {
        poll?.cancel()
        if (visible && ready && !queue.follows) poll = scope.launch {
            while (isActive) {
                delay(30_000)
                if (visible && online) refresh()
            }
        }
    }

    private fun cache() {
        if (!online) return
        dirty = true
        if (cacheJob?.isActive == true) return
        cacheJob = scope.launch {
            while (dirty) {
                delay(200)
                dirty = false
                val state = Snapshot(lastCache.time,agents.value,conversations.value,history,
                    waiting.value,running.value,look.value,more.value,sent,remote.toMap(),decided.value)
                if (state == lastCache) continue
                val next = state.copy(time = System.currentTimeMillis())
                if (guarded(true) {
                    withContext(Dispatchers.IO) {
                        val data = Json.encodeToJsonElement(next)
                        currentCoroutineContext().ensureActive()
                        vault.saveSnapshot(data)
                    }
                }) {
                    lastCache = next
                    updated.value = next.time
                }
            }
        }
    }

    private suspend fun guarded(quiet: Boolean = false, block: suspend () -> Unit): Boolean {
        try {
            block()
            return true
        } catch (e: Exception) {
            currentCoroutineContext().ensureActive()
            if (!quiet) error.value = when {
                !online -> "Connect to Bob and try again."
                e is GatewayError && e.code == "already_started" -> "Bob has already started this message."
                e is GatewayError && e.status == 409 -> "This changed on another device. Check the latest version."
                e is GatewayError && e.status == 403 -> "This device can’t do that. Use your computer."
                e is GatewayError && e.detail.isNotBlank() -> e.detail
                else -> "Could not load"
            }
            return false
        }
    }

    private suspend fun connected(onReady: () -> Unit) {
        negotiation = CompletableDeferred()
        follow()
        withTimeoutOrNull(1200) { negotiation.await() }
        alerts.configure(look.value.patch,link.device)
        rosterNeeded = true
        lookNeeded = true
        blocked.clear()
        val starting = queue.pendingChats().map { it.chat }.toSet() // Bob does not know these yet, so there is nothing to read.
        blocked += queue.entries.filter { it.stage != Stage.Draft && it.chat !in starting }.map { it.chat }
        watching -= starting
        watching += blocked
        changedChats += awaited
        refresh()
        if (!online) return
        onReady()
        ready = true
        if (queue.follows) follow()
        openId.takeIf { it.isNotBlank() }?.let { id -> scope.launch { model(id) } }
        changed(openId)
        schedulePoll()
        pump()
    }

    private suspend fun roster() {
        val data = link.call("/faces")
        val faces = when (data) {
            is JsonArray -> data.filterIsInstance<JsonObject>()
            else -> data.jsonObject.run { items("items").ifEmpty { items("faces") } }
        }
        agents.value = faces.filter { it.id().isNotBlank() }.distinctBy { it.id() }.map {
            Agent(it.id(),it.str("name",it.str("display_name","Bob")),it.str("icon"),it.str("description"))
        }
    }

    private suspend fun waitingFeed() {
        val rows = link.call("/channel/waiting").jsonObject.items("items").map { row ->
            val data = row.obj("data")
            if (row.str("kind") != "job" || "revision" in data) row else {
                val detail = try {
                    link.call("/api/tool-jobs/${pathId(row.id())}/proposal?contract_version=2").jsonObject
                } catch (_: GatewayError) { empty }
                if (detail.str("proposal_digest",detail.str("digest")) != data.str("proposal_digest") || "revision" !in detail) row
                else merge(row,field("data",field("revision",detail.getValue("revision"))))
            }
        }
        feed = rows.mapNotNull { it.waitingItem() }
        publishWaiting()
        jobs = rows.mapNotNull { it.runningItem() }
        alerts.sync(waiting.value,rows,link.role.value) { card ->
            val face = card.source.obj("chat").str("face_id").ifBlank { conversations.value.find { it.id == card.conversation }?.agent }
            agents.value.find { it.id == face }
        }
    }

    private fun JsonObject.chat(): Conversation {
        val row = conversation(seen.id(id()).toLongOrNull() ?: 0)
        val f = flags.obj(row.id)
        return row.copy(pinned = f.flag("pin"),archived = f.flag("archive"),
            unread = row.unread && (row.serverRead || !visible || row.id != openId))
    }

    private fun markRead(id: String) {
        if (!visible || id.isBlank()) return
        alerts.read(id)
        val row = conversations.value.find { it.id == id } ?: return
        if (row.serverRead) return
        if (row.unread) conversations.value = conversations.value.map { if (it.id == id) it.copy(unread = false) else it }
        if (row.updatedAt <= (seen.id(id).toLongOrNull() ?: 0)) return
        seen = JsonObject(seen + (id to JsonPrimitive(advanceSeen(seen.id(id).toLongOrNull(),row.updatedAt))))
        vault.write("seen",seen)
        cache()
    }

    private suspend fun listPage(start: Int): List<Conversation> {
        val path = "/conversations?limit=100&offset=$start"
        if (queue.follows && start == 0) {
            val rows = listAll("/conversations").map { it.chat() }.distinctBy { it.id }
            conversations.value = rows
            hasNext.value = false
            return rows
        }
        val rows = link.call(path).jsonObject.items("items").map { it.chat() }
        val previous = conversations.value
        val retained = queue.entries.map { it.chat }.toSet() + openId + watching
        val sameHead = start == 0 && offset > 0 && rows.size == 100 &&
            previous.take(100).map { it.id } == rows.map { it.id }
        if (start == 0) {
            val tail = previous.filterIndexed { i,c -> (rows.size == 100 && i >= 100) || c.id in retained }
            conversations.value = (rows + tail).distinctBy { it.id }
            if (!sameHead) offset = rows.size
        } else {
            conversations.value = (previous + rows).distinctBy { it.id }
            offset += rows.size
        }
        if (!sameHead) hasNext.value = rows.size == 100
        markRead(openId)
        return rows
    }

    suspend fun moreChats(all: Boolean) = sync.withLock {
        while (hasNext.value && online && ready) {
            if (!read("chats") { listPage(offset); cache() } || !all) break
        }
    }

    private suspend fun refresh() = sync.withLock {
        loading.value = true
        if (rosterNeeded) rosterNeeded = !read("agents") { roster() }
        if (lookNeeded) lookNeeded = !read("look") { readLook() }
        read("waiting") { waitingFeed() }
        val before = conversations.value.associateBy { it.id }
        val live = queue.replies.toMap()
        val watched = watching.toSet()
        var rows = emptyList<Conversation>()
        read("chats") { rows = listPage(0) }
        if (queue.follows) {
            if ("projects.board" !in offers.value && "projects.list" in offers.value) read("projects") { projects.value = listAll("/projects") }
            if ("decided.list" in offers.value) read("decisions") { readDecisions() }
        }
        val byId = rows.associateBy { it.id }
        for (chat in rows) {
            if (!queue.follows && chat.running && chat.id !in queue.replies) {
                val prior = running.value.find { it.key == chat.id }
                queue.replies[chat.id] = if (prior == null) Reply("",System.currentTimeMillis())
                    else Reply("",prior.since,prior.lastFrame)
                watch(chat.id)
            }
        }
        val ids = changedChats.toSet() + blocked + watching + live.keys + titles.keys + listOfNotNull(openId.takeIf { it.isNotBlank() })
        for (id in ids) {
            if (queue.pendingChats().any { it.chat==id }) continue
            val chat = byId[id]
            val previous = before[id]
            val ended = !queue.follows && chat?.running == false && id in watched && queue.replies[id] === live[id]
            val needsHistory = id in changedChats || id in blocked || ended || !ready || id == openId && (queue.follows || chat != previous) ||
                (id in titles && chat?.preview?.isNotBlank() == true) ||
                queue.entries.any { it.chat == id && it.stage == Stage.Saved }
            if (!needsHistory) continue
            if (ended) {
                blocked += id
                queue.replies.remove(id)
                checks.remove(id)?.cancel()
                publishRunning()
            }
            val changed = changedChats.remove(id)
            val loaded = read(id) {
                try {
                    load(id,recover = id in blocked)
                    if (ended && id !in queue.replies) endIdle(id)
                    else if (!queue.follows && chat == null && id in watching) checkState(id)
                } catch (e: GatewayError) {
                    if (e.status !in setOf(403,404)) throw e
                    // An archived chat may vanish from the list while offline.
                    queue.entries.filter { it.chat == id && it.stage == Stage.Ready }.forEach {
                        queue.refused(Target(id,it.request),"unavailable",System.currentTimeMillis())
                    }
                    endIdle(id)
                }
                blocked.remove(id)
            }
            if (!loaded && changed) changedChats += id
            else if (loaded && settled.remove(id)) await(id,false)
        }
        loading.value = false
        lastRefresh = SystemClock.elapsedRealtime()
        publishRunning()
        cache()
        pump()
        // Nothing leaves a blocked chat. Read it again, less often each time.
        again?.cancel()
        if (blocked.isEmpty()) tries = 0
        else again = scope.launch {
            delay(5000L shl minOf(tries++,6))
            if (ready && online) refreshSoon()
        }
    }

    private fun refreshSoon() {
        refreshAgain = true
        if (refreshJob?.isActive == true) return
        refreshJob = scope.launch {
            while (refreshAgain && online) {
                delay(if (queue.follows) maxOf(180L,lastRefresh + 5000 - SystemClock.elapsedRealtime()) else 180L)
                refreshAgain = false
                refresh()
            }
        }
    }

    // Only the open chat, and only where files are worked on. With a tool: after that step.
    private fun changed(id: String, tool: String = "", ended: Boolean = false) {
        if (id.isBlank() || id != openId || !online) return
        if (if (tool.isEmpty()) conversations.value.any { it.id == id && it.agent.startsWith("builder") } ||
                history[id].orEmpty().any { row -> row.trail.any { changesFiles(it.tool) } }
            else changesFiles(tool)) changes.read(id,ended)
    }

    override fun open(id: String) {
        if (id != openId) changes.said.clear()
        openId = id
        if (online && ready && queue.follows) scope.launch { guarded(true) { follow() } }
        if (id.isBlank()) return
        markRead(id)
        if (online && ready) scope.launch {
            read(id) { load(id) }
            changed(id)
            model(id)
        }
    }

    fun older(id: String) { scope.launch { read(id) { load(id,older = true) } } }

    private suspend fun load(id: String, older: Boolean = false, recover: Boolean = false) = pages.getOrPut(id) { Mutex() }.withLock {
        val old = history[id].orEmpty()
        var cursor = if (older) cursors[id] ?: old.firstOrNull()?.id ?: return@withLock else ""
        val outstanding = queue.entries.filter { it.chat == id && it.attempted && it.stage != Stage.Draft }
            .map { it.request }.toMutableSet()
        val rows = mutableListOf<Message>()
        var hasMore: Boolean
        do {
            val path = "/conversations/${pathId(id)}/messages?limit=50" + if (cursor.isBlank()) "" else "&before=" + pathId(cursor)
            val full = queue.follows && cursor.isEmpty()
            val page = if (full) stamped("/conversations/${pathId(id)}?full=1") else link.call(path).jsonObject
            if (full) {
                missing.value -= "next:$id"
                projectDetails.value += id to page.obj("project")
                if (conversations.value.none { it.id == id }) conversations.value += page.chat()
                applyQueue(id,page.items("queued"))
                outstanding.removeAll(remote[id].orEmpty().map { it.request }.toSet())
            }
            val items = page.items(if (full) "messages" else "items")
            val incoming = items.mapNotNull { it.message() }
            rows += incoming
            outstanding.removeAll(incoming.filter { it.mine }.map { it.request }.toSet())
            val next = items.lastOrNull()?.id().orEmpty()
            hasMore = page.flag("has_more") && next.isNotBlank() && next != cursor
            cursor = next
        } while (recover && hasMore && outstanding.isNotEmpty())
        if (older || old.isEmpty() || rows.any { it.id == old.first().id }) {
            cursors[id] = cursor
            more.value = if (hasMore) more.value + id else more.value - id
        }
        val requests = rows.filter { it.mine && it.request.isNotBlank() }.map { it.request }.toSet()
        val agent = conversations.value.find { it.id == id }?.agent
        if (agent != null) queue.entries.filter { it.chat == id && it.request in requests }.forEach {
            sent = sent + (agent to it.text)
        }
        queue.history(id,requests)
        if (!older) queue.resolveErrors(id,System.currentTimeMillis())
        val end = finishing[id]
        val merged = mergeHistory(old,rows.asReversed().map { row ->
            if (end != null && !row.mine && row.id == end.id) row.withOutcome(end) else row
        })
        history += id to merged
        val last = merged.lastOrNull()
        if (!older && (id in watching || id in awaited) && last != null &&
            !last.mine && last.id != old.lastOrNull()?.id) {
            if ((!visible || openId != id) && last.finishedNormally() &&
                waiting.value.none { it.conversation == id } && id !in queue.replies)
                alerts.reply(id,agents.value.find { it.id == agent },preview(last.text).take(200))
            if (id in awaited) await(id,false)
        }
        render(id)
        cache()
        val first = merged.firstOrNull { it.mine }
        if (first != null && id in titles) guarded(true) { rename(id,first.text) }
    }

    private fun trackTitle(id: String, track: Boolean) {
        titles = JsonObject(if (track) titles + (id to JsonPrimitive(true)) else titles - id)
        vault.write("titles",titles)
    }

    private suspend fun rename(id: String, text: String) {
        val path = "/conversations/${pathId(id)}"
        val current = link.call(path).jsonObject.str("title")
        val title = firstTitle(text)
        if (current in setOf("","New conversation","[Phone] New conversation") && title.isNotBlank()) {
            link.call("$path/rename","POST",field("title",JsonPrimitive(title)))
            conversations.value = conversations.value.map { if (it.id == id) it.copy(title = title) else it }
        }
        trackTitle(id,false)
    }

    override suspend fun newConversation(agent: String, project: String): String {
        var id = ""
        guarded {
            val row = link.call("/conversations","POST",buildJsonObject {
                put("face_id",agent); put("title","New conversation")
                if (queue.follows) put("id",UUID.randomUUID().toString())
                if (project.isNotBlank()) put("project_id",project)
            }).jsonObject.conversation()
            id = row.id
            trackTitle(id,true)
            conversations.value = listOf(row) + conversations.value.filterNot { it.id == id }
            cache()
        }
        return id
    }

    fun firstMessage(draft: Conversation, tab: String, text: String): String {
        val id = UUID.randomUUID().toString()
        queue.startChat(draft.id,id,draft.agent,draft.projectId,tab,text)
        render(id)
        pump()
        return id
    }
    private fun createChats() {
        for (item in queue.pendingChats()) {
            val id = item.chat
            if (item.stage!=Stage.Ready || !inFlight.add(id)) continue
            scope.launch {
                var actual = id
                var repeat = true
                var retry = false
                try {
                    val body = buildJsonObject {
                        put("face_id",item.createAgent)
                        put("id",id)
                        put("title","New conversation")
                        if (item.createProject.isNotBlank()) put("project_id",item.createProject)
                    }
                    val answer = try { link.call("/conversations","POST",body) } catch (e: GatewayError) {
                        // An older Bob refuses an id from the phone. Without one, every repeat makes another chat.
                        if (queue.follows || e.status !in listOf(400,403,422)) throw e
                        repeat = false
                        link.call("/conversations","POST",JsonObject(body - "id"))
                    }
                    repeat = false
                    val chat = answer.jsonObject.conversation()
                    check(chat.id.isNotBlank())
                    actual = chat.id
                    trackTitle(actual,true)
                    conversations.value = listOf(chat)+conversations.value.filterNot { it.id==actual }
                    queue.created(id,actual)
                    blocked.remove(id)
                    if (actual!=id) {
                        watching -= id
                        messages.value -= id
                        moved.value += id to actual
                    }
                    cache()
                } catch (e: Exception) {
                    ensureActive()
                    if (!repeat || e is GatewayError && e.status in 400..499) {
                        queue.fail(Target(id,item.request))
                        error.value = (e as? GatewayError)?.detail.orEmpty().ifBlank { "Could not start this chat." }
                    } else retry = true
                } finally { inFlight.remove(id) }
                render(actual)
                if (retry) delay(2000)
                pump()
            }
        }
    }

    private fun render(id: String) {
        startingTabs.value = queue.pendingChats().filter { it.stage == Stage.Ready }.map { it.createTab }.toSet()
        creating.value = queue.pendingChats().map { Conversation(it.chat,it.createAgent,if (it.stage == Stage.Failed) "New chat" else "Starting a chat…",
            preview = it.text,updatedAt = it.time,projectId = it.createProject) }
        drafts.value = queue.entries.filter { it.stage == Stage.Draft }.associate { it.chat to it.text }
        val waiting = remote[id].orEmpty()
        // Keep the finished words until the saved message has been read back.
        val rows = history[id].orEmpty()
        finishing[id]?.let { end ->
            if (rows.any { it.id == end.id || end.id.isBlank() && !it.mine && it.request == end.request })
                finishing.remove(id)
        }
        val local = queue.display(id,rows + listOfNotNull(finishing[id])).filterNot { m ->
            m.delivery == Delivery.Next && waiting.any { it.request == m.request }
        }
        messages.value += id to (local.filterNot { it.delivery == Delivery.Next } + waiting +
            local.filter { it.delivery == Delivery.Next })
    }

    // The screen may write once more under the first id of a chat that has just moved.
    fun edit(from: String, text: String) {
        val id = moved.value[from] ?: from
        queue.edit(id,text)
        render(id)
    }

    override fun sentHere(agent: String, text: String) = agent to text in sent

    override suspend fun send(id: String, text: String) = submit(id,text,false)
    fun submit(from: String, text: String, fromDraft: Boolean) {
        val id = moved.value[from] ?: from
        if (text.isBlank() || id.isBlank() || !link.paired.value) {
            error.value = "Not sent. Check your connection and try again."
            return
        }
        if (fromDraft && queue.draft(id)?.text != text) {
            error.value = "Not sent. Check the message and try again."
            return
        }
        queue.enqueue(id,text,fromDraft)
        render(id)
        pump()
    }

    fun retry(id: String, request: String) {
        queue.retry(request)
        render(id)
        pump()
    }

    private fun pump() {
        if (!ready || !online) return
        createChats()
        while (true) {
            val next = queue.next(blocked) ?: break
            val id = next.str("conversation_id")
            watch(id)
            render(id)
            cache()
            val target = Target(id,next.str("request_id"))
            val wire = merge(next,field("face_id",JsonPrimitive(conversations.value.find { it.id == id }?.agent ?: "assistant")))
            receipts.remove(target)?.cancel()
            receipts[target] = scope.launch {
                do {
                    if (!guarded { link.send(wire) }) break
                    delay(10_000)
                } while (online && ready && queue.follows && queue.awaiting(target))
                receipts.remove(target)
            }
        }
        retryJob?.cancel()
        val now = System.currentTimeMillis()
        val due = queue.entries.filter { it.stage == Stage.Ready && it.retryAt > now }.minOfOrNull { it.retryAt }
        if (due != null) retryJob = scope.launch {
            delay(due - now)
            pump()
        }
        publishRunning()
    }

    private fun publishRunning() {
        val now = System.currentTimeMillis()
        running.value = queue.confirmedReplies().map { (id,reply) ->
            val title = conversations.value.find { it.id == id }?.title ?: "Working"
            Running(id,title,reply.since,reply.steps.map { it.label() }.ifEmpty { listOf("Working") },stale = reply.stale(now),lastFrame = reply.last,trail = reply.steps, request = reply.request)
        } + jobs
    }

    private fun watch(id: String) {
        watching += id
        checks.remove(id)?.cancel()
        val reply = queue.replies[id] ?: return
        checks[id] = scope.launch {
            delay((reply.last + 60_000 - System.currentTimeMillis()).coerceAtLeast(1))
            if (queue.replies[id] === reply) {
                publishRunning()
                if (online && !queue.follows) read(id) { checkState(id) }
            }
        }
    }

    fun checkAgain(id: String) {
        scope.launch { guarded { if (queue.follows) follow() else checkState(id) } }
    }

    private suspend fun checkState(id: String) {
        val reply = queue.replies[id]
        val row = link.call("/conversations/${pathId(id)}").jsonObject
        val ended = !row.flag("running") && reply === queue.replies[id]
        if (ended) {
            blocked += id
            queue.replies.remove(id)
            publishRunning()
        }
        load(id)
        if (ended) {
            if (id !in queue.replies) endIdle(id)
            blocked.remove(id)
        }
        pump()
    }

    private fun endIdle(id: String) {
        checks.remove(id)?.cancel()
        watching -= id
        queue.idle(id)
        render(id)
        publishRunning()
        cache()
    }

    private fun onEvent(event: JsonObject) {
        if (event.str("type") in setOf("work_changed","waiting_changed","message_complete","generation_stopped"))
            sharedWork.event(event.str("type") == "work_changed")
        if (event.str("type") == "tool_activity" && event.str("phase") == "result")
            changed(event.str("conversation_id"),event.str("tool"))
        if (liveEvent(event)) return
        when (val type = event.str("type")) {
            "look_changed" -> scope.launch {
                lookNeeded = !read("look") { readLook() }
                val revision = event.id("revision").toLongOrNull() ?: return@launch
                if (event.str("author_kind") == "agent" && revision > answered &&
                    revision >= (notice.value?.id("revision")?.toLongOrNull() ?: 0)) notice.value = event
                refreshSoon()
            }
            "work_changed" -> {
                val chat = event.id()
                if (event.str("kind") == "chat" && chat.isNotBlank() && (chat == openId || chat in awaited)) {
                    changedChats += chat
                    if (chat in awaited) settled += chat // The work has ended, with or without words.
                }
                refreshSoon()
            }
            "new_approval","approval_request","waiting_changed","builder_wait" -> refreshSoon()
            "digest" -> alerts.digest()
            "chunk","tool_activity","question","queued","turn_state","message_complete","generation_stopped","error" -> {
                val target = queue.route(event.str("conversation_id"),event.str("request_id"),type)
                    ?: return refreshSoon()
                val id = target.chat
                when {
                    type == "queued" || type == "turn_state" && event.str("state") == "queued" -> {
                        queue.queued(target)
                        watch(id)
                        refreshSoon()
                    }
                    type in setOf("chunk","tool_activity","question") ||
                        type == "turn_state" && (event.flag("running") || event.str("state") == "running") -> {
                        val now = System.currentTimeMillis()
                        queue.progress(target,now) { reply ->
                            when (type) {
                                "chunk" -> reply.copy(text = reply.text + event.str("content"))
                                "tool_activity" -> reply.tool(event.str("tool"),event.str("phase"),
                                    event.id("elapsed_ms").toLongOrNull(),now)
                                else -> reply
                            }
                        }
                        watch(id)
                        if (type == "question" || type == "turn_state") refreshSoon()
                        if (type == "tool_activity") cache()
                    }
                    else -> terminal(target,event)
                }
                render(id)
                pump()
            }
        }
    }

    private fun terminal(target: Target, event: JsonObject) {
        val id = target.chat
        val type = event.str("type")
        val failure = event.obj("failure")
        val reason = event.str("stopped_reason")
        if (type == "message_complete" || failure.isNotEmpty()) queue.saved(target)
        else if (type == "error") queue.recordError(target,event.str("code","refused"))
        val reply = queue.finish(target)
        val steps = reply?.steps?.map { it.label() }.orEmpty()
        val messageId = event.id("message_id")
        val text = reply?.text.orEmpty()
        if ((messageId.isNotBlank() && text.isNotBlank()) || failure.isNotEmpty() || reason.isNotBlank()) {
            finishing[id] = Message(if (failure.isNotEmpty() && !failure.flag("partial")) failure.str("text") else text,
                false,System.currentTimeMillis(),steps,messageId,target.request,trail = reply?.steps.orEmpty(),
                stopped = reason.isNotEmpty(),stoppedReason = reason,failure = failure)
        }
        publishWaiting()
        if (reply != null) checks.remove(id)?.cancel()
        blocked += id
        scope.launch {
            val loaded = read(id) { load(id) }
            if (loaded) {
                if (type == "error" && failure.isEmpty() && reason.isBlank() && queue.entries.none { it.chat == id && it.request == target.request && it.stage != Stage.Saved }) {
                    error.value = "Bob couldn’t finish the reply."
                } else if (type == "error" && queue.entries.any { it.request == target.request && it.stage == Stage.Failed })
                    error.value = event.str("message","Not sent")
                if (steps.isNotEmpty()) history += id to history[id].orEmpty().map {
                    if (!it.mine && (it.id == messageId || messageId.isBlank() && it.request == target.request))
                        it.copy(steps = steps) else it
                }
                if (id !in queue.replies && queue.entries.none { it.chat == id && it.stage == Stage.Queued }) watching -= id
                blocked.remove(id)
                render(id)
                cache()
            }
            changed(id,ended = true)
            refreshSoon()
            pump()
        }
    }

    fun handled(event: JsonObject) {
        answered = maxOf(answered,event.id("revision").toLongOrNull() ?: 0)
        vault.write("answered",JsonPrimitive(answered))
        if (notice.value == event) notice.value = null
    }

    override suspend fun stop(id: String) {
        guarded {
            if (id.startsWith("run:")) {
                val run = pathId(id.substringAfter(':'))
                val body = buildJsonObject {
                    put("contract_version",1); put("request_key",UUID.randomUUID().toString())
                }
                try { link.call("/workflow-runs/$run/stop","POST",body) }
                catch (e: GatewayError) {
                    if (e.status != 404) throw e
                    link.call("/agent-services/runs/$run/cancel","POST",merge(body,field("contract_version",JsonPrimitive(2))))
                }
                refreshSoon()
            } else {
                val request = queue.replies[id]?.request.orEmpty()
                if (queue.follows && request.isBlank()) { follow(); return@guarded }
                link.send(buildJsonObject {
                    put("type","stop_generation"); put("conversation_id",id)
                    if (queue.follows) put("request_id",request)
                })
            }
        }
    }

    override suspend fun answer(id: String, text: String) { respond(id,true,text) }
    override suspend fun decide(id: String, approve: Boolean) { respond(id,approve) }

    suspend fun respond(id: String, approve: Boolean, answer: String? = null, question: String = ""): Boolean {
        fun failed(words: String): Boolean { error.value = words; return false }
        val changed = "This request changed or was answered elsewhere."
        if (!online || link.role.value != "approve") return failed("Connect to Bob with permission to respond.")
        val item = waiting.value.find { it.key == id } ?: return failed(changed)
        val command = item.decision(approve,answer) ?: return failed("Open Bob on the computer to respond.")
        if (id in deciding) return false
        pending(id,question.ifBlank { answer.orEmpty() })
        deciding[id] = item
        sending.value += id to "Sending..."
        val slow = scope.launch {
            delay(1500)
            if (id in deciding) sending.value += id to "Checking the request…"
        }
        try {
            // Recheck the rendered revision. Never hold the refresh lock during a command.
            if (item.kind != "question") {
                sync.withLock { waitingFeed() }
                if (feed.none { it.key == id }) return failed(changed)
            }
            slow.cancel()
            val doing = scope.launch {
                delay(1500)
                if (id in deciding) sending.value += id to
                    if (approve && answer == null) "Bob is doing it now" else "Waiting for Bob to confirm"
            }
            val result = try {
                link.call(command.path,"POST",command.body,if (item.kind in setOf("builder","job","approval","pc")) 660_000 else 15_000) as? JsonObject ?: empty
            } finally { doing.cancel() }
            val problem = result.decisionProblem(approve,item.kind)
            // A recorded decision can still fail when the work starts.
            if (result.str("agent_resume") == "failed" || result.str("state") in setOf("allowed","expired") ||
                result.str("status") == "expired")
                feed = feed.filterNot { it.key == id }
            if (problem != null && (question.isBlank() || result.str("agent_resume") != "failed")) return failed(problem)
            if (question.isNotBlank()) submit(item.conversation,question,false)
            if (problem != null) error.value = problem
            if (result.str("agent_resume") == "ok" && item.conversation.isNotBlank()) {
                await(item.conversation,true)
                if (approve) resumed.value += item.conversation
            }
            if (item.kind == "question") resolved += item.source.id()
            feed = feed.filterNot { it.kind == item.kind && it.source.id() == item.source.id() }
            return true
        } catch (e: Exception) {
            currentCoroutineContext().ensureActive()
            return failed(e.decisionProblem())
        } finally {
            slow.cancel()
            if (link.paired.value && scope.isActive) pending(id,null)
            deciding.remove(id)
            sending.value -= id
            publishWaiting()
            cache()
            refreshSoon()
        }
    }

    private suspend fun readLook() = edits.withLock { fetchLook() }
    private suspend fun fetchLook() {
        val current = link.call("/look").jsonObject.revision()
        val history = link.call("/look/history").jsonObject.items("items").map { it.revision() }
        look.value = LookHistory(history.filter { it.number < current.number }.sortedBy { it.number } +
            listOfNotNull(current.takeIf { it.number > 0 }))
        alerts.configure(look.value.patch,link.device)
        cache()
    }

    private suspend fun change(path: String, body: JsonObject): Boolean {
        if (look.value.newer) return false
        return guarded {
            edits.withLock {
                try { link.call(path,if (path == "/look") "PATCH" else "POST",body) }
                finally { if (online) fetchLook() }
            }
        }
    }

    override suspend fun saveLook(patch: JsonObject, note: String) { change("/look",buildJsonObject {
        put("base_revision",look.value.revisions.lastOrNull()?.number ?: 0L)
        put("patch",patch); put("note",note)
    }) }
    override suspend fun undoLook(index: Int) {
        look.value.revisions.getOrNull(index)?.let { undoRevision(it.number) }
    }
    suspend fun undoRevision(number: Long) = change("/look/undo",field("revision",JsonPrimitive(number)))
    override suspend fun resetLook() { change("/look/reset",empty) }

    fun reload() {
        error.value = ""
        scope.launch {
            if (ready && online) { refresh(); if (openId.isNotBlank()) open(openId) }
            else link.foreground()
        }
    }

    private suspend fun stamped(path: String): JsonObject {
        val old = pagesByPath[path]
        val stamp = old?.str("stamp").orEmpty()
        val query = if (stamp.isBlank()) "" else (if ('?' in path) "&" else "?") + "known=" + pathId(stamp)
        val response = link.call(path + query).jsonObject
        if (old != null && response.flag("unchanged")) return old
        pagesByPath[path] = response
        return response
    }

    private suspend fun listAll(path: String): List<JsonObject> {
        val rows = mutableListOf<JsonObject>()
        val prefix = path + (if ('?' in path) "&" else "?") + "limit=100&offset="
        do {
            val page = stamped(prefix + rows.size)
            val part = page.items("items")
            if (part.isEmpty()) break
            rows += part
        } while (rows.size < page.num("total"))
        return rows
    }

    private suspend fun readDecisions() {
        val zone = ZoneId.systemDefault()
        decisions.value = listAll("/decided?date=${LocalDate.now(zone)}&zone=${pathId(zone.id)}")
        decided.value = (decisions.value + decided.value).distinctBy { it.decisionKey() }.take(300)
    }

    suspend fun decisionDetails(row: JsonObject): JsonObject? {
        if (!online || "decided.open" !in offers.value) return null
        var result: JsonObject? = null
        guarded(true) {
            val key = row.str("kind") + ":" + row.id()
            result = link.call("/decided?id=" + pathId(key)).jsonObject.items("items").singleOrNull()
        }
        return result
    }

    private val modelLock = Mutex()
    override suspend fun model(id: String, patch: JsonObject?) {
        if (!online) {
            if (patch != null) error.value = "Connect to Bob to change the model."
            return
        }
        modelLock.withLock {
            val ok = guarded(patch == null) {
                val path = "/conversations/${pathId(id)}/preferences"
                val prefs = link.call(path,if (patch == null) "GET" else "PATCH",patch).jsonObject
                require("choices" in prefs)
                models.value += id to prefs
            }
            if (ok) missing.value -= "model:$id" else if (patch == null) missing.value += "model:$id"
        }
    }

    private val reading = mutableSetOf<String>()
    fun onScreen(id: String, message: String) {
        if (message.isBlank() || !visible || openId != id || !online || !queue.follows ||
            conversations.value.none { it.id == id && it.unread } || !reading.add(id)) return
        scope.launch {
            try { mark(id,message) } finally { reading.remove(id) }
        }
    }
    private suspend fun mark(id: String, message: String?) = guarded(message != null) {
        val response = link.call("/conversations/${pathId(id)}/seen","PUT",field("message_id",JsonPrimitive(message))).jsonObject
        conversations.value = conversations.value.map {
            if (it.id == id) it.copy(unread = response.flag("unread")) else it
        }
        cache()
    }

    override suspend fun changeChat(id: String, action: String, title: String): Boolean {
        // Bob does not know this chat yet. Only this phone has its letter.
        if (queue.pendingChats().any { it.chat==id }) {
            if (action!="delete" || id in inFlight) {
                error.value = "This chat has not started yet."
                return false
            }
            queue.forget(id)
            blocked -= id
            watching -= id
            render(id)
            messages.value -= id
            return true
        }
        if (!online) {
            error.value = "Connect to Bob to change this chat."
            return false
        }
        val row = conversations.value.find { it.id == id } ?: return false
        if (action == "unread" && queue.follows) return mark(id,null)
        return guarded {
            val path = "/conversations/${pathId(id)}"
            val next = when (action) {
                "rename" -> {
                    link.call("$path/rename","POST",field("title",JsonPrimitive(title)))
                    trackTitle(id,false)
                    row.copy(title = title)
                }
                "delete" -> {
                    link.call(path,"DELETE")
                    history -= id
                    remote.remove(id)
                    messages.value -= id
                    trackTitle(id,false)
                    null
                }
                "unread" -> {
                    seen = JsonObject(seen - id)
                    vault.write("seen",seen)
                    row.copy(unread = true)
                }
                "pin" -> row.copy(pinned = !row.pinned)
                "archive" -> row.copy(archived = !row.archived)
                else -> return@guarded
            }
            flags = if (next == null) JsonObject(flags - id) else JsonObject(flags + (id to buildJsonObject {
                put("archive",next.archived); put("pin",next.pinned)
            }))
            vault.write("chatFlags",flags)
            conversations.value = conversations.value.mapNotNull { if (it.id == id) next else it }
            cache()
        }
    }

    private fun applyQueue(id: String, rows: List<JsonObject>) {
        val items = rows.map { row ->
            Message(row.str("content"),true,row.time(),request = row.str("request_id"),
                delivery = Delivery.Next,editable = row.flag("mine") || link.role.value == "approve")
        }
        // Once the server has the letter, its ordered list owns edits and removal.
        queue.history(id,items.map { it.request }.toSet())
        if (items.isEmpty()) remote.remove(id) else remote[id] = items
        render(id)
        cache()
    }

    private suspend fun loadQueue(id: String) = pages.getOrPut(id) { Mutex() }.withLock {
        applyQueue(id,stamped("/conversations/${pathId(id)}/queued").items("items"))
    }

    override suspend fun changeQueue(id: String, request: String, action: String, text: String): Boolean {
        val target = Target(id,request)
        if (queue.localChange(target,action,text)) {
            render(id)
            if (action == "now" && online) stop(id)
            pump()
            return true
        }
        if (!queue.follows || !online) {
            error.value = "Could not change this message. Check the chat and try again."
            return false
        }
        return guarded {
            val path = "/conversations/${pathId(id)}/queued/${pathId(request)}"
            when (action) {
                "remove" -> link.call(path,"DELETE")
                "now" -> link.call(path,"PATCH",field("now",JsonPrimitive(true)))
                else -> link.call(path,"PATCH",field("content",JsonPrimitive(text)))
            }
            queue.acknowledge(request)
            loadQueue(id)
        }
    }

    private suspend fun follow() {
        link.send(buildJsonObject {
            put("type","follow")
            put("chats",strings(listOf(openId).filter { it.isNotBlank() }))
        })
    }

    private fun following(event: JsonObject) {
        poll?.cancel()
        queue.following()
        followingLive.value = true
        val first = !negotiation.isCompleted
        offers.value = event.ids("offers")
        if (first || sharedWork.available.value != offers.value) sharedWork.connected(offers.value)
        if ("decided.list" !in offers.value) decisions.value = emptyList()
        negotiation.complete(Unit)
        val active = event.items("running").associate { it.str("conversation_id") to it.str("request_id") }
        val finished = (queue.replies.keys + watching).filter { id ->
            val request = queue.replies[id]?.request.orEmpty()
            id !in active && !queue.awaiting(Target(id,request))
        }
        for (id in finished) {
            queue.replies.remove(id)
            checks.remove(id)?.cancel()
            blocked += id
            scope.launch {
                if (read(id) { load(id,recover = true) }) {
                    if (id !in queue.replies) endIdle(id)
                    blocked.remove(id)
                    pump()
                }
            }
        }
        publishWaiting()
        publishRunning()
    }

    private fun liveEvent(event: JsonObject): Boolean {
        val type = event.str("type")
        val id = event.str("conversation_id")
        val key = event.str("request_id")
        if (type == "following") { following(event); return true }
        if (type == "error" && id.isEmpty() && key.isEmpty() && !queue.follows) {
            if (event.str("code") in setOf("unknown_frame","unknown_type","unsupported","unknown_operation")) sharedWork.connected(emptyList())
            negotiation.complete(Unit)
            if (!ready) return true
        }
        if (!queue.follows) return false
        if (type == "reply_suggestion") {
            val last = history[id]?.lastOrNull() ?: return true
            if (last.finishedNormally() && last.id == event.id("message_id")) {
                history += id to (history.getValue(id).dropLast(1) + last.copy(
                    suggestion = suggestionOk(event.str("text")).orEmpty(),canSend = event.flag("send")))
                render(id)
                cache()
            }
            return true
        }
        if (id.isBlank() || key.isBlank()) return false
        val target = Target(id,key)
        if (type == "queued") {
            queue.queued(target)
            render(id)
            scope.launch { read("next:$id") { loadQueue(id) } }
            pump()
            return true
        }
        val seq = event.id("seq").toLongOrNull()
        val old = queue.replies[id]?.takeIf { it.request == key }
        if (seq == null && !event.flag("final")) {
            if (type == "error") {
                if (queue.awaiting(target)) {
                    queue.fail(target)
                    queue.finish(target)
                    render(id)
                    pump()
                }
                if (event.str("code") == "no_active_generation") scope.launch { guarded(true) { follow() } }
                else error.value = event.str("message","Not sent")
            }
            // Stop acknowledgements don't close the running turn.
            return type in listOf("generation_stopped","error")
        }
        if (seq != null && seq <= (ended[target] ?: 0)) return true
        val now = System.currentTimeMillis()
        val base = old ?: Reply(key,now)
        val next = base.frame(event,now)
        if (seq != null && next === base) return true
        val unknown = old == null && queue.entries.none { it.request == key }
        if (event.flag("final")) {
            ended[target] = next.seq
            if (event.str("code") == "message_removed") queue.acknowledge(key)
            terminal(target,event)
        } else {
            if (unknown && type != "reply_so_far") scope.launch { read(id) { load(id) } }
            if (type == "reply_so_far") {
                remote[id] = remote[id].orEmpty().filterNot { it.request == key }
                if (unknown || id == openId || old?.text?.isNotBlank() == true)
                    scope.launch { read(id) { load(id) } }
            }
            if (old == null && type != "reply_so_far" && id in queue.replies) return true
            // Answered elsewhere, or Bob stopped waiting live and set it aside. Only his list knows which.
            if (old?.question != null && next.question == null) refreshSoon()
            queue.snapshot(target,next)
            if (next.question != old?.question) publishWaiting()
            watch(id)
            if (type == "error") error.value = event.str("message","Bob is trying again.")
            if (type == "question") refreshSoon()
        }
        render(id)
        pump()
        return true
    }
}
