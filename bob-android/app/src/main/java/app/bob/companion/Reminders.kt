package app.bob.companion

import android.app.*
import android.content.*
import app.bob.companion.link.Status
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.json.*
import java.time.*

data class Ring(val key: String, val title: String, val at: Instant, val id: String,
                val start: Instant, val day: LocalDate, val allDay: Boolean, val notes: String) {
    val tag get() = "reminder:$key"
    val target get() = ReminderTarget(day,id,if (allDay) day.toString() else start.toString())
    fun text(now: Instant, zone: ZoneId, clock: String): String {
        val time = start.atZone(zone).format(java.time.format.DateTimeFormatter.ofPattern(clock))
        val minutes = (Duration.between(now,start).seconds + 59) / 60
        val today = now.atZone(zone).toLocalDate()
        return when {
            allDay && day == today -> "Today"
            allDay && day == today.plusDays(1) -> "Tomorrow"
            allDay -> day.format(java.time.format.DateTimeFormatter.ofPattern("EEE d MMM"))
            now > start.plusSeconds(300) -> "Was at $time"
            minutes <= 0 -> "Now, $time"
            day == today.plusDays(1) && minutes > 720 -> "Tomorrow, $time"
            day > today && minutes > 720 -> day.shortDay() + ", $time"
            else -> "$time, in " + durationText(minutes.toInt())
        }
    }
}
data class ReminderTarget(val day: LocalDate, val id: String = "", val start: String = "")

internal data class ReminderNotice(val tag: String, val title: String, val day: LocalDate, val at: Instant, val sound: Boolean)
internal data class ReminderSummary(val titles: List<String>, val day: LocalDate, val autoCancel: Boolean = false)

internal fun reminderNotices(due: List<Ring>, active: List<ReminderNotice> = emptyList()): List<ReminderNotice> {
    val times = active.mapTo(hashSetOf()) { it.at }
    return due.map { ReminderNotice(it.tag,it.title,it.day,it.at,times.add(it.at)) }
}

internal fun reminderSummary(notices: List<ReminderNotice>): ReminderSummary? {
    val newest = notices.sortedByDescending { it.at }
    return newest.firstOrNull()?.let { ReminderSummary(newest.map { n -> n.title },it.day) }
}

private const val GROUP = "calendar.reminders"
private const val SUMMARY = "reminder-summary"
private const val DISMISS = "dismiss-reminder"

private fun Context.reminderIntent(tag: String, target: ReminderTarget) =
    PendingIntent.getActivity(this,tag.hashCode(),Intent(this,MainActivity::class.java)
        .setAction("open").setIdentifier(tag).putExtra("route","tasks").putExtra("date",target.day.toString())
        .putExtra("entry",target.id).putExtra("start",target.start),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)

// Android owns the list of waiting reminders, including across app restarts.
private fun NotificationManager.waitingReminders() = activeNotifications.mapNotNull {
    val n = it.notification
    if (n.group != GROUP || it.tag == SUMMARY) return@mapNotNull null
    val day = n.extras.getString("day") ?: return@mapNotNull null
    ReminderNotice(it.tag,n.extras.getCharSequence(Notification.EXTRA_TITLE).toString(),
        LocalDate.parse(day),Instant.ofEpochMilli(n.`when`),false)
}

private fun Context.showSummary(manager: NotificationManager, notices: List<ReminderNotice>) {
    val summary = reminderSummary(notices)
    if (summary == null) {
        manager.cancel(SUMMARY,7)
        return
    }
    val lines = Notification.InboxStyle()
    summary.titles.forEach { lines.addLine(it) }
    val count = summary.titles.size
    manager.notify(SUMMARY,7,Notification.Builder(this,"reminders").setSmallIcon(R.drawable.silhouette)
        .setGroup(GROUP).setGroupSummary(true).setGroupAlertBehavior(Notification.GROUP_ALERT_CHILDREN)
        .setContentTitle(if (count==1) "1 reminder" else "$count reminders")
        .setContentText(summary.titles.joinToString()).setStyle(lines)
        .setContentIntent(reminderIntent(SUMMARY,ReminderTarget(summary.day))).setAutoCancel(summary.autoCancel)
        .setVisibility(Notification.VISIBILITY_PRIVATE).build())
}

internal fun Context.refreshReminderSummary() {
    val manager = getSystemService(NotificationManager::class.java)
    if (canRemind()) showSummary(manager,manager.waitingReminders())
}

fun Context.canRemind(): Boolean {
    val m = getSystemService(NotificationManager::class.java)
    return m.areNotificationsEnabled() && m.getNotificationChannel("reminders")?.importance != NotificationManager.IMPORTANCE_NONE
}
fun AlarmManager.exact() = android.os.Build.VERSION.SDK_INT < 31 || canScheduleExactAlarms()

private fun RowData.alarmKey(item: RowData): String {
    val start = item.str("start")
    return strings(listOf(item.str("id"),if (start.length == 10) start else start.moment().toString(),
        obj("entries").obj(item.str("id")).num("remind").toString())).toString()
}

// Ask Bob before ringing when a change may not have reached this phone: after a long quiet time or without a connection.
fun askFirst(action: String?, status: Status, quiet: Long) = action != "ring" || quiet > 3600000 || status != Status.Connected

// A reminder can come after its own day. Those days are read again, in the pieces that Bob answers.
fun earlierDays(from: String, today: LocalDate): List<Pair<LocalDate,LocalDate>> {
    if (from.isBlank()) return emptyList()
    return generateSequence(maxOf(LocalDate.parse(from),today.minusDays(370))) { it.plusDays(62) }.takeWhile { it < today }
        .map { it to minOf(it.plusDays(61),today.minusDays(1)) }.toList()
}

fun refreshedAlarms(old: RowData, fresh: RowData, now: Instant, zone: ZoneId): RowData {
    val known = old.items("items").mapTo(hashSetOf()) { old.alarmKey(it) }
    val checked = old.str("checked").takeIf { it.isNotEmpty() }?.moment()
    // Quiet only when it was set after its own time, or was not there at the last look. All others still tell.
    val silent = fresh.items("items").filter { item ->
        val at = item.str("remind_at").moment()
        val entry = fresh.obj("entries").obj(item.str("id"))
        // For an entry this phone never saw, a later edit does not say when it was set.
        val set = if (item.str("id") in old.obj("entries")) entry.str("updated_at") else entry.str("created_at",entry.str("updated_at"))
        val looked = checked != null && at <= checked && item.str("start").localDay(zone).toString() <= old.str("to","9999-12-31")
        at <= now && (set.isBlank() || set.moment() >= at || looked)
    }.map { fresh.alarmKey(it) }.filterNot { it in known }
    return fresh.with("checked" to old["checked"],"fired" to strings(old.ids("fired") + silent))
}
data class AlarmPlan(val due: List<Ring>, val missed: Int, val next: Instant, val fired: Set<String>,
                     val from: LocalDate, val keep: RowData = empty)

fun alarmPlan(copy: RowData, now: Instant, zone: ZoneId): AlarmPlan {
    val first = copy.str("checked").isEmpty() // Just paired: nothing old rings.
    val existing = copy.ids("fired").toSet()
    val fired = mutableSetOf<String>()
    val due = mutableListOf<Ring>()
    var missed = 0
    var from = now.atZone(zone).toLocalDate()
    var next = from.plusDays(1).atStartOfDay(zone).toInstant()
    for (item in copy.items("items")) {
        val raw = item.str("remind_at")
        if (raw.isBlank()) continue
        val start = item.str("start")
        val minutes = copy.obj("entries").obj(item.str("id")).num("remind").toLong()
        val allDay = start.length == 10
        // A change of viewer zone moves an all-day alarm, never its identity.
        val time = if (allDay) LocalDate.parse(start).atStartOfDay().minusMinutes(minutes).atZone(zone).toInstant()
            else raw.moment()
        val key = copy.alarmKey(item)
        if (key in fired) continue
        val day = start.localDay(zone)
        val begins = if (allDay) day.atStartOfDay(zone).toInstant() else start.moment()
        val started = item.str("run_id").isNotEmpty() // Run now was tapped, here or elsewhere.
        // One that rang while the clock was wrong is still to come. Small corrections of the clock don't count.
        if (key in existing && (allDay || time <= now.plusSeconds(60))) fired += key
        else if (time <= now) {
            fired += key
            if (first || started) continue
            if (time < now.minusSeconds(43200) && begins <= now) missed++
            else due += Ring(key,item.str("title"),time,item.str("id"),begins,day,allDay,
                copy.obj("entries").obj(item.str("id")).str("notes"))
        } else if (!started) {
            next = minOf(time,next)
            from = minOf(from,day)
        }
    }
    return AlarmPlan(due,missed,next,fired,from)
}

// One look at the reminders. fresh is null when Bob could not be asked, asked is the time just before that.
fun checkAlarms(saved: RowData, fresh: RowData?, asked: Instant, now: Instant, zone: ZoneId): AlarmPlan {
    val plan = alarmPlan(if (fresh == null) saved else refreshedAlarms(saved,fresh,now,zone),now,zone)
    // Without an answer from Bob, one set elsewhere since the last answer must still be told later.
    val checked = saved.str("checked").takeIf { fresh == null && it.isNotEmpty() }?.moment() ?: asked
    return plan.copy(keep = (fresh ?: saved).with("checked" to minOf(checked,now),"fired" to strings(plan.fired.toList()),
        "from" to if (fresh == null) saved["from"] else plan.from))
}

class ReminderClock(private val client: RealBob, private val scope: CoroutineScope) {
    private val app = client.alerts.app
    private val lock = Mutex()
    private var job: Job? = null
    private var retry: Job? = null
    private var pause = 30000L
    private var last = 0L
    private var again = false
    init {
        // Android drops the alarms of an app that was stopped by force, and before Android 15 it does not tell the app.
        // Without a connection only this sets them again.
        scope.launch(Dispatchers.Main) {
            if (client.link.status.first { it != Status.Connecting } != Status.Connected) check(false)
        }
    }
    fun refresh(immediate: Boolean = false) {
        if (job?.isActive == true) { again = true; return }
        job = scope.launch {
            do {
                if (!immediate) delay((last + 5000 - System.currentTimeMillis()).coerceIn(0,5000))
                again = false
                check(true)
            } while (again)
        }
    }
    suspend fun wake(action: String?) {
        val refresh = askFirst(action,client.link.status.value,System.currentTimeMillis() - last)
        client.sharedWork.clockChanged()
        if (action != "ring") client.sharedWork.event(false)
        check(refresh,if (action == "ring") 4000 else 9000)
    }
    private suspend fun check(refresh: Boolean, patience: Long = 9000) = lock.withLock {
        val vault = client.link.vault
        val saved = withContext(Dispatchers.IO) { runCatching { vault.read("reminders") as? RowData }.getOrNull() } ?: empty
        val zone = ZoneId.systemDefault()
        val today = LocalDate.now(zone)
        val deadline = android.os.SystemClock.elapsedRealtime() + patience
        val status = client.link.status
        if (refresh && saved.isNotEmpty() && status.value != Status.Connected) {
            client.link.foreground() // Try now, not after the pause between two tries.
            withTimeoutOrNull(patience - 1000) { status.first { it == Status.Connected || it == Status.Offline } }
        }
        val asked = Instant.now()
        var fresh: RowData? = null
        if (refresh && status.value == Status.Connected && "calendar.list" in client.sharedWork.available.value) {
            last = System.currentTimeMillis()
            try {
                // Recheck the old range too, so a long sleep neither resurrects deletions nor loses missed alarms.
                fresh = withTimeoutOrNull(deadline - android.os.SystemClock.elapsedRealtime()) {
                    val future = client.sharedWork.readAll(calendarPath(today,today.plusDays(61),true))
                    client.sharedWork.keepCalendar(future.with("from" to today,"to" to today.plusDays(61),
                        "readAt" to System.currentTimeMillis()))
                    val all = earlierDays(saved.str("from"),today).map { (a,b) -> client.sharedWork.readAll(calendarPath(a,b,true)) } + future
                    row("items" to JsonArray(all.flatMap { it.items("items") }.filter { it.str("remind_at").isNotBlank() }),
                        "entries" to JsonObject(all.flatMap { it.obj("entries").entries }.associate { it.key to it.value }),
                        "to" to today.plusDays(61))
                }
            } catch (_: Exception) { currentCoroutineContext().ensureActive() }
            // Nothing else would tell this phone about a reminder set elsewhere.
            if (fresh == null) {
                retry?.cancel()
                val wait = pause
                retry = scope.launch { delay(wait); refresh() }
                pause = minOf(wait * 2,3600000)
            } else pause = 30000
        }
        if (saved.isEmpty() && fresh == null || !client.link.paired.value) return@withLock
        val now = Instant.now()
        val plan = checkAlarms(saved,fresh,asked,now,zone)
        val alarm = app.getSystemService(AlarmManager::class.java)
        val midnight = today.plusDays(1).atStartOfDay(zone).toInstant()
        for (action in listOf("midnight","ring")) {
            val pi = PendingIntent.getBroadcast(app,0,Intent(app,AlarmReceiver::class.java).setAction(action),PendingIntent.FLAG_IMMUTABLE)
            val at = if (action == "midnight") midnight else plan.next
            if (action == "ring" && at == midnight) alarm.cancel(pi)
            else if (alarm.exact()) alarm.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP,at.toEpochMilli(),pi)
            else alarm.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP,at.toEpochMilli(),pi)
        }
        val manager = app.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel("reminders","Reminders",NotificationManager.IMPORTANCE_HIGH))
        try {
            if (app.canRemind() && plan.due.isNotEmpty()) {
                val waiting = manager.waitingReminders()
                val notices = reminderNotices(plan.due,waiting)
                val all = (waiting + notices).associateBy { it.tag }.values.toList()
                if (all.size > 1) app.showSummary(manager,all)
                for ((ring,notice) in plan.due.zip(notices)) {
                    val line = ring.text(now,zone,clockPattern(client.look.value.patch.obj("thread").str("clock"),app))
                    val full = if (ring.notes.isBlank()) line else line + "\n" + ring.notes
                    val dismiss = PendingIntent.getBroadcast(app,0,Intent(app,AlarmReceiver::class.java)
                        .setAction(DISMISS).setIdentifier(ring.tag),PendingIntent.FLAG_IMMUTABLE)
                    manager.notify(ring.tag,7,Notification.Builder(app,"reminders").setSmallIcon(R.drawable.silhouette)
                        .setGroup(GROUP).setGroupAlertBehavior(if (notice.sound) Notification.GROUP_ALERT_CHILDREN else Notification.GROUP_ALERT_SUMMARY)
                        .setContentTitle(ring.title).setContentText(full).setStyle(Notification.BigTextStyle().bigText(full))
                        .addExtras(android.os.Bundle().apply { putString("day",ring.day.toString()) })
                        .setWhen(ring.at.toEpochMilli()).setShowWhen(true).setDeleteIntent(dismiss)
                        .setAutoCancel(true).setContentIntent(app.reminderIntent(ring.tag,ring.target))
                        .setVisibility(Notification.VISIBILITY_PRIVATE).build())
                }
            }
            if (app.canRemind() && plan.missed > 0) {
                val open = PendingIntent.getActivity(app,7,Intent(app,MainActivity::class.java).setAction("open")
                    .setIdentifier("missed").putExtra("route","tasks"),PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
                manager.notify("missed",7,Notification.Builder(app,"reminders").setSmallIcon(R.drawable.silhouette)
                    .setContentTitle("${plan.missed} reminder${if (plan.missed == 1) "" else "s"} while Bob was closed")
                    .setAutoCancel(true).setContentIntent(open)
                    .setVisibility(Notification.VISIBILITY_PRIVATE).build())
            }
            withContext(Dispatchers.IO) { vault.savePaired("reminders",plan.keep) }
        } catch (e: Exception) { currentCoroutineContext().ensureActive(); client.error.value = "Could not keep reminders on this device." }
    }
}

class AlarmReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext as BobApplication
        if (!app.link.paired.value) return
        if (intent.action == DISMISS) {
            app.refreshReminderSummary()
            return
        }
        app.connect()
        val pending = goAsync()
        app.real.value?.let { client ->
            client.scope.launch {
                try { client.sharedWork.reminders?.wake(intent.action) } finally { pending.finish() }
            }
        } ?: pending.finish()
    }
}
