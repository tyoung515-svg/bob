package app.bob.companion.look

import kotlinx.serialization.json.*
import kotlin.math.pow

private fun channel(hex: String, start: Int) = hex.substring(start, start + 2).toInt(16)
fun mix(a: String, b: String, percent: Int) = listOf(1, 3, 5).joinToString("", "#") {
    ((channel(a, it) * (100 - percent) + channel(b, it) * percent + 50) / 100)
        .toString(16).padStart(2, '0')
}

fun luminance(hex: String): Double {
    fun linear(i: Int): Double {
        val v = channel(hex, i) / 255.0
        return if (v <= 0.04045) v / 12.92 else ((v + 0.055) / 1.055).pow(2.4)
    }
    return .2126 * linear(1) + .7152 * linear(3) + .0722 * linear(5)
}

private fun contrast(a: String, b: String): Double {
    val x = luminance(a) + .05
    val y = luminance(b) + .05
    return maxOf(x, y) / minOf(x, y)
}

fun inkFor(fill: String) = if (contrast("#ffffff", fill) >= contrast("#000000", fill)) "#ffffff" else "#000000"

private val fills = mapOf("action" to "actionInk", "attentionFill" to "attentionInk", "danger" to "dangerInk",
    "mark" to "markInk", "highlight" to "highlightInk", "live" to "liveInk", "fail" to "failInk")

fun until(color: String, to: String, on: List<String>, least: Double, start: Int = 0): String {
    for (grounds in listOf(on, on.take(1))) for (p in start until 105 step 5) {
        val c = mix(color, to, minOf(p, 100))
        if (grounds.all { contrast(c, it) >= least }) return c
    }
    return inkFor(on.first())
}

data class Shades(val disc: String, val letters: String, val bar: String)
fun agentShades(color: String, colors: Map<String, String>): Shades {
    val canvas = colors.getValue("canvas")
    val dark = inkFor(canvas) == "#ffffff"
    val to = if (dark) "#ffffff" else "#000000"
    val disc = if (dark) mix(color, canvas, 55) else mix(color, "#ffffff", 66)
    return Shades(disc, until(color, to, listOf(disc), 4.5, if (dark) 62 else 58), until(color, to, listOf(canvas), 4.5))
}

fun Look.colors(mode: String, wallpaper: Map<String, String> = emptyMap()): Map<String, String> {
    val explicit = mine.obj("colors").obj(mode).keys
    val c = doc.obj("colors").obj(mode).mapValues { it.value.string()!! }.toMutableMap()
    wallpaper.forEach { (k, v) -> if (k !in explicit) c[k] = v }
    fun get(key: String) = c.getValue(key)
    val moved = (explicit + wallpaper.keys).toMutableSet()
    val accent = doc.str("accent")
    if (accent.isNotEmpty()) {
        if ("action" !in explicit) c["action"] = accent
        moved += "action"
        if ("link" !in explicit) for (p in 0..100 step 5) {
            val link = mix(accent, get("ink"), p)
            c["link"] = link
            if (minOf(contrast(link, get("canvas")), contrast(link, get("raised"))) >= 4.5) break
        }
    }
    // How dark the page is, not which mode it is for.
    val dark = inkFor(get("canvas")) == "#ffffff"
    val grounds = listOf(get("canvas"), get("panel"), get("raised"))
    for (name in listOf("attention", "good", "warning", "danger") + if (accent.isEmpty()) listOf("link") else emptyList()) {
        if (name in explicit) continue
        val ours = get(name)
        c[name] = until(ours, get("ink"), grounds, 4.5)
        if (get(name) != ours) moved += name
    }
    fun worst(on: String, vararg names: String) = names.minOf { contrast(get(it), on) }
    if ("attentionTint" !in explicit && worst(get("attentionTint"), "ink", "attention") < 4.5)
        c["attentionTint"] = mix(get("canvas"), get("attention"), 10)
    for ((fill, ink) in fills) if (ink !in explicit && fill in moved) c[ink] = inkFor(get(fill))
    if ("markEdge" !in explicit) c["markEdge"] = get("markInk")
    val tints = (if (dark) listOf(35,30,25,20,15,10,5,0) else listOf(12,7,2,0)).map { mix(get("canvas"), get("action"), it) }
    fun derive(key: String, a: String, b: String, percent: Int) {
        c.putIfAbsent(key, mix(get(a), get(b), percent))
    }
    if (dark) derive("userBubble","raised","action",42) else c.putIfAbsent("userBubble", get("action"))
    c.putIfAbsent("agentBubble", get("raised"))
    c.putIfAbsent("code", get("field"))
    c.putIfAbsent("focus", get("link"))
    c.putIfAbsent("working", get("link"))
    c.putIfAbsent("handoff", get("attention"))
    c.putIfAbsent("outline", until(mix(get("line"), get("muted"), if (dark) 60 else 70), get("ink"), grounds, 3.0))
    c.putIfAbsent("faint", until(mix(get("muted"), get("canvas"), if (dark) 18 else 10), get("ink"), grounds, 4.5))
    c.putIfAbsent("suggest", until(mix(get("muted"), get("ink"), 45), get("ink"), listOf(get("panel")), 4.5))
    c.putIfAbsent("own", until(get("action"), get("ink"), listOf(get("canvas")), 5.0))
    c.putIfAbsent("scrim", if (dark) mix(get("canvas"), "#000000", 75) else get("ink"))
    c.putIfAbsent("actionTint", tints.firstOrNull { worst(it, "muted", "attention") >= 4.5 } ?: tints[0])
    derive("raisedLow","canvas","panel",50)
    derive("raisedHigh","raised","ink",8)
    derive("bright","raised","ink",6)
    derive("selected","raised","action",25)
    derive("linkTint","canvas","link",25)
    derive("dangerTint","canvas","danger",22)
    c.putIfAbsent("userBubbleInk", if (get("userBubble") == get("action")) get("actionInk") else inkFor(get("userBubble")))
    return c.toSortedMap()
}

// The colour of the buttons, when it is not the recommended one. A look can name it as its accent or among its colours.
fun Look.accent(system: String): String {
    val mode = doc.str("theme").takeIf { it in listOf("light","dark") } ?: system
    return mine.obj("colors").obj(mode).str("action").ifEmpty { doc.str("accent") }
}
// Colours that the look names itself come before its accent, so they make way for the new one.
fun Look.withAccent(hex: String): JsonObject {
    val named = JsonObject(mine.obj("colors").mapValues { (_,mode) ->
        JsonObject((mode as? JsonObject ?: empty).filterKeys { it in listOf("action","actionInk","link") }.mapValues { JsonNull })
    }.filterValues { it.isNotEmpty() })
    return JsonObject(field("accent",if (hex.isEmpty()) JsonNull else JsonPrimitive(hex)) +
        if (named.isEmpty()) empty else field("colors",named))
}

private val wordPairs = listOf(
    "ink/canvas","ink/raised","muted/canvas","link/canvas","actionInk/action","attentionInk/attentionFill","dangerInk/danger",
    "ink/panel","faint/canvas","suggest/panel","attention/canvas","good/canvas","warning/canvas","danger/canvas","ink/attentionTint","muted/actionTint",
    "userBubbleInk/userBubble","markInk/mark","highlightInk/highlight","liveInk/live","failInk/fail")
fun warnings(colors: Map<String, String>): List<String> {
    fun low(pairs: List<String>, least: Double) = pairs.filter {
        contrast(colors.getValue(it.substringBefore('/')), colors.getValue(it.substringAfter('/'))) < least
    }
    return low(wordPairs, 4.5) + low(listOf("outline/canvas","own/canvas"), 3.0)
}
