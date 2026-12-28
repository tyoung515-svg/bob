package app.bob.companion.look

import kotlinx.serialization.json.*

val empty = JsonObject(emptyMap())
fun JsonObject.obj(key: String) = this[key] as? JsonObject ?: empty
fun JsonElement?.string() = (this as? JsonPrimitive)?.takeIf { it.isString }?.content
fun JsonObject.str(key: String, default: String = "") = this[key].string() ?: default
fun JsonObject.num(key: String, default: Int = 0) = (this[key] as? JsonPrimitive)?.intOrNull ?: default
fun JsonObject.flag(key: String) = this[key] == JsonPrimitive(true)
fun JsonObject.array(key: String) = this[key] as? JsonArray ?: JsonArray(emptyList())
fun JsonObject.items(key: String) = array(key).filterIsInstance<JsonObject>()
fun JsonObject.ids(key: String) = array(key).mapNotNull { it.string() }
fun strings(ids: List<String>) = JsonArray(ids.map(::JsonPrimitive))
fun field(key: String, value: JsonElement) = JsonObject(mapOf(key to value))

// RFC 7396. Keep the original primitive tokens and the complete, untyped document.
fun merge(base: JsonObject, patch: JsonObject): JsonObject {
    val out = base.toMutableMap()
    for ((k, v) in patch) when (v) {
        JsonNull -> out.remove(k)
        is JsonObject -> out[k] = merge(base.obj(k), v)
        else -> out[k] = v
    }
    return JsonObject(out)
}

fun tidy(doc: JsonObject): JsonObject = buildJsonObject {
    doc.forEach { (k, v) ->
        val value = if (v is JsonObject) tidy(v) else v
        if (value != JsonNull && value != empty) put(k, value)
    }
}

private fun leaves(doc: JsonObject, path: List<String> = emptyList()): List<List<String>> =
    doc.flatMap { (key, v) ->
        if (v is JsonObject && v.isNotEmpty()) leaves(v, path + key) else listOf(path + key)
    }

private fun JsonObject.at(path: List<String>): JsonElement? =
    path.fold<String, JsonElement?>(this) { obj, k -> (obj as? JsonObject)?.get(k) }

fun save(current: JsonObject, base: JsonObject, patch: JsonObject): JsonObject {
    for (path in leaves(patch)) {
        val now = current.at(path)
        if (now != base.at(path) && now != patch.at(path)) {
            return field("conflict", JsonPrimitive(path.joinToString(".")))
        }
    }
    return field("patch", tidy(merge(current, patch)))
}

fun undo(current: JsonObject, before: JsonObject, after: JsonObject): JsonObject {
    var out = current
    for (path in (leaves(before) + leaves(after)).distinct()) {
        val old = before.at(path)
        val new = after.at(path)
        if (new == old || old is JsonObject || new is JsonObject || current.at(path) != new) continue
        var patch: JsonElement = old ?: JsonNull
        for (key in path.asReversed()) patch = field(key, patch)
        out = merge(out, patch.jsonObject)
    }
    return tidy(out)
}

private val hex = Regex("#[0-9a-fA-F]{6}")
private val clock = Regex("([01]\\d|2[0-3]):[0-5]\\d")
private val keyName = Regex("""[A-Za-z0-9]|F[1-9]|F1[0-2]|Space|Enter|Escape|Tab|Up|Down|Left|Right|[,./;'\[\]\\`=-]""")
private fun validKey(value: String): Boolean {
    if (value.isEmpty()) return true
    val parts = value.split('+')
    val mods = parts.dropLast(1)
    return value != "Ctrl+Alt+0" && keyName.matches(parts.last()) &&
        mods.all { it in listOf("Ctrl","Alt","Shift","Meta") } &&
        (mods.any { it != "Shift" } || parts.last().matches(Regex("F[0-9]+")))
}

private fun check(rule: JsonArray, value: JsonElement): JsonElement? {
    val text = value.string()
    fun limit(index: Int) = rule[index].jsonPrimitive.int
    val ok = when (rule.first().string()) {
        "enum" -> text != null && value in rule.drop(1)
        "bool" -> value == JsonPrimitive(true) || value == JsonPrimitive(false)
        "int" -> {
            val n = (value as? JsonPrimitive)?.takeUnless { it.isString }?.doubleOrNull ?: return null
            if (n % 1.0 != 0.0) return null
            return JsonPrimitive(n.toInt().coerceIn(limit(1), limit(2)))
        }
        "color" -> return text?.takeIf(hex::matches)?.let { JsonPrimitive(it.lowercase()) }
        "text" -> text != null && text.codePointCount(0, text.length) <= limit(1)
        "time" -> text != null && clock.matches(text)
        "key" -> text != null && validKey(text)
        "ids" -> value is JsonArray && value.all { item ->
            item.string()?.let { it.codePointCount(0, it.length) in 1..80 } == true
        }
        "tiles", "actions", "pages" -> value is JsonArray && value.all {
            it is JsonObject && it.str("id").isNotEmpty()
        }
        else -> false
    }
    return value.takeIf { ok }
}

fun order(ids: List<String>, setting: JsonObject): List<String> {
    val placed = setting.ids("order").filter { it in ids || it.isCustom() }
    return (placed + ids).distinct() - setting.ids("hidden").toSet()
}

private fun String.isCustom() = startsWith("action:") || startsWith("page:")

data class Tabs(val bar: List<String>, val more: List<String>, val start: String) {
    val badge get() = if ("needs" in bar) "needs" else "more"
}
data class Box(val shown: List<String>, val behind: List<String>)
data class Step(val size: Double, val line: Double, val label: Double, val map: Double)
data class TextSizes(val steps: Map<String, Step>, val large: Boolean)
data class Messages(val you: String, val agent: String, val lines: Boolean)

// 200L: the product does not fit an Int.
private fun ratio(n: Int, d: Int) = (n * 200L + d) / (2 * d) / 100.0
private fun only(ids: List<String>, list: List<String>) = list.distinct().filter { it in ids }.ifEmpty { ids }
fun shown(items: List<JsonObject>) = items.filter { !it.flag("hidden") }

// layers: recommended, the person, this device. Each holds only keys that have a rule.
data class Look(val doc: JsonObject, val mine: JsonObject, val problems: List<String>, val catalog: JsonObject,
    val layers: List<JsonObject>) {
    // This device beats the person, the person beats us, and within each the width beats the shared value.
    fun forWidth(width: String, group: String) = layers.fold(empty) { out, layer ->
        merge(merge(out, layer.obj(group)), layer.obj(width).obj(group))
    }
    fun word(id: String, width: String = "wide"): String {
        for (words in listOf(forWidth(width, "words"), if (width == "narrow") catalog.obj("narrow_words") else empty, catalog.obj("words")))
            words.str(id).let { if (it.isNotBlank()) return it }
        return if (id.startsWith("dock.")) word("composer.placeholder", width) else ""
    }
    // system: the phone's own text size in percent. size and line are sp, label and map are dp.
    fun text(width: String, system: Int = 100): TextSizes {
        val type = forWidth(width, "type")
        val own = type.num("size")
        val total = (own * system + 50) / 100
        return TextSizes(catalog.obj("text_lines").obj(width).mapValues { (step, line) ->
            val px = type.obj("steps").num(step)
            val (n, d) = line.jsonArray.map { it.jsonPrimitive.int }
            Step(ratio(px * own, 100), maxOf(ratio(px * n * type.num("line") * own, d * 15000), ratio(px * own * 12, 1000)),
                ratio(px * minOf(total, 130), 100), ratio(px * minOf(total, 150), 100))
        }, total >= 130)
    }
    private val made get() = (shown(doc.items("pages")).map { "page:" + it.str("id") } +
        shown(doc.items("actions")).map { "action:" + it.str("id") }).toSet()

    // offers: what this app can fill right now, by operation name. Null means everything.
    fun tabs(width: String, offers: Collection<String>? = null): Tabs {
        val places = catalog.items("tabs").filter { width in it.ids("scope") }
        val ids = places.map { it.str("id") }
        val here = places.filter { offers == null || offers.containsAll(it.ids("data")) }.map { it.str("id") }
        val custom = made
        fun show(line: List<String>) = line.filter { it in here || it in custom }
        fun ordered(line: List<String>) = order(ids, field("order", strings(line)))
        val setting = merge(doc.obj("tabs"), doc.obj(width).obj("tabs"))
        val placed = mine.obj(width).obj("tabs")
        val shared = if (width == "wide") empty else mine.obj("tabs")
        var wanted = setting.ids("order")
        val first = shared.ids("order")
        if (first.isNotEmpty() && "order" !in placed) wanted = wanted.sortedBy { if (it in first) first.indexOf(it) else first.size }
        val line: List<String>
        var bar: List<String>
        var more: List<String>
        if (width == "wide") {
            line = ordered(wanted)
            bar = show(order(ids, setting))
            more = here - bar.toSet()
            if (more.isNotEmpty() || bar.isEmpty()) bar = bar + "more"
        } else {
            line = ordered(wanted).filter { it in wanted }
            val phone = doc.obj("narrow").obj("tabs")
            val hidden = if ("hidden" in phone) phone.ids("hidden") else if ("order" in placed) emptyList() else doc.obj("tabs").ids("hidden")
            bar = (show(line) - hidden.toSet()).take(5)
            val menu = doc.obj("narrow").obj("more")
            val rest = show(ordered(menu.ids("order") + line + doc.obj("tabs").ids("order")))
            more = rest - bar.toSet()
            if (bar.isEmpty() || more.isNotEmpty() && menu.str("place") == "tab") {
                bar = bar.take(4) + "more"
                more = rest - bar.toSet()
            }
        }
        val screens = bar.filter { !it.startsWith("action:") }
        var start = setting.str("start")
        if ("start" !in placed && shared.str("start") in screens) start = shared.str("start")
        if (start !in bar && !((width == "wide" || "start" in placed) && start in more)) {
            val after = if (start in line) line.drop(line.indexOf(start)) + line else if (width == "narrow") listOf("agents") else emptyList()
            start = (after + screens).firstOrNull { it in screens } ?: "needs"
        }
        return Tabs(bar, more, start)
    }
    fun box(width: String): Box {
        val shared = doc.obj("composer")
        val phone = doc.obj("narrow").obj("composer")
        val ids = catalog.ids("composer")
        var placed = shared.ids("order")
        var hidden = shared.ids("hidden")
        if (width == "narrow") {
            val kept = if ("hidden" in mine.obj("narrow").obj("composer")) emptyList() else placed
            hidden = hidden + (phone.ids("hidden") - kept.toSet())
            placed = phone.ids("order").ifEmpty { placed }
        }
        val every = order(ids, field("order", strings(placed))).filter { it in ids || it in made }
        return Box(every.filter { it !in hidden }, every.filter { it in hidden })
    }
    fun dock(tab: String, agents: Collection<String>? = null): String? {
        val dock = doc.obj("narrow").obj("dock")
        val id = dock.obj("agents").str(tab).trim()
        return if (!dock.flag("show") || id.isEmpty()) null else if (agents == null || id in agents) id else "assistant"
    }
    fun stages() = catalog.ids("board").let { only(it, order(it, doc.obj("board").obj("columns"))) }
    fun tools() = only(catalog.ids("markup"), doc.obj("markup").ids("tools"))
    fun messages(): Messages {
        val style = doc.obj("shape").str("bubbles")
        val chose = mine.obj("shape").str("bubbles")
        val replies = mine.obj("thread").str("replies").ifEmpty {
            if (chose.isEmpty()) doc.obj("thread").str("replies") else if (chose == "bubble") "bubble" else "plain"
        }
        return Messages(if (style == "bubble") "bubble" else "plain", replies, style == "lines")
    }
    fun agentColor(id: String): String {
        val key = id.ifEmpty { "assistant" }
        doc.obj("agents").obj(key).str("color").let { if (it.isNotEmpty()) return it }
        val ours = catalog.ids("agent_colors")
        return ours[key.codePoints().toArray().fold(7) { n, c -> (n * 31 + c) % 360 } % ours.size]
    }
    // The icon id or the letters; the other one is empty.
    fun agentMark(id: String, name: String): Pair<String, String> {
        val agent = doc.obj("agents").obj(id.ifEmpty { "assistant" })
        agent.str("icon").let { if (it in catalog.ids("icons")) return it to "" }
        val text = agent.str("letters").trim().ifEmpty { initials(agent.str("name").ifEmpty { name }) }
        return "" to if (doc.obj("shape").str("disc") == "one") text.take(1) else text
    }
}
private fun initials(name: String): String {
    val words = name.map { if (it.isLetterOrDigit()) it else ' ' }.joinToString("").split(' ').filter { it.isNotEmpty() }
    return (if (words.isEmpty()) "?" else if (words.size == 1) words[0].take(2) else words[0].take(1) + words[1].take(1)).uppercase()
}

class LookEngine(val recommended: JsonObject, val catalog: JsonObject) {
    private val rules = catalog.obj("rules")
    private val patterns = rules.filterKeys { '*' in it }.mapKeys { it.key.split('.') }

    private val paths = rules.keys.map { it.split('.') }
    private fun isGroup(path: String): Boolean {
        val parts = path.split('.')
        return paths.any { rule ->
            rule.size > parts.size && parts.indices.all { rule[it] == "*" || rule[it] == parts[it] }
        }
    }

    private fun rule(path: String): JsonArray? {
        (rules[path] as? JsonArray)?.let { return it }
        val keys = path.split('.')
        return patterns.entries.firstOrNull { (pattern, _) ->
            pattern.size == keys.size && keys.indices.all { pattern[it] == "*" || pattern[it] == keys[it] }
        }?.value as? JsonArray
    }

    private fun clean(input: JsonObject, problems: MutableList<String>, prefix: String): JsonObject {
        fun visit(path: String, v: JsonElement): JsonElement? {
            val rule = rule(path)
            if (rule != null) check(rule, v)?.let { return it }
            else if (v is JsonObject) return buildJsonObject {
                for ((k, child) in v) {
                    if (path.isEmpty() && k == "devices") continue
                    visit(if (path.isEmpty()) k else "$path.$k", child)?.let { put(k, it) }
                }
            } else if (!isGroup(path)) {
                return v.takeUnless { it == JsonNull }
            }
            problems += prefix + path
            return null
        }
        return visit("", input)!!.jsonObject
    }

    private fun known(doc: JsonObject, path: String = ""): JsonObject = JsonObject(buildMap {
        for ((k, v) in doc) {
            val at = if (path.isEmpty()) k else "$path.$k"
            val kept = if (rule(at) != null) v else if (v is JsonObject) known(v, at) else empty
            if (kept != empty) put(k, kept)
        }
    })

    fun resolve(patch: JsonObject, device: String = ""): Look {
        val bad = mutableListOf<String>()
        val person = clean(patch, bad, "")
        val local = clean(patch.obj("devices").obj(device).obj("look"), bad, "devices.$device.look.")
        val mine = merge(person, local)
        return Look(merge(recommended, mine), mine, bad.sorted(), catalog, listOf(recommended, known(person), known(local)))
    }
}
