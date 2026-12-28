package app.bob.companion

import app.bob.companion.look.*
import java.io.File
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test

class LookTest {
    private fun read(file: String) = Json.parseToJsonElement(File("src/main/assets/look/$file.json").readText()).jsonObject
    private val engine = LookEngine(read("recommended"), read("catalog"))
    private val fixtures = read("fixtures")

    private val widths = listOf("wide","narrow")
    private val modes = listOf("dark","light")
    private fun look(f: JsonObject) = engine.resolve(f.obj("patch"), f.str("device"))
    private fun tabs(f: JsonObject) = Tabs(f.ids("bar"), f.ids("more"), f.str("start"))
    private fun JsonObject.list(key: String) = if (key in this) ids(key) else null
    private fun each(section: String, check: (JsonObject, Look, String) -> Unit) {
        assertTrue(section, fixtures.items(section).isNotEmpty())
        fixtures.items(section).forEach { check(it, look(it), section + ": " + it.str("name")) }
    }

    @Test fun everyResolution() = each("resolve") { f, look, name ->
        assertEquals(name, f["look"], look.doc)
        assertEquals(name, f["problems"], strings(look.problems))
        for (mode in modes) {
            val colors = look.colors(mode)
            assertEquals(name, f.obj("colors")[mode], JsonObject(colors.mapValues { JsonPrimitive(it.value) }))
            assertEquals(name, f.obj("low_contrast")[mode], strings(warnings(colors)))
        }
        for (width in widths) assertEquals(name, tabs(f.obj("tabs").obj(width)), look.tabs(width))
    }

    @Test fun tabsWithAndWithoutData() = each("bars") { f, look, name ->
        for (width in widths) assertEquals(name, tabs(f.obj(width)), look.tabs(width, f.list("offers")))
    }

    @Test fun textSizesAndCorners() = each("text") { f, look, name ->
        val width = f.str("width")
        val steps = f.obj("steps").mapValues { (_, step) ->
            val (size, line, label, map) = listOf("size","line","label","map").map { step.jsonObject.getValue(it).jsonPrimitive.double }
            Step(size, line, label, map)
        }
        assertEquals(name, TextSizes(steps, f.flag("large")), look.text(width, f.num("system")))
        assertEquals(name, f.num("radius"), look.forWidth(width, "shape").num("radius"))
    }

    @Test fun agentDiscs() = each("agents") { f, look, name ->
        val color = look.agentColor(f.str("id"))
        assertEquals(name, f.str("color"), color)
        assertEquals(name, f.obj("mark").let { it.str("icon") to it.str("letters") }, look.agentMark(f.str("id"), f.str("called")))
        for (mode in modes) assertEquals(name, f.obj(mode).let { Shades(it.str("disc"), it.str("letters"), it.str("bar")) },
            agentShades(color, look.colors(mode)))
    }

    @Test fun wordsPerWidth() = each("words") { f, look, name ->
        for (width in widths) assertEquals(name, f.ids(width), f.ids("ids").map { look.word(it, width) })
    }

    @Test fun messagesBoxAndLists() = each("screens") { f, look, name ->
        assertEquals(name, f.obj("messages").let { Messages(it.str("you"), it.str("agent"), it.flag("lines")) }, look.messages())
        for (width in widths) assertEquals(name, f.obj("box").obj(width).let { Box(it.ids("shown"), it.ids("behind")) }, look.box(width))
        for ((tab, agent) in f.obj("dock")) assertEquals("$name $tab", agent.string(), look.dock(tab, f.list("agents")))
        assertEquals(name, f.ids("stages"), look.stages())
        assertEquals(name, f.ids("tools"), look.tools())
        val tiles = mapOf("home" to look.doc.obj("home").items("tiles")) +
            shown(look.doc.items("pages")).associate { "page:" + it.str("id") to it.items("tiles") }
        assertEquals(name, f["tiles"], JsonObject(tiles.mapValues { (_, items) -> strings(shown(items).map { it.str("id") }) }))
    }

    @Test fun colorMath() {
        fixtures.array("mix").forEach { item ->
            val (a,b,p,expected) = item.jsonArray
            assertEquals(expected.string(), mix(a.string()!!, b.string()!!, p.jsonPrimitive.int))
        }
        fixtures.array("ink_for").forEach { item ->
            val (fill, expected) = item.jsonArray
            assertEquals(expected.string(), inkFor(fill.string()!!))
        }
        fixtures.array("until").forEach { item ->
            val f = item.jsonArray
            assertEquals(f[5].string(), until(f[0].string()!!, f[1].string()!!, f[2].jsonArray.map { it.string()!! },
                f[3].jsonPrimitive.double, f[4].jsonPrimitive.int))
        }
    }

    @Test fun savesAndUndo() {
        for (f in fixtures.items("save"))
            assertEquals(f.str("name"), f["result"], save(f.obj("current"), f.obj("at_base"), f.obj("patch")))
        for (f in fixtures.items("undo"))
            assertEquals(f.str("name"), f["result"], undo(f.obj("current"), f.obj("before"), f.obj("after")))
    }

    @Test fun evenWithAllTabsHiddenTheCountAndSettingsRemainReachable() {
        val ids = engine.catalog.items("tabs").map { it.str("id") }
        val hidden = field("hidden", strings(ids))
        val look = engine.resolve(merge(field("tabs", hidden),
            field("narrow", field("tabs", field("order", strings(emptyList()))))))
        for (width in listOf("wide","narrow")) {
            val tabs = look.tabs(width)
            assertEquals("more", tabs.badge)
            assertEquals(listOf("more"), tabs.bar)
            assertTrue(tabs.more.containsAll(listOf("settings","needs")))
        }
    }

    @Test fun unknownDataSurvivesAnEdit() {
        val original = Json.parseToJsonElement("""{"future":{"decimal":2.50,"array":[null,5]},"type":{"size":"120"}}""").jsonObject
        assertEquals(listOf("type.size"), engine.resolve(original).problems)
        val edited = save(original, original, field("theme", JsonPrimitive("light"))).obj("patch")
        assertEquals(original["future"].toString(), edited["future"].toString())
        assertEquals(original["type"], edited["type"])
    }

    @Test fun badPaletteGroupStillDrawsWithTheOtherSettings() {
        val patch = Json.parseToJsonElement("""{"colors":{"dark":3},"motion":"off"}""").jsonObject
        val look = engine.resolve(patch)
        assertEquals(listOf("colors.dark"),look.problems)
        assertEquals("off",look.doc.str("motion"))
        assertEquals(engine.resolve(empty).colors("dark"),look.colors("dark"))
    }
}
