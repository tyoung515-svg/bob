package app.bob.companion

import androidx.compose.runtime.*
import app.bob.companion.link.GatewayError
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.*
import java.security.MessageDigest

internal const val ROOM = 512 * 1024
internal const val KEYS = 200

/**
 * What was typed in one page that Bob keeps. The page saves in small named parts; each part is compared on its own.
 * [mine] is what Bob does not have yet, null for a part that was removed. [stale] are parts that somebody changed while
 * the page here still shows the old one, [clash] those that were changed on both sides. A clash waits for the person.
 * [tried] was sent, but no answer came: if Bob has it, it was this phone. [gone]: the app was deleted while something waited.
 */
@Serializable
internal data class Typed(
    val id: String, val name: String = "", val rev: Int = -1, val store: Map<String,String> = emptyMap(),
    val mine: Map<String,String?> = emptyMap(), val stale: Set<String> = emptySet(), val clash: Set<String> = emptySet(),
    val tried: Map<String,String?> = emptyMap(), val at: Long = 0, val gone: Boolean = false,
) {
    /** The page as it stands on this phone. */
    val shown get() = store.filterKeys { it !in mine } + mine.mapNotNull { (k,v) -> v?.let { k to it } }
    val waiting get() = mine.filterKeys { it !in clash }

    fun change(set: Map<String,String>, remove: Collection<String>): Typed {
        val changed = remove.associateWith<String,String?> { null } + set
        return copy(mine = (mine + changed).filter { (k,v) -> k in clash || store[k] != v },
            clash = clash + changed.keys.filter { it in stale && store[it] != changed[it] },
            stale = stale - changed.keys)
    }
    /** What Bob has now, which may come from another device. */
    fun meet(now: Int, there: Map<String,String>): Typed {
        val left = mine.filter { (k,v) -> there[k] != v }
        fun own(key: String) = key in tried && tried[key] == there[key]
        val both = left.keys.filter { it in clash || there[it] != store[it] && !own(it) }
        val moved = (store.keys + there.keys).filter { it !in mine && store[it] != there[it] && !own(it) }
        return copy(rev = now,store = there,mine = left,clash = both.toSet(),stale = stale + moved,tried = emptyMap())
    }
    /** The page is drawn again with everything Bob has. */
    fun fresh() = copy(stale = emptySet())
    /** Bob has these parts now. Something typed since then stays. */
    fun sent(part: Map<String,String?>, now: Int) = copy(
        store = store.filterKeys { it !in part } + part.mapNotNull { (k,v) -> v?.let { k to it } },
        mine = mine.filterNot { (k,v) -> k in part && part[k] == v },
        tried = tried - part.keys,
        // More than one step further: another device was in between, so look again before the next change.
        rev = if (now <= rev+1) now else -1)
    /** What only this phone has in the parts that were changed on both sides, and what only the other one has. */
    fun sides(): Pair<String,String> {
        val here = clash.map { it to mine[it] }
        val there = clash.map { it to store[it] }
        fun List<Pair<String,String?>>.without(other: List<Pair<String,String?>>): String {
            val known = other.flatMap { words(it.second) }.toSet()
            val left = flatMap { words(it.second) }.filter { it !in known }.distinct()
            return when {
                left.isNotEmpty() -> left.joinToString(", ").let { if (it.length > 160) it.take(160).trimEnd() + "…" else it }
                all { it.second == null } -> "Removed"
                else -> "Nothing more"
            }
        }
        return here.without(there) to there.without(here)
    }
    fun choose(own: Boolean) = if (own) copy(clash = emptySet()) else copy(mine = mine - clash,clash = emptySet())
}

/** What a person would read in one part of a page. Pages often keep a list there, in the way of a program. */
internal fun words(part: String?): List<String> {
    fun JsonElement.read(): List<String> = when (this) {
        is JsonArray -> flatMap { it.read() }
        is JsonObject -> filterKeys { it != "id" }.values.flatMap { it.read() }
        is JsonPrimitive -> listOfNotNull(content.takeIf { isString && !Regex("""\d{4}-\d\d-\d\dT.*""").matches(it) })
    }
    if (part == null) return emptyList()
    val list = runCatching { Json.parseToJsonElement(part) }.getOrNull()?.takeIf { it !is JsonPrimitive }
    return (list?.read() ?: part.lines()).map { it.trim() }.filter { it.isNotEmpty() }
}
internal fun RowData.texts(key: String) = obj(key).mapNotNull { (k,v) -> v.string()?.let { k to it } }.toMap()
private fun change(part: Map<String,String?>) = row("saved" to row(
    "set" to JsonObject(part.mapNotNull { (k,v) -> v?.let { k to JsonPrimitive(it) } }.toMap()),
    "remove" to strings(part.filterValues { it == null }.keys.toList())))

/** A page as it is opened: its text, and what was typed in it, or null where nothing is kept. */
internal class Opened(val html: ByteArray, val sha: String, val typed: Map<String,String>?)

/** Keeps the pages' typed text on this phone and brings it to Bob, key by key. */
internal class TypedPages(private val work: WorkStore, private val link: WorkLink?) {
    private val pages = mutableStateMapOf<String,Typed>()
    /** What Bob said when he did not take it. */
    val notes = mutableStateMapOf<String,String>()
    private val timers = mutableMapOf<String,Job>()
    private val writes = mutableMapOf<String,Job>()
    private val sending = Mutex()
    private val scope get() = work.scope
    private val role get() = link?.role == "approve"
    val keeps get() = role

    init {
        if (link != null) scope.launch {
            for (name in link.names("typed:")) read(name)?.let { if (it.id !in pages) { pages[it.id] = it; flush(it.id) } }
        }
    }
    operator fun get(id: String) = pages[id]
    fun trouble(id: String) = if (pages[id]?.gone == true) "This app was deleted. Your text is still on this device." else notes[id]
    /** Apps that were deleted while something typed in them was still only here. */
    val deleted get() = pages.values.filter { it.gone }.sortedBy { it.name }
    fun drop(id: String) { scope.launch { forget(id) } }
    /** The list of apps came anew. One that was deleted may be in it again. */
    fun listed(apps: List<RowData>) {
        val gone = deleted.map { it.id }.toSet()
        if (gone.isNotEmpty()) apps.map { it.str("id") }.filter { it in gone }.forEach(::flush)
    }
    fun clash(id: String) = pages[id]?.clash?.isNotEmpty() == true

    private suspend fun read(name: String) = runCatching {
        link?.read(name)?.let { BobInfo.json.decodeFromJsonElement<Typed>(it) }
    }.getOrNull()
    private fun file(kind: String, id: String) = kind + ":" + MessageDigest.getInstance("SHA-256")
        .digest(id.toByteArray()).take(16).joinToString("") { "%02x".format(it) }

    private fun put(page: Typed) {
        pages[page.id] = page
        val before = writes[page.id]
        // One write after the other, and only the newest of those that wait.
        writes[page.id] = scope.launch {
            before?.join()
            val now = pages[page.id] ?: return@launch
            if (now !== page) return@launch
            try { link?.save(file("typed",page.id),BobInfo.json.encodeToJsonElement(Typed.serializer(),now).jsonObject) }
            catch (e: Exception) { ensureActive(); work.message = "Could not keep what you typed on this phone." }
        }
    }

    suspend fun open(app: RowData): Opened {
        val id = app.str("id")
        pages[id] ?: read(file("typed",id))?.let { pages[id] = it }
        var why: Exception = GatewayError(0,"offline","This page is not on this phone yet. It opens when Bob is connected.",empty)
        val answer = try {
            // Not while something is on its way: the answer could be older than what is here.
            if (link?.online == false) null else sending.withLock { preview(id).also { got ->
                val saved = got["saved"] as? RowData
                if (role && saved != null) put((pages[id] ?: Typed(id)).copy(name = app.str("name"),at = System.currentTimeMillis())
                    .meet(saved.num("rev"),saved.texts("store")).copy(gone = false))
            } }
        } catch (e: Exception) {
            currentCoroutineContext().ensureActive()
            // What waits for an app that was deleted can still be seen.
            if (e is GatewayError && e.status == 404 && pages[id]?.mine?.isNotEmpty() == true) lost(id)
            else if (e is GatewayError && e.status in 400..499) throw e
            why = e
            null
        }
        if (answer != null) {
            check(!answer.flag("truncated") && answer.str("bytes_b64").isNotBlank())
            val html = decode(answer)
            val sha = answer.obj("provenance").str("sha256",answer.str("sha256"))
            val saved = answer["saved"] as? RowData ?: return Opened(html,sha,null)
            // A phone that may only look keeps nothing, not even here.
            val typed = if (role) show(id) else null
            if (typed != null && answer.str("bytes_b64").length <= 2_000_000) scope.launch {
                runCatching { link?.save(file("page",id),row("sha256" to sha,"bytes_b64" to answer["bytes_b64"])) }
                pages.values.filter { it.mine.isEmpty() && it.id != id }.sortedByDescending { it.at }.drop(11).forEach { forget(it.id) }
            }
            flush(id)
            return Opened(html,sha,typed ?: saved.texts("store"))
        }
        val kept = runCatching { link?.read(file("page",id)) }.getOrNull()
        if (kept == null || !role) throw why
        val html = decode(kept)
        return Opened(html,kept.str("sha256"),show(id) ?: throw why)
    }
    /** Everything the page is about to show. */
    private fun show(id: String): Map<String,String>? {
        put((pages[id] ?: return null).fresh())
        return pages[id]?.shown
    }
    private suspend fun preview(id: String) =
        work.request("/api/builder/preview","POST",row("contract_version" to 2,"library_id" to id))
    private suspend fun decode(answer: RowData) =
        withContext(Dispatchers.Default) { java.util.Base64.getDecoder().decode(answer.str("bytes_b64")) }

    fun changed(id: String, set: Map<String,String>, remove: Collection<String>) {
        if (!role) return
        val page = (pages[id] ?: return).change(set,remove)
        val all = page.shown
        if (all.size > KEYS || all.entries.sumOf { it.key.toByteArray().size + it.value.toByteArray().size } > ROOM) return
        put(page)
        wait(id,300)
    }
    /** The page closes, or Bob is there again. */
    fun flush(id: String) {
        timers.remove(id)?.cancel()
        if (pages[id]?.waiting?.isNotEmpty() == true) scope.launch { send(id) }
    }
    fun flushAll() = pages.keys.toList().forEach(::flush)
    fun choose(id: String, own: Boolean) {
        put((pages[id] ?: return).choose(own))
        flush(id)
    }

    private suspend fun send(id: String) { sending.withLock { give(id) } }
    private suspend fun give(id: String) {
        val path = "/library/${pathId(id)}"
        suspend fun tell(part: Map<String,String?>) = work.request(path,"PATCH",change(part)).obj("saved").num("rev",-1)
        try {
            repeat(5) {
                val page = pages[id] ?: return
                val part = page.waiting
                if (part.isEmpty() || !role || link?.online == false) return
                // An empty change only asks where Bob is. If another device was here since, compare first.
                val there = tell(emptyMap())
                pages[id]?.let { if (it.gone) put(it.copy(gone = false)) }
                if (there != page.rev) {
                    val saved = preview(id)["saved"] as? RowData ?: return
                    val met = (pages[id] ?: return).meet(saved.num("rev"),saved.texts("store"))
                    put(met)
                    if (met.clash.isNotEmpty() && work.preview?.str("id") != id)
                        work.message = "“${met.name}” was changed here and on another device. Open it to choose."
                } else {
                    put((pages[id] ?: return).copy(tried = part))
                    val rev = tell(part)
                    put((pages[id] ?: return).sent(part,rev))
                    notes.remove(id)
                }
            }
        } catch (e: GatewayError) {
            if (e.status == 404) lost(id)
            else if (e.status in 400..499) notes[id] = e.detail.ifBlank { "Bob did not keep what you typed." }
            else wait(id,30_000)
        } catch (e: Exception) { currentCoroutineContext().ensureActive(); wait(id,30_000) }
    }
    /** The app was deleted, perhaps only until somebody takes that back. What was typed waits here. */
    private fun lost(id: String) {
        val page = pages[id]?.takeIf { !it.gone } ?: return
        put(page.copy(gone = true))
        if (work.preview?.str("id") != id)
            work.message = "“${page.name}” was deleted. What you typed is still on this device, and Bob gets it if the app comes back."
    }
    /** Only the waiting can be cut short, never the sending. */
    private fun wait(id: String, time: Long) {
        timers[id]?.cancel()
        timers[id] = scope.launch { delay(time); timers.remove(id); scope.launch { send(id) } }
    }
    private suspend fun forget(id: String) {
        pages.remove(id)
        runCatching { for (kind in listOf("typed","page")) link?.remove(file(kind,id)) }
    }
}
