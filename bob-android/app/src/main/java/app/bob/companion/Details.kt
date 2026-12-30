package app.bob.companion

import app.bob.companion.look.*
import kotlinx.serialization.json.*
import java.time.*
import java.time.format.DateTimeFormatter

// One line of a request: what it is about, how it will be, and how it is now.
data class Detail(val label: String, val value: String, val old: String = "") {
    val text get() = listOf(label,value + if (old.isEmpty()) "" else " (was: $old)").filter { it.isNotBlank() }.joinToString(" · ")
}

private val stored = Regex("""\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)""")
private val storedLabels = setOf("Start","Minutes","Minutes before","Every","Until","Repeat")
// The other names that an older Bob has for a change. All of them are in workLabels below.
private val knownLabels = storedLabels + setOf("Change","Details","Task","Team","Workflow","Calls","Title","Name","For","Time zone",
    "Notes","Project","Chat","Done","Due","Before","Position","Type","Status","Summary","Icon")

private fun String.detail(): Detail {
    val value = substringAfter(" · ")
    val split = if (value.endsWith(")")) value.lastIndexOf(" (was: ") else -1
    return if (split < 0) Detail(substringBefore(" · ",""),value)
        else Detail(substringBefore(" · ",""),value.take(split),value.substring(split + 7,value.length - 1))
}

private fun String.readable(zone: ZoneId, clock: DateTimeFormatter) = stored.replace(this) {
    runCatching { it.value.dayAndTime(zone,clock) }.getOrDefault(it.value)
}
private fun String.dayAndTime(zone: ZoneId, clock: DateTimeFormatter) = localDay(zone).longDay() +
    if (length == 10) "" else ", " + moment().atZone(zone).format(clock)
// Bob writes 16:00, or 4:00 PM where the look says so. A card has the same clock as the rest of the phone.
private val times = Regex("""(?<![\d:+-])(\d{1,2}):(\d\d)(?: ([AP])M)?(?![\d:])""")
private fun String.onThisClock(clock: DateTimeFormatter) = times.replace(this) { found ->
    val (hour,minute,half) = found.destructured
    val h = if (half.isEmpty()) hour.toInt() else hour.toInt() % 12 + if (half == "P") 12 else 0
    runCatching { LocalTime.of(h,minute.toInt()).format(clock) }.getOrDefault(found.value)
}
private val timeLabels = listOf("When","Due","Reminder","Time zone")
private fun Detail.onThisClock(clock: DateTimeFormatter) = when (label) {
    in timeLabels -> copy(value = value.onThisClock(clock),old = old.onThisClock(clock))
    // Several changes in one line, each with its own label.
    "Details" -> copy(value = value.split(" · ").joinToString(" · ") { if (it.substringBefore(": ") in timeLabels) it.onThisClock(clock) else it })
    else -> this
}
private fun LocalDate.longDay() = format(DateTimeFormatter.ofPattern("EEEE d MMMM"))

// Bob says what changes in words. A Bob that is not updated yet sends the stored values: they get their words here.
// The card may leave something out. "Whole" is every line, for the page where the request is read before it is approved.
fun Waiting.details(zone: ZoneId, pattern: String, whole: Boolean = false): List<Detail> {
    val clock = DateTimeFormatter.ofPattern(pattern)
    if (whole) written().takeIf { it.isNotEmpty() }?.let { rows -> return rows.map { it.onThisClock(clock) } }
    val lines = facts.map { it.detail() }
    if (lines.none { it.label in storedLabels || stored.containsMatchIn(it.value + it.old) || it.label == "Details" && " (was: " in it.text })
        return lines.map { it.onThisClock(clock) }
    return source.obj("data").obj("details").workDetails(zone,clock,lines).ifEmpty {
        lines.map { it.copy(value = it.value.readable(zone,clock),old = it.old.readable(zone,clock)) }
    }
}

// The whole request as Bob wrote it out: a label and its words, line by line.
fun Waiting.written(): List<Detail> {
    val data = source.obj("data")
    val details = data.obj("details")
    if (data.str("action_type",data.str("summary")) !in setOf("work_change","look_change") || details.values.any { it.string() == null }) return emptyList()
    return details.map { (label, value) -> Detail(label,value.string().orEmpty()) }
}

private val workLabels = listOf("start" to "When","due" to "Due","agent.task" to "Task","agent.team" to "Team","agent.workflow" to "Workflow",
    "agent.max_calls" to "Limit","title" to "Title","name" to "Name","minutes" to "Length",
    "repeat" to "Repeats","until" to "Until","remind" to "Reminder","who" to "For","zone" to "Time zone","done" to "Done","place" to "Place",
    "before_id" to "Place","project_id" to "Project","conversation_id" to "Chat","kind" to "Type","status" to "Status",
    "summary" to "About","icon" to "Icon","notes" to "Notes")

// Every change gets a line. One that has no words here keeps the line that Bob wrote for it.
private fun RowData.workDetails(zone: ZoneId, clock: DateTimeFormatter, lines: List<Detail>): List<Detail> {
    val changes = obj("changes")
    if (changes.isEmpty()) return emptyList()
    val creating = str("action") == "create"
    fun side(key: String, i: Int) = changes.array(key).getOrNull(i).takeIf { it != JsonNull }
    fun plain(key: String, i: Int) = (side(key,i) as? JsonPrimitive)?.content.orEmpty()
    // The days of an entry count where the entry is. Here it may be the next day.
    fun elsewhere(i: Int) = runCatching {
        val there = ZoneId.of(plain("zone",i))
        val start = plain("start",i)
        if (start.length > 10 && start.localDay(there) != start.localDay(zone)) " in " + placeName(there.id) else ""
    }.getOrDefault("")
    fun words(key: String, i: Int): String {
        val raw = plain(key,i)
        return when {
            key == "remind" -> reminderText(raw.toIntOrNull(),(side("start",i) ?: side("start",1)).string()?.length == 10)
            key == "repeat" && "repeat" !in changes -> plain("every",i).toIntOrNull().let { if (it == null || it == 1) "Every time" else "Every ${ordinal(it)} time" }
            key == "repeat" && raw == "weekdays" -> repeatText(raw,1) + elsewhere(i)
            // How often is not in the request if it stays as it is.
            key == "repeat" && raw != "none" && "every" !in changes && !creating -> raw.replaceFirstChar(Char::uppercase)
            key == "repeat" -> repeatText(raw,plain("every",i).toIntOrNull() ?: 1)
            key == "minutes" -> durationText(raw.toIntOrNull() ?: 0).ifBlank { "None" }
            key == "who" -> if (raw == "person") "You" else "An agent"
            key == "done" -> if (raw == "true") "Yes" else "No"
            raw.isBlank() -> if (key == "before_id") "At the end" else "None"
            key in listOf("start","due","until") -> runCatching { raw.dayAndTime(zone,clock) }.getOrDefault(raw)
            key == "agent.team" -> teamName(raw)
            key == "agent.max_calls" -> "At most $raw step" + if (raw == "1") "" else "s"
            key == "zone" -> placeName(raw)
            key in listOf("kind","status","icon") -> teamName(raw)
            else -> raw
        }
    }
    val what = str("summary").let { if ("start" in changes || "due" in changes) it.replace(dated,"") else it }
    val known = workLabels.mapNotNull { (key,label) ->
        if (key !in changes && !(key == "repeat" && "every" in changes)) return@mapNotNull null
        val new = words(key,1)
        val old = if (creating) "" else words(key,0)
        if (creating && (new == "None" || new == "Never" || key == "zone" && plain(key,1) == zone.id)) null
        else Detail(label,new,if (old == new) "" else old)
    }
    val kept = lines.filter { it.label !in knownLabels }.map { it.copy(value = it.value.readable(zone,clock),old = it.old.readable(zone,clock)) }
    val unknown = changes.keys.filter { key -> key != "every" && workLabels.none { it.first == key } }
    val named = if (kept.size >= unknown.size) emptyList() else unknown.map { key ->
        val new = plain(key,1)
        Detail(teamName(key),new.ifBlank { if (side(key,1) == null) "None" else "Changed" },if (creating || new.isBlank()) "" else plain(key,0))
    }
    return listOfNotNull(what.takeIf { it.isNotBlank() }?.let { Detail("Change",it) }) + known + kept + named
}
private fun placeName(zone: String) = zone.substringAfterLast('/').replace('_',' ')
private fun ordinal(n: Int) = "$n" + if (n % 100 in 11..13) "th" else when (n % 10) { 1 -> "st"; 2 -> "nd"; 3 -> "rd"; else -> "th" }
private val dated = Regex("""(?: for|, due) \d{4}-\d\d-\d\d(?: at \d\d:\d\d(?: \([^()]+\))?)?(?=[.]?$)""")

// A stored name as a person would write it.
fun teamName(id: String) = id.replace('-',' ').replace('_',' ').replaceFirstChar(Char::uppercase)

// The longest wait comes first, as on the computer. A question that has only just been asked has no time yet.
fun List<Waiting>.longestFirst() = sortedBy { it.source.time("at").takeIf { at -> at > 0 } ?: Long.MAX_VALUE }

// Who an agent's entry belongs to: the agent itself, or the one its chat is with, or the one that planned it.
// A team or a workflow has a name but no face. The first value is empty then.
fun RowData.doer(entry: RowData, chats: List<Conversation>, agents: List<Agent>): Pair<String,String> {
    val plan = entry.obj("agent")
    val group = plan.obj("workflow").str("name").ifBlank { teamName(plan.str("team")) }
    val chat = str("conversation_id",entry.str("conversation_id"))
    val planned = entry.obj("created_by").takeIf { it.str("kind") == "agent" }?.str("name").orEmpty()
    val id = str("face_id").ifBlank { entry.str("face_id") }.ifBlank {
        if (group.isNotBlank()) "" else chats.find { chat.isNotBlank() && it.id == chat }?.agent
            ?: agents.find { planned.isNotBlank() && it.name.equals(planned,true) }?.id.orEmpty()
    }
    return id to group.ifBlank { planned.ifBlank { "Agent" } }
}
