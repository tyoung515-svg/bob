package app.bob.companion

import app.bob.companion.look.*
import kotlin.math.abs

internal const val RailWidth = 84

// Use the space inside system insets, in layout dp. The divider is inside the list.
internal fun listWidth(available: Float, requested: Int): Float =
    minOf(maxOf(requested,320).toFloat(),(available - RailWidth - 400).coerceAtLeast(0f))

internal fun windowClass(width: Int, smallest: Int, scale: Int) = when {
    width < 600 -> "narrow"
    width < 840 || smallest < 600 || width * 100 / scale < RailWidth + 240 + 400 -> "mid"
    else -> "wide"
}

internal fun horizontal(dx: Float, dy: Float, slop: Float) = abs(dx) > slop && abs(dx) > 1.5f * abs(dy)

// Travel is physical (positive to the right), velocity in dp/s.
internal fun showChats(start: Boolean, dx: Float, distance: Float, speed: Float, right: Boolean): Boolean {
    val direction = if (right) -1 else 1
    if (abs(speed) >= 600f) return speed * direction > 0
    return (if (start) distance else 0f) + dx * direction >= distance / 2
}

internal fun tabFor(route: String, previous: String, tabs: Tabs): String {
    val page = when {
        route == "thread" -> "agents"
        route.startsWith("project:") -> if (previous == "library") "library" else "board"
        else -> route
    }
    return if (page in tabs.more) "more" else page
}

internal fun pageAfterEdit(route: String, chat: String, edited: String) =
    if (route == "agents" && chat.isNotBlank() && edited == chat) "thread" else route

// Both navigation surfaces use phone overrides. Keep the shared look engine and PC fixtures intact.
internal fun Look.androidTabs(offered: Collection<String>): Tabs {
    val screens = mapOf("agents" to "", "needs" to "", "settings" to "", "running" to "",
        "tasks" to "today","board" to "projects.board","library" to "library.list","projects" to "projects.list")
    val extras = shown(doc.items("pages")).map { "page:" + it.str("id") } +
        shown(doc.items("actions")).map { "action:" + it.str("id") }
    val available = screens.filterValues { it.isEmpty() || it in offered }.keys.filter {
        when (it) {
            "projects" -> "projects.board" in offered && "projects" in doc.obj("narrow").obj("tabs").ids("order")
            "board" -> "projects.list" in offered && "tasks.list" in offered
            else -> true
        }
    } + extras
    val configured = tabs("narrow",offered)
    val main = configured.bar.filter { it in available || it == "more" }.ifEmpty { listOf("more") }
    val more = (configured.more + extras).distinct().filter { it in available && it !in main }
    return Tabs(main,more,configured.start.takeIf { it in available } ?: "agents")
}

internal fun Tabs.page(route: String, offered: Collection<String>): String = when {
    route.isEmpty() -> start
    route.startsWith("project:") -> if ("projects.get" in offered) route else start
    route in listOf("memory","projects","tasks","board","library") && route !in bar && route !in more -> start
    else -> route
}
