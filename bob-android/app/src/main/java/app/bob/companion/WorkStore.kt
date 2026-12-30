package app.bob.companion

import androidx.compose.runtime.*
import app.bob.companion.link.*
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.serialization.json.*
import java.time.*

fun todayPath(day: LocalDate) = "/today?date=$day&zone=${pathId(ZoneId.systemDefault().id)}&week_from=${day.weekStart()}"
fun calendarPath(first: LocalDate, last: LocalDate, reminders: Boolean = false) =
    "/calendar?from=$first&to=$last&zone=${pathId(ZoneId.systemDefault().id)}" + if (reminders) "&kind=entry" else ""
fun projectPath(id: String) = "/projects/${pathId(id)}?full=1"

val sampleOffers = listOf("today","calendar.list","calendar.run","projects.list","projects.board","projects.get",
    "tasks.list","library.list","builder.preview","files.read","files.list","work.undo")
val BobClient.work get() = when (this) {
    is RealBob -> sharedWork
    is SampleBob -> sharedWork
    else -> error("No work session")
}

interface WorkLink {
    val online: Boolean
    val role: String
    suspend fun call(path: String, method: String, body: RowData?): RowData
    suspend fun save(name: String, data: RowData)
    suspend fun read(name: String): RowData? = null
    suspend fun names(prefix: String): List<String> = emptyList()
    suspend fun remove(name: String) {}
}
private class PhoneWorkLink(val link: Link) : WorkLink {
    override val online get() = link.status.value == Status.Connected
    override val role get() = link.role.value
    override suspend fun call(path: String, method: String, body: RowData?) = link.call(path,method,body).jsonObject
    override suspend fun save(name: String, data: RowData) = withContext(Dispatchers.IO) { link.vault.savePaired(name,data) }
    override suspend fun read(name: String) = withContext(Dispatchers.IO) { link.vault.read(name) as? RowData }
    override suspend fun names(prefix: String) = withContext(Dispatchers.IO) { link.vault.names(prefix) }
    override suspend fun remove(name: String) = withContext(Dispatchers.IO) { link.vault.delete(name) }
}

internal fun RowData.uniquePage(): RowData {
    if ("items" !in this) return this
    return with("items" to JsonArray(items("items").distinctBy {
        Triple(it.str("kind"),it.id().ifBlank { it.str("path") },it.str("start"))
    }))
}

class WorkStore(val client: BobClient, val scope: CoroutineScope, saved: RowData = empty,
                private val transport: WorkLink? = (client as? RealBob)?.link?.let(::PhoneWorkLink)) {
    private val real = client as? RealBob
    private val sample = (client as? SampleBob)?.takeIf { transport == null }?.let(::SampleWork)
    private val link = real?.link
    val available = MutableStateFlow(if (sample != null) sampleOffers else saved.ids("offers"))
    val pages = mutableStateMapOf<String,RowData>().apply {
        saved.obj("pages").forEach { (path,v) -> if (!path.endsWith("/picture")) put(path,v.jsonObject.uniquePage()) }
    }
    private val known = object : LinkedHashMap<String,RowData>(32,.75f,true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String,RowData>?) = size > 96
    }
    val loading = mutableStateMapOf<String,Boolean>()
    val errors = mutableStateMapOf<String,String>()
    var messageAt by mutableLongStateOf(0L)
    private var notice by mutableStateOf("")
    var message: String
        get() = notice
        set(value) {
            notice = value
            if (value.isNotEmpty()) { messageAt = System.currentTimeMillis(); undo = empty }
        }
    var calendarCopy by mutableStateOf(empty)
    // A newer offline calendar may replace a previously opened day.
    fun useSavedCalendar(path: String): Boolean {
        if (!path.startsWith("/today?") && !path.startsWith("/calendar?")) return false
        val copy = calendarCopy
        if (selected.toString() !in copy.str("from")..copy.str("to")) return false
        val page = pages[path] ?: return true
        return path.startsWith("/today?") &&
            (page.id("readAt").toLongOrNull() ?: 0L) + 5000 < (copy.id("readAt").toLongOrNull() ?: 0L)
    }

    var reminderVisit by mutableIntStateOf(0)
        private set

    suspend fun awaitSavedCalendar() { restoreLists?.join() }

    fun openReminder(target: ReminderTarget) {
        leaveSheets()
        selected = target.day
        month = false
        reminderVisit++
        if (target.id.isBlank()) return
        // A newer copy can also tell us that this occurrence was moved or deleted.
        val data = listOfNotNull(pages[todayPath(selected)],calendarCopy.takeIf {
            selected.toString() in it.str("from","0001-01-01")..it.str("to","9999-12-31")
        }).maxByOrNull { it.id("readAt").toLongOrNull() ?: 0L } ?: empty
        val entry = data.obj("entries").obj(target.id)
        val found = data.items("items").any {
            val start = it.str("start")
            it.id()==target.id && it.str("kind")=="entry" && start.isNotBlank() &&
                (if (start.length==10) start else start.moment().toString()) == target.start
        }
        if (!found || entry.isEmpty()) {
            message = "This entry isn’t available on this device."
            return
        }
        edit("calendar",entry)
        editor = editor?.with("occurrence" to selected)
    }

    var scrollNow by mutableIntStateOf(0)
    var scrollDock by mutableStateOf(false)
    fun goToday() {
        if (selected == LocalDate.now() && !month) scrollNow++
        selected = LocalDate.now()
        month = false
    }
    suspend fun keepCalendar(data: RowData) {
        calendarCopy = data
        transport?.save("calendarCopy",data)
    }
    suspend fun picture(path: String, sha: String): RowData? {
        val vault = link?.vault
        if (vault != null && sha.matches(Regex("[a-fA-F0-9]{64}"))) {
            val cached = withContext(Dispatchers.IO) { runCatching { vault.read("picture:$sha") as? RowData }.getOrNull() }
            if (cached != null) return cached
        }
        if (!online) return null
        return try {
            val data = request(path)
            if (sha == data.str("sha256")) withContext(Dispatchers.IO) { vault?.savePicture(sha,data) }
            data
        } catch (e: Exception) { currentCoroutineContext().ensureActive(); null }
    }
    var pending by mutableStateOf(saved.obj("pending"))
        private set
    var undo by mutableStateOf(saved.obj("undo"))
        private set
    var conflict by mutableStateOf<RowData?>(null)
        private set
    var busy by mutableStateOf(false)
        private set
    var editor by mutableStateOf<RowData?>(null)
    var move by mutableStateOf<RowData?>(null)
    var run by mutableStateOf<RowData?>(null)
    var preview by mutableStateOf<RowData?>(null)
    var file by mutableStateOf<RowData?>(null)
    /** The app whose sheet is open, and the one that has just opened in the browser. */
    var about by mutableStateOf<RowData?>(null)
    var chosen by mutableStateOf(empty)
    var detail by mutableStateOf<RowData?>(null)
    var selected by mutableStateOf(LocalDate.now())
    var month by mutableStateOf(false)
    var zone by mutableStateOf(ZoneId.systemDefault())
    var day by mutableStateOf(LocalDate.now())
    fun clockChanged() {
        zone = ZoneId.systemDefault()
        val today = LocalDate.now(zone)
        if (selected == day) selected = today
        day = today
    }
    var active by mutableStateOf(emptyList<String>())
    // Keep the first frame independent of the size of yesterday's lists and pictures.
    private val restoreLists = link?.let { connection ->
        scope.launch(Dispatchers.Main) {
            // Post behind the first traversal so decrypting pictures and the long
            // lists doesn't contend with the first screen for CPU or the vault.
            if (saved.obj("pages").isNotEmpty()) withTimeoutOrNull(500) {
                suspendCancellableCoroutine<Unit> { ready ->
                    val frames = android.view.Choreographer.getInstance()
                    val callback = android.view.Choreographer.FrameCallback {
                        android.os.Handler(android.os.Looper.getMainLooper()).post { ready.resumeWith(Result.success(Unit)) }
                    }
                    ready.invokeOnCancellation { frames.removeFrameCallback(callback) }
                    frames.postFrameCallback(callback)
                }
            }
            val calendar = withContext(Dispatchers.IO) { runCatching { connection.vault.read("calendarCopy") as? RowData }.getOrNull() }
            if (calendar != null && calendarCopy.isEmpty()) calendarCopy = calendar.uniquePage()
            val copy = withContext(Dispatchers.IO) {
                runCatching { connection.vault.read("workPages") as? RowData }.getOrNull()
            } ?: return@launch
            copy.forEach { (path,data) -> if (path !in pages && data is RowData && !path.endsWith("/picture")) pages[path] = data.uniquePage() }
            real?.projects?.value = pages["/projects"]?.items("items").orEmpty()
        }
    }
    private var saveJob: Job? = null
    private var dirty = false
    private val reading = mutableMapOf<String,Deferred<RowData?>>()
    private val last = mutableMapOf<String,Long>()
    private val scheduled = mutableSetOf<String>()
    private val online get() = transport?.online != false
    private val writable get() = online && (transport == null || transport.role == "approve")
    val reminders = real?.let { ReminderClock(it,scope) }
    internal val typed = TypedPages(this,transport)

    init {
        if (real != null) real.projects.value = pages["/projects"]?.items("items").orEmpty()
        if ((undo.id("at").toLongOrNull() ?: 0L) < System.currentTimeMillis()-12000) undo = empty
        if (pending.isNotEmpty()) message = "Bob didn’t confirm the last change."
    }

    fun connected(offers: List<String>?) {
        if (offers == null) return
        clockChanged()
        available.value = offers
        save()
        typed.flushAll()
        if ("calendar.list" in offers) reminders?.refresh()
        if ("projects.board" in offers) load("/projects")
        if ("tasks.list" in offers) load("/tasks")
    }

    fun event(work: Boolean) {
        if (work && "calendar.list" in available.value) reminders?.refresh()
        (active + listOfNotNull("/tasks".takeIf { work && "tasks.list" in available.value }, "/library".takeIf { work && (it in pages || typed.deleted.isNotEmpty()) }, "/projects".takeIf { "projects.board" in available.value })).distinct().forEach { path ->
            if (scheduled.add(path)) scope.launch {
                try {
                    reading[path]?.await()
                    delay(((last[path] ?: 0L) + 5000 - System.currentTimeMillis()).coerceIn(0,5000))
                    if (path in active || path in listOf("/projects","/tasks","/library")) load(path)
                } finally { scheduled.remove(path) }
            }
        }
    }

    private var saveAfter = 0L
    private fun save() {
        if (link == null) return
        dirty = true
        saveAfter = System.currentTimeMillis()+2000
        if (saveJob?.isActive != true) saveJob = scope.launch { drain() }
    }
    fun flush() {
        flushDrafts()
        if (!dirty) return
        saveAfter = 0L
        saveJob?.cancel()
        saveJob = scope.launch { drain() }
    }
    private suspend fun drain() {
        restoreLists?.join()
        while (dirty) {
            while (saveAfter > System.currentTimeMillis()) delay((saveAfter-System.currentTimeMillis()).coerceIn(1,2000))
            dirty = false
            val all = pages.toMap()
            val home = todayPath(LocalDate.now())
            val data = row("offers" to strings(available.value),"pages" to JsonObject(all.filterKeys { it == home }))
            try {
                transport?.save("work",data)
                transport?.save("workPages",JsonObject(all.filterKeys { it != home && !it.endsWith("/picture") }))
            } catch (e: Exception) { currentCoroutineContext().ensureActive(); message = "Could not keep a copy on this device." }
        }
    }

    suspend fun request(path: String, method: String = "GET", body: RowData? = null): RowData =
        if (sample != null) {
            if (method == "GET") sample.read(path) else sample.write(path,method,body ?: empty)
        } else transport!!.call(path,method,body)

    private suspend fun stamped(path: String): RowData {
        val old = known[path]
        val stamp = old?.str("stamp").orEmpty()
        val query = if (stamp.isBlank()) "" else (if ('?' in path) "&" else "?") + "known=" + pathId(stamp)
        val result = request(path+query)
        if (old != null && result.flag("unchanged")) return old
        known[path] = result
        return result
    }

    suspend fun readAll(path: String): RowData {
        if (sample != null || path.startsWith("/today?") || path.contains("?full=1") || path.endsWith("/picture")) return stamped(path).uniquePage()
        val prefix = path + (if ('?' in path) "&" else "?") + "limit=" + (if (path.startsWith("/calendar")) 200 else 100) + "&offset="
        for (attempt in 0..2) {
            val rows = mutableListOf<RowData>()
            val entries = mutableMapOf<String,JsonElement>()
            val first = stamped(prefix + 0)
            var page = first
            while (true) {
                if (attempt < 2 && (first["total"] != page["total"] || first["stamp"] != page["stamp"])) break
                val part = page.items("items")
                check("items" in page && (part.isNotEmpty() || page.num("total") <= rows.size))
                rows.addAll(part)
                entries.putAll(page.obj("entries"))
                if (rows.size >= page.num("total")) return first.with("items" to JsonArray(rows),
                    "entries" to JsonObject(entries)).uniquePage()
                page = stamped(prefix + rows.size)
            }
        }
        error("Could not read this list")
    }

    fun load(path: String): Deferred<RowData?>? {
        if (!online) return null
        reading[path]?.let { return it }
        val job = scope.async(start = CoroutineStart.LAZY) {
            loading[path] = true
            last[path] = System.currentTimeMillis()
            try {
                val data = readAll(path).with("readAt" to System.currentTimeMillis())
                if (path == "/projects") when (client) {
                    is RealBob -> client.projects.value = data.items("items")
                    is SampleBob -> client.projects.value = data.items("items")
                }
                pages[path] = data
                if (path == "/library") typed.listed(data.items("items"))
                errors.remove(path)
                // Keep recent details without evicting the three main lists or today's saved copy.
                if (pages.size > 48) pages.keys.filter { it !in active && it !in listOf("/projects","/tasks","/library",todayPath(LocalDate.now())) }
                    .minByOrNull { pages[it]?.id("readAt")?.toLongOrNull() ?: 0 }?.let { pages.remove(it) }
                save()
                data
            } catch (e: Exception) {
                ensureActive()
                if (online) errors[path] = (e as? GatewayError)?.detail?.ifBlank { null } ?: "Could not load"
                null
            } finally {
                loading.remove(path)
                reading.remove(path)
            }
        }
        reading[path] = job
        job.start()
        return job
    }

    val drafts = mutableStateMapOf<String,RowData>().apply {
        saved.obj("drafts").forEach { (k,v) -> put(k,v.jsonObject) }
    }
    private var draftSave: Job? = null
    private fun flushDrafts(wait: Long = 0L) {
        draftSave?.cancel()
        draftSave = scope.launch {
            delay(wait)
            try { transport?.save("workDrafts",JsonObject(drafts.toMap())) }
            catch (e: Exception) { ensureActive(); message = "Could not keep your draft." }
        }
    }
    fun draft(form: RowData, fields: RowData) {
        drafts[form.draftKey()] = fields
        // Remember what the text was typed on, and the id of a new item.
        drafts["on " + form.draftKey()] = row("original" to form["original"],"id" to form["id"])
        flushDrafts(500)
    }
    fun clearDraft(key: String) {
        drafts.remove(key)
        drafts.remove("on $key")
        flushDrafts()
    }
    fun startOver(form: RowData) {
        clearDraft(form.draftKey())
        // The old text may have been saved after all. The next one must not replace it.
        editor = if (form.obj("original").isEmpty()) form.with("id" to formId())
            else form.with("original" to form.obj("latest").ifEmpty { form.obj("original") })
    }
    // A lost answer: was exactly this text saved after all?
    private fun arrived(form: RowData, typed: RowData): Boolean {
        val saved = (pages.values + calendarCopy).firstNotNullOfOrNull { page ->
            page.obj("entries").obj(form.id()).ifEmpty { page.items("items").find {
                it.id()==form.id() && ("revision" in it || form.str("type")=="projects") } }
        } ?: return false
        val there = form.with("original" to saved)
        return pending.isEmpty() && form.formErrors(typed).isEmpty() &&
            delta(there.fields(there.initialFields(selected)),there.fields(typed)).isEmpty()
    }
    private fun withDraft(form: RowData): RowData {
        val key = form.draftKey()
        val typed = drafts[key] ?: return form
        val on = drafts["on $key"] ?: return form
        if (form.obj("original").isEmpty()) {
            val again = form.with("id" to on["id"]) // The same id cannot be added twice.
            if (!arrived(again,typed)) return again
            clearDraft(key)
            return form
        }
        val was = form.with("original" to on["original"])
        if (was["original"] == form["original"]) return form
        val before = was.initialFields(selected)
        val now = form.initialFields(selected)
        val changes = JsonObject(delta(before,typed).filter { (k,v) -> now[k] != v })
        // The same field was changed on both sides. Saving with the old revision makes Bob ask.
        if ("revision" in on.obj("original") && changes.keys.any { before[it] != now[it] })
            return was.with("latest" to form["original"])
        if (changes.isEmpty()) clearDraft(key) else draft(form,JsonObject(now + changes))
        return form
    }
    fun edit(kind: String, original: RowData = empty, project: String = "") {
        val form = row("type" to kind,"original" to original,"project" to project,
            "id" to original.id().ifEmpty { formId() },"form" to formId())
        editor = withDraft(form)
        if (pending.isEmpty()) message = ""
    }
    fun editTask(item: RowData) {
        val cached = pages["/tasks"]?.items("items")?.find { it.id()==item.id() }
        edit("tasks",cached ?: item.with("due" to item["start"]))
        val form = editor!!
        if (!online) return
        editor = form.with("loading" to true)
        scope.launch {
            val task = load("/tasks")?.await()?.items("items")?.find { it.id()==item.id() } ?: cached
            if (editor?.get("form") != form["form"]) return@launch
            if (task == null) { editor = form.with("failed" to true); return@launch }
            editor = withDraft(form.with("original" to task))
        }
    }
    fun saveForm(form: RowData, values: RowData, delete: Boolean = false) {
        if (pending.isNotEmpty()) return
        val kind = form.str("type")
        val old = form.obj("original")
        val fresh = old.isEmpty()
        val fields = if (delete) empty else form.fields(values)
        val title = values.str("title").trim()
        val base = if (kind=="tasks") old.with("done" to old.str("done_at").isNotEmpty()) else old
        val body = when {
            delete -> null
            fresh -> fields.with("id" to form.id())
            kind=="projects" -> fields
            else -> delta(base,fields).also {
                if (it.isEmpty()) { clearDraft(form.draftKey()); editor = null; return }
            }.with("revision" to old["revision"])
        }
        val path = "/$kind" + if (fresh) "" else "/" + pathId(form.id())
        val verb = when { delete -> "DELETE"; fresh || kind=="projects" -> "POST"; else -> "PATCH" }
        val label = title + when { delete -> " deleted"; fresh -> " added"; else -> " changed" }
        submit(row("path" to path,"method" to verb,"body" to body,"label" to label,"id" to form.id(),
            "draft" to form.draftKey(),"form" to form["form"],"fields" to fields,"sheet" to form,
            "rename" to old["name"].takeIf { kind=="projects" && !fresh }))
    }
    fun change(path: String, method: String, body: RowData?, label: String, source: RowData? = null) {
        if (pending.isNotEmpty()) { message = "Check the last change first."; return }
        submit(row("path" to path,"method" to method,"body" to body,"label" to label,"form" to source?.get("form")))
    }
    private suspend fun receipt(next: RowData, step: RowData) {
        transport?.save("workStep",row("pending" to next,"undo" to step))
        pending = next
        undo = step
    }
    private fun close(req: RowData) {
        val id = req.str("form")
        if (id.isEmpty()) return
        if (editor?.str("form")==id) editor = null
        if (run?.str("form")==id) run = null
        if (move?.str("form")==id) move = null
    }
    fun leaveSheets() {
        preview = null
        file = null
        about = null
        chosen = empty
        run = null
        move = null
        detail = null
        editor = null
        // Preserve the request. Retry brings back the comparison if it still conflicts.
        conflict = null
    }
    fun dismiss() {
        if (busy) return
        scope.launch {
            try {
                val req = pending
                receipt(empty,empty)
                message = ""
                if (conflict != null) { clearDraft(req.str("draft")); close(req) }
                conflict = null
            } catch (e: Exception) { ensureActive(); message = "Could not clear that change." }
        }
    }
    fun retry() {
        val current = editor
        // Only an explicit retry from a reopened draft adopts the original request.
        val req = if (current != null && current.draftKey()==pending.str("draft"))
            pending.with("form" to current["form"],"sheet" to pending.obj("sheet").with("form" to current["form"]))
        else pending
        submit(req)
    }
    fun useMine() {
        val latest = conflict ?: return
        val req = pending.with("body" to pending.obj("body").with("revision" to latest["revision"]))
        conflict = null
        submit(req)
    }
    fun hideUndo(step: RowData) { if (undo == step && !busy) undo = empty }
    fun undo(step: RowData) {
        if (step != undo || busy || pending.isNotEmpty()) return
        if (step.str("rename").isNotBlank()) change(step.str("path"),"POST",row("name" to step["rename"]),"Undone")
        else change("/work/undo","POST",row("change_id" to step["change_id"]),step.str("label"))
    }
    private fun correction(req: RowData, result: RowData): RowData? {
        val key = req.str("draft")
        if (key.isEmpty()) return null
        val form = req.obj("sheet")
        val values = drafts[key]
        if (values != null && req.str("method")!="DELETE") {
            val latest = result.obj("item").ifEmpty { req.obj("fields").with("id" to req.id(),"revision" to result["revision"]) }
            val updated = form.with("original" to latest)
            val open = editor
            if (open != null && open.draftKey()==key && open["form"]!=req["form"]) {
                val rebased = updated.with("form" to open["form"])
                if (rebased.draftKey()!=key) clearDraft(key)
                draft(rebased,values)
                editor = rebased
                return empty
            }
            val valid = form.formErrors(values).isEmpty()
            val fields = if (valid) form.fields(values) else empty
            // Without a change_id, Bob already had this new item from an earlier try and gave it back as it is.
            val there = when {
                req.str("method")!="POST" || form.obj("original").isNotEmpty() || result.id("change_id").isNotEmpty() -> req.obj("fields")
                form.str("type")=="projects" -> req.obj("fields").with("name" to result.str("name",req.obj("fields").str("name")))
                else -> updated.fields(updated.initialFields(selected))
            }
            val patch = delta(there,fields)
            if (!valid || patch.isNotEmpty()) {
                if (editor?.get("form")==req["form"]) editor = updated
                if (updated.draftKey()!=key) { clearDraft(key); draft(updated,values) }
                if (!valid) return empty
                val project = form.str("type")=="projects"
                return req.with("sheet" to updated,"draft" to updated.draftKey(),"fields" to updated.fields(values),
                    "path" to "/${form.str("type")}/${pathId(req.id())}","method" to if (project) "POST" else "PATCH",
                    "body" to if (project) patch else patch.with("revision" to latest["revision"]),
                    "label" to values.str("title").trim()+" changed")
            }
        }
        clearDraft(key)
        return null
    }
    val checking = mutableStateMapOf<String,Boolean>()
    fun tick(t: RowData, done: Boolean) {
        if (busy || pending.isNotEmpty() || !writable) return
        checking[t.id()] = !done
        val body = row("done" to !done)
        change("/tasks/${pathId(t.id())}","PATCH",if ("revision" in t) body.with("revision" to t["revision"]) else body,
            t.str("title") + if (done) " reopened" else " finished")
    }
    private fun submit(request: RowData) {
        if (busy || !writable || request.isEmpty()) return
        busy = true
        message = ""
        scope.launch {
            var req = request
            try {
                while (true) {
                    val path = req.str("path")
                    receipt(req,empty)
                    val result = request(path,req.str("method"),req["body"] as? RowData)
                    if (result.isEmpty() && transport != null) error("Missing response")
                    val next = correction(req,result)
                    if (next != null && next.isNotEmpty()) { req = next; continue }
                    val step = if (req.str("rename").isNotBlank()) req.with("at" to System.currentTimeMillis())
                        else if (result.id("change_id").isBlank() || path == "/work/undo" || path.endsWith("/run")) empty
                        else row("change_id" to result["change_id"],"label" to result.str("note").ifBlank { req.str("label") },"at" to System.currentTimeMillis())
                    receipt(empty,step)
                    if (next == null) close(req)
                    message = when {
                        path == "/work/undo" -> if (result.array("left").isEmpty()) "Undone" else "Other changes were kept."
                        path.endsWith("/run") -> if (result.str("state") == "waiting") "Waiting for approval" else "Started"
                        step.isEmpty() -> req.str("label")
                        else -> ""
                    }
                    if (path.startsWith("/calendar") || path == "/work/undo") reminders?.refresh(true)
                    val refresh = active + listOfNotNull("/projects".takeIf { path.startsWith("/projects") || path.startsWith("/tasks") },
                        "/tasks".takeIf { path.startsWith("/tasks") || path == "/work/undo" },
                        "/library".takeIf { it in pages && (path.startsWith("/library") || path == "/work/undo") })
                    refresh.distinct().forEach { reading[it]?.await(); load(it)?.await() }
                    break
                }
            } catch (e: Exception) {
                ensureActive()
                if (e is GatewayError && e.code == "changed") conflict = e.body.obj("item")
                else if (e is GatewayError && e.status in 400..499) {
                    message = e.detail.ifBlank { "Could not make that change." }
                    // The new item was deleted in the meantime. The same text can be added under a new id.
                    val key = req.str("draft")
                    if (e.status == 409 && key.isNotEmpty() && req.obj("sheet").obj("original").isEmpty()) {
                        val id = formId()
                        drafts["on $key"]?.let { drafts["on $key"] = it.with("id" to id) }
                        editor?.takeIf { it.draftKey()==key }?.let { editor = it.with("id" to id) }
                        flushDrafts()
                    }
                    try { receipt(empty,empty) } catch (_: Exception) { ensureActive() }
                } else message = "Bob didn’t confirm the change."
            } finally { checking.clear(); busy = false }
        }
    }
}
