package app.bob.companion

import app.bob.companion.link.id
import app.bob.companion.look.*
import java.time.*
import java.time.format.DateTimeFormatter
import java.util.UUID

internal fun formId() = UUID.randomUUID().toString()
internal fun RowData.draftKey(): String = str("type") + ":" + obj("original").id().ifEmpty {
    if (str("type")=="tasks") "new:" + str("project") else "new"
}
internal fun String.oneLine() = replace(Regex("[\\r\\n]+")," ")
internal fun RowData.initialFields(selected: LocalDate, now: ZonedDateTime = ZonedDateTime.now()): RowData {
    val old = obj("original")
    val entry = str("type") == "calendar"
    val zone = ZoneId.of(old.str("zone",now.zone.id))
    val start = old.str(if (entry) "start" else "due")
    val next = now.plusHours(1).withMinute(0).withSecond(0).withNano(0)
    val day = when {
        start.isNotBlank() -> start.localDay(zone)
        !entry -> null
        selected == now.toLocalDate() -> next.toLocalDate()
        else -> selected
    }
    val time = if (start.length > 10) start.moment().atZone(zone).toLocalTime() else next.toLocalTime()
    val plan = old.obj("agent")
    val reminder = old.id("remind").toIntOrNull()
    return row("title" to old.str("name",old.str("title")).oneLine(),"notes" to old.str(if (str("type")=="library") "summary" else "notes"),
        "url" to old.str("url"),"date" to day,"time" to time,"timed" to (start.length > 10 || entry && old.isEmpty()),
        "zone" to zone.id,"minutes" to old.num("minutes",60),"repeat" to old.str("repeat","none"),
        "every" to old.num("every",1).toString(),"until" to old.str("until"),
        "amount" to reminder?.toLong()?.let { kotlin.math.abs(it) }?.toString(),"unit" to 1,"after" to ((reminder ?: 0)<0),
        "agent" to (old.str("who")=="agent"),"team" to plan.str("team"),"task" to plan.str("task"),
        "calls" to plan.num("max_calls",50).toString(),"done" to old.str("done_at").isNotEmpty(),
        "project" to old.str("project_id",str("project")),"chat" to old.str("conversation_id"),
        "stage" to str("project").ifBlank { "backlog" })
}

// The draft keeps elapsed minutes, including while All day is selected.
// Use the same offset as the saved start during a repeated hour.
private fun RowData.startOf(f: RowData): ZonedDateTime {
    val zone = ZoneId.of(f.str("zone"))
    val local = LocalDate.parse(f.str("date")).atTime(LocalTime.parse(f.str("time")))
    val old = obj("original").str("start").takeIf { it.length > 10 }?.moment()?.atZone(zone)
    return old?.takeIf { it.toLocalDateTime() == local } ?: local.atZone(zone)
}

internal fun RowData.endOf(f: RowData) = startOf(f).plusMinutes(f.num("minutes").toLong())

internal fun RowData.changeEnd(f: RowData, day: LocalDate? = null, time: LocalTime? = null): RowData {
    val start = startOf(f)
    val end = start.plusMinutes(f.num("minutes").toLong())
    val chosen = end.with(day ?: end.toLocalDate()).with(time ?: end.toLocalTime())
    return f.with("minutes" to Duration.between(start,chosen).toMinutes())
}

internal fun RowData.firstDayOnly(f: RowData) = !f.flag("timed") && f.num("minutes") > 0 &&
    endOf(f).toLocalDate() > LocalDate.parse(f.str("date"))

internal fun RowData.offsetMinutes() = str("amount").toLongOrNull()?.let {
    if (it !in 0..Int.MAX_VALUE.toLong()) null else (it * num("unit",1) * if (flag("after")) -1 else 1)
        .takeIf { n -> n in Int.MIN_VALUE..Int.MAX_VALUE }?.toInt()
}
internal fun RowData.endError(): String? = when {
    !flag("timed") -> null
    num("minutes") < 0 -> "Choose an end on or after the start."
    num("minutes") > 10080 -> "An entry can last up to 7 days."
    else -> null
}

internal fun RowData.formErrors(f: RowData): Map<String,String> = buildMap {
    val project = str("type")=="projects"
    if (f.str("title").isBlank()) put("title",if (project) "Give it a name." else "Give it a title.")
    if (f.str("title").trim().length > 200) put("title","Use up to 200 characters.")
    if (f.str("notes").length > 10000) put("notes","Use up to 10,000 characters.")
    if (str("type")=="library") {
        if (f.str("notes").length > 500) put("notes","Use up to 500 characters.")
        if (f.str("url").isNotBlank() && webAddress(f.str("url"))==null) put("url","This is not a web address. Paste the whole link.")
    }
    if (str("type")!="calendar") return@buildMap
    f.endError()?.let { put("end",it) }
    if (f.str("repeat")!="none") {
        if (f.id("every").toIntOrNull() !in 1..99) put("every","Choose a number from 1 to 99.")
        if (f.str("until").isNotBlank() && f.str("until") < f.str("date")) put("until","Choose the first day or later.")
    }
    if (f.id("amount").isNotEmpty() && f.offsetMinutes()==null || f.flag("customReminder") && f.str("amount").isEmpty())
        put("amount","Enter a reminder interval.")
    if (f.flag("agent")) {
        if (obj("original").obj("agent").obj("workflow").isEmpty()) {
            if (f.str("team").isBlank()) put("team","Choose a team.")
            if (f.str("task").isBlank()) put("task","Say what to do.")
        }
        if (f.str("task").length > 20000) put("task","Use up to 20,000 characters.")
        if (f.str("calls").toIntOrNull() == null) put("calls","Enter the maximum steps.")
    }
}
internal fun RowData.fields(f: RowData): RowData {
    val old = obj("original")
    val title = f.str("title").trim()
    if (str("type")=="projects") return if (old.isEmpty()) row("name" to title,"board_column" to f["stage"]) else row("name" to title)
    if (str("type")=="library") return row("name" to title,"summary" to f.str("notes"),"url" to webAddress(f.str("url")))
    val calendar = str("type")=="calendar"
    val key = if (calendar) "start" else "due"
    val zone = ZoneId.of(f.str("zone"))
    val date = f.str("date")
    val time = LocalTime.parse(f.str("time"))
    val previous = old.str(key)
    val stamp = when {
        date.isBlank() -> null
        !f.flag("timed") -> date
        previous.length > 10 && previous.localDay(zone).toString()==date &&
            previous.moment().atZone(zone).toLocalTime()==time -> previous
        else -> LocalDate.parse(date).atTime(time).atZone(zone).toInstant().iso(zone)
    }
    val common = row("title" to title,"notes" to f.str("notes"),key to stamp,
        "project_id" to f.str("project").ifBlank { null },"conversation_id" to f.str("chat").ifBlank { null })
    if (!calendar) return if (old.isEmpty()) common else common.with("done" to f.flag("done"))
    val agent = if (f.flag("agent")) row("task" to f["task"],"max_calls" to f.str("calls").toInt(),
        "team" to f.str("team").trim().ifBlank { null }) else null
    return common.with("zone" to zone.id,"minutes" to if (f.flag("timed")) f.num("minutes") else 0,
        "repeat" to f["repeat"],"every" to (f.id("every").toIntOrNull() ?: 1),
        "until" to f.str("until").takeIf { f.str("repeat")!="none" && it.isNotEmpty() },
        "remind" to f.offsetMinutes(),"who" to if (agent==null) "person" else "agent","agent" to agent)
}
internal fun LocalDate.shortDay() = format(DateTimeFormatter.ofPattern("EEE d MMM"))
internal fun durationText(n: Int) = listOfNotNull(if (n>=60) "${n/60} h" else null,
    if (n%60>0) "${n%60} min" else null).joinToString(" ")
internal fun reminderText(n: Int?, allDay: Boolean) = when {
    n==null -> "None"
    allDay && n == -540 -> "That morning, 9 AM"
    allDay && n == 360 -> "The evening before, 6 PM"
    n==0 -> "At the start"
    else -> {
        val amount = kotlin.math.abs(n)
        val length = if (amount%1440==0) "${amount/1440} day" + if (amount==1440) "" else "s" else durationText(amount)
        length + (if (n<0) " after" else " before") + (if (allDay) " midnight" else "")
    }
}
internal fun repeatText(repeat: String, every: Int) = when {
    repeat=="weekdays" -> "Weekdays"
    repeat=="monthly" && every==12 -> "Every year"
    else -> mapOf("daily" to "day","weekly" to "week","monthly" to "month")[repeat]?.let {
        if (every==1) "Every $it" else "Every $every ${it}s"
    } ?: "Never"
}
