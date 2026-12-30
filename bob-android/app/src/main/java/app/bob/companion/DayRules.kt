package app.bob.companion

import app.bob.companion.look.*
import kotlinx.serialization.json.*
import java.time.*
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.time.temporal.TemporalAdjusters
import java.util.Locale

typealias RowData = JsonObject
fun row(vararg fields: Pair<String,Any?>) = buildJsonObject {
    for ((key,v) in fields) put(key,when (v) {
        is JsonElement -> v
        is Boolean -> JsonPrimitive(v)
        is Number -> JsonPrimitive(v)
        else -> JsonPrimitive(v?.toString())
    })
}
fun RowData.with(vararg fields: Pair<String,Any?>) = JsonObject(this + row(*fields))
// Monday everywhere, as on the computer.
fun LocalDate.weekStart(): LocalDate = with(TemporalAdjusters.previousOrSame(DayOfWeek.MONDAY))
fun LocalDate.daysThrough(last: LocalDate) = generateSequence(this) { it.plusDays(1) }.takeWhile { it <= last }
fun String.moment() = OffsetDateTime.parse(this).toInstant()
fun String.localDay(zone: ZoneId) = if (length == 10) LocalDate.parse(this) else moment().atZone(zone).toLocalDate()
private val wire = DateTimeFormatter.ofPattern("uuuu-MM-dd'T'HH:mm:ssxxx",Locale.ROOT)
fun Instant.iso(zone: ZoneId) = wire.format(atZone(zone))
fun RowData.touches(day: LocalDate, zone: ZoneId): Boolean {
    val start = str("start")
    if (start.length == 10) return start == day.toString()
    val a = start.moment()
    val lo = day.atStartOfDay(zone).toInstant()
    return a < day.plusDays(1).atStartOfDay(zone).toInstant() &&
        (a >= lo || str("end").ifEmpty { start }.moment() > lo)
}

fun RowData.clockState(now: Instant, zone: ZoneId): String {
    val day = now.atZone(zone).toLocalDate()
    val start = str("start",str("due"))
    if (str("kind") == "task") return when {
        str("done_at").isNotEmpty() || str("state") == "done" -> "done"
        start.isBlank() -> "open"
        if (start.length == 10) start < day.toString() else start.moment() < now -> "late"
        else -> "open"
    }
    if (str("kind","entry") != "entry") return str("state")
    if (str("run_id").isNotEmpty()) return "ran"
    if (str("proposal_id").isNotEmpty()) return "waiting"
    val timed = start.length > 10
    val came = if (timed) start.moment() <= now else start <= day.toString()
    val over = if (timed) str("end",start).moment() <= now else start < day.toString()
    if (!came) return "planned"
    if (str("who") != "person" && (!timed && !over || timed && (start.localDay(zone) == day ||
            now < start.moment().plusSeconds(43200)))) return "due"
    return if (over) "past" else "planned"
}

// The first instant may be the second occurrence of a doubled wall time.
// Resolve subsequent wall times independently, in the entry's own zone.
fun RowData.occurrences(first: LocalDate, last: LocalDate, viewer: ZoneId): List<RowData> {
    val zone = ZoneId.of(str("zone"))
    val start = str("start")
    val original = start.takeIf { it.length > 10 }?.moment()
    val clock = original?.atZone(zone)?.toLocalTime()
    val base = start.localDay(zone)
    val every = num("every",1).coerceAtLeast(1)
    val minutes = num("minutes").toLong()
    val early = (get("remind") as? JsonPrimitive)?.longOrNull
    val lo = first.atStartOfDay(viewer).toInstant()
    val hi = last.plusDays(1).atStartOfDay(viewer).toInstant()
    return first.minusDays(2 + minutes / 1440).daysThrough(last.plusDays(2)).mapNotNull { d ->
        val days = d.toEpochDay() - base.toEpochDay()
        if (days < 0 || d.toString() > str("until","9999-12-31")) return@mapNotNull null
        if (days != 0L && !when (str("repeat")) {
            "daily" -> days % every == 0L
            "weekdays" -> d.dayOfWeek.value <= 5
            "weekly" -> days % (7 * every) == 0L
            "monthly" -> d.dayOfMonth == base.dayOfMonth && ChronoUnit.MONTHS.between(base,d) % every == 0L
            else -> false
        }) return@mapNotNull null
        if (clock == null) {
            if (d !in first..last) return@mapNotNull null
            val ring = early?.let { d.atStartOfDay().minusMinutes(it).atZone(viewer).toInstant().iso(viewer) }
            row("date" to d,"start" to d,"end" to null,"remind_at" to ring)
        } else {
            val a = if (days == 0L) original else d.atTime(clock).atZone(zone).toInstant()
            val b = a.plusSeconds(minutes * 60)
            if (a >= hi || b <= lo && a < lo) return@mapNotNull null
            row("date" to d,"start" to a.iso(viewer),"end" to b.iso(viewer),
                "remind_at" to early?.let { a.minusSeconds(it * 60).iso(viewer) })
        }
    }.toList()
}

val endedStates = listOf("finished","failed","stopped")
fun List<RowData>.withoutDuplicateRuns(): List<RowData> {
    val runs = filter { it.str("kind") == "run" }.map { it.str("id") }.toSet()
    return filterNot { it.str("kind") == "entry" && it.str("run_id") in runs }
}

fun extensions(doc: RowData): List<RowData> {
    fun List<RowData>.rows(kind: String, path: String) = map {
        row("kind" to kind,"in" to path,"id" to it["id"],"icon" to it["icon"],"by" to it["by"],
            "on" to !it.flag("hidden"),"title" to it.str(if (kind == "button") "label" else "title").ifBlank { it.str("id") })
    }
    return doc.items("pages").rows("page","pages") + doc.obj("home").items("tiles")
        .filterNot { it.str("id") in setOf("needs","running","agents","threads","tasks") }.rows("tile","home.tiles") +
        doc.items("actions").rows("button","actions")
}

// Keep nulls (explicit clears) and compare individual agent fields.
fun delta(base: RowData, edited: RowData): RowData = buildJsonObject {
    for ((k,v) in edited) if (k == "agent" && v is JsonObject) {
        val changes = delta(base.obj(k),v)
        if (changes.isNotEmpty()) put(k,changes)
    } else if ((base[k] ?: JsonNull) != v) put(k,v)
}

val stages = listOf("backlog","planned","in_progress","review","done")
fun place(columns: RowData, card: String, to: String, before: String, loose: List<String>): RowData {
    val lists = stages.associateWith { columns.ids(it).toMutableList() }
    if (to == "backlog" && before in loose) lists.getValue(to).addAll(loose.take(loose.indexOf(before)+1))
    val target = lists.getValue(to)
    if (card != before || card !in target) {
        lists.values.forEach { it.remove(card) }
        target.add(target.indexOf(before).takeIf { it >= 0 } ?: target.size,card)
    }
    return JsonObject(lists.mapValues { strings(it.value) })
}

internal fun earlierText(past: List<RowData>, summary: RowData): List<String> {
    val done = past.count { it.str("kind")=="task" && it.str("state")=="done" }
    val over = past.count { it.str("kind")=="entry" && it.str("state")=="past" }
    fun count(state: String) = summary.num(state,past.count { it.str("state")==state })
    val finished = count("finished")
    val stopped = count("stopped")
    val failed = count("failed")
    return listOfNotNull(if (done>0) "$done done" else null,
        if (over>0) if (over==1) "1 past entry" else "$over past entries" else null,
        if (finished>0) "$finished run${if (finished==1) "" else "s"} finished" else null,
        if (stopped>0) "$stopped stopped" else null,if (failed>0) "$failed failed" else null)
}

internal fun RowData.listNote(item: RowData, zone: ZoneId): String {
    val start = item.str("start")
    val minutes = num("minutes")
    val length = when {
        start.length <= 10 -> ""
        minutes < 1440 -> durationText(minutes)
        else -> "until " + start.moment().plusSeconds(minutes * 60L).atZone(zone).toLocalDate().shortDay()
    }
    val repeat = if (str("repeat","none")=="none") "" else repeatText(str("repeat"),num("every",1)).lowercase()
    return listOf(length,repeat,str("notes")).filter { it.isNotBlank() }.joinToString()
}

internal fun List<RowData>.clockOrder() = sortedWith(compareBy<RowData> { it.str("state") in endedStates }
    .thenBy { it.str("start").length > 10 }
    .thenBy { it.str("start").takeIf { t -> t.length>10 }?.moment() })

internal fun List<RowData>.noDateTasks() = filter {
    it.str("due").isBlank() && it.str("project_id").isBlank() && it.str("done_at").isBlank()
}

private fun List<RowData>.calendarTasks() = map {
    it.with("kind" to "task","start" to it["due"],"state" to if (it.str("done_at").isEmpty()) "open" else "done")
}

internal fun RowData.cachedDay(date: LocalDate,zone: ZoneId,tasks: List<RowData>,page: RowData = empty): RowData {
    val all = items("items") + tasks.filter { it.str("due").isNotBlank() }.calendarTasks()
    val rows = all.filter { it.touches(date,zone) || date==LocalDate.now(zone) && it.str("kind")=="task" &&
        it.str("state")!="done" && it.str("start").localDay(zone)<date } +
        page.items("items").filter { it.str("kind") !in listOf("entry","task") } // What agents did is only in the saved page.
    val dots = items("days").map { day ->
        if (tasks.any { it.str("due").isNotEmpty() && it.str("due").localDay(zone).toString()==day.str("date") })
            day.with("agents" to true) else day
    }
    return with("items" to JsonArray(rows.clockOrder()),"week" to JsonArray(dots),"days" to JsonArray(dots),
        "missing" to (date.toString() !in str("from")..str("to")),"cached" to true,"earlier" to page["earlier"])
}
internal fun calendarSearch(copy: RowData, open: RowData, tasks: List<RowData>, query: String,
    today: LocalDate, zone: ZoneId): List<RowData> {
    val entries = JsonObject(copy.obj("entries")+open.obj("entries"))
    val listed = tasks.mapTo(hashSetOf()) { it.str("id") }
    val calendar = (open.items("items")+copy.items("items")).filterNot {
        it.str("kind")=="task" && it.str("id") in listed
    }
    return (calendar + tasks.calendarTasks()).mapNotNull { item ->
        val task = item.str("kind")=="task"
        val day = item.str("start").takeIf { it.isNotBlank() }?.localDay(zone)
        if (!task && day==null) return@mapNotNull null
        val entry = if (task) empty else entries.obj(item.str("id"))
        val repeat = entry.str("repeat","none")
        if (repeat!="none" && day!=null && day<today) return@mapNotNull null
        val notes = entry.str("notes",item.str("notes"))
        if (!item.str("title").contains(query,true) && !notes.contains(query,true)) return@mapNotNull null
        item.with("day" to day,"description" to if (repeat=="none") notes else repeatText(repeat,entry.num("every",1)).lowercase())
    }.sortedBy { it.str("day","9999-12-31") }.distinctBy { it.str("kind") to it.str("id") }
}
