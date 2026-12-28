package app.bob.companion

import app.bob.companion.look.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test
import java.time.*

class DayTest {
    private val examples by lazy { Json.parseToJsonElement(javaClass.getResourceAsStream("/examples.json")!!
        .bufferedReader().use { it.readText() }).jsonObject }
    @Test fun remainingPhoneCases() {
        var count = 0
        for (case in examples.items("cases")) {
            val i = case.obj("input")
            fun date(k: String) = LocalDate.parse(i.str(k))
            fun zone() = ZoneId.of(i.str("zone"))
            fun calendar() = LocalCalendar(i.obj("data"),zone(),i.str("now").moment())
            val result = when (case.str("rule")) {
                "change" -> compareChange(i.obj("now"),if (i["seen"]==i["revision"] || i["seen"]==JsonNull) i.obj("now")
                    else i["base"] as? RowData,i.obj("wanted"))
                "undo" -> reverseChange(i.obj("now"),i.obj("before"),i.obj("after"))
                "place" -> place(i.obj("columns"),i.str("card"),i.str("to"),i.str("before"),i.ids("loose"))
                "extensions" -> JsonArray(extensions(i.obj("look")))
                "occurrences" -> JsonArray(i.obj("entry").occurrences(date("first"),date("last"),zone()))
                "entry_state" -> JsonPrimitive(i.obj("i").clockState(i.str("now").moment(),zone()))
                "today" -> calendar().today(date("day"),date("week_from"))
                "dots" -> calendar().dots(date("first"),date("last"))
                else -> continue // 98 chat cases in WorkTest. File import is PC-only.
            }
            assertEquals(case.str("name"),case["expect"],result)
            count++
        }
        assertEquals(50,count)
    }
    private val zone = ZoneId.of("Asia/Jakarta")
    private val clock = Instant.parse("2026-12-27T02:00:00Z")
    private val alarm = row("id" to "1","title" to "Dentist","start" to "2026-12-27","remind_at" to clock)
    private fun copy(items: List<RowData>,fired: Set<String> = emptySet()) = row("items" to JsonArray(items),
        "checked" to clock.minusSeconds(7200),"entries" to row("1" to row("remind" to -540)),"fired" to strings(fired.toList()))
    @Test fun alarmSleepRestartZoneAndMove() {
        val before = alarmPlan(copy(listOf(alarm)),clock.minusSeconds(1),zone)
        assertEquals(clock,before.next)
        val plan = alarmPlan(copy(listOf(alarm)),clock.plusSeconds(15),zone)
        assertEquals(1,plan.due.size)
        val restored = Json.parseToJsonElement(copy(listOf(alarm),plan.fired).toString()).jsonObject
        assertTrue(alarmPlan(restored,clock.plusSeconds(30),zone).due.isEmpty())
        val ny = ZoneId.of("America/New_York")
        assertTrue(alarmPlan(restored,clock.plusSeconds(43200),ny).due.isEmpty())
        val midnight = alarmPlan(copy(listOf(alarm)),clock,ny).next
        assertEquals(clock.plusSeconds(10800),midnight)
        assertEquals(clock.plusSeconds(43200),alarmPlan(copy(listOf(alarm)),midnight,ny).next)
        val moved = alarm.with("start" to clock.plusSeconds(60),"remind_at" to clock.plusSeconds(60))
        assertEquals(1,alarmPlan(copy(listOf(moved),plan.fired),clock.plusSeconds(61),zone).due.size)
        assertEquals(0,alarmPlan(copy(emptyList()),clock.plusSeconds(61),zone).due.size)
        val stale = alarmPlan(copy((1..14).map { alarm.with("id" to it.toString(),"start" to clock) }),clock.plusSeconds(43201),zone)
        assertEquals(14,stale.missed)
        assertTrue(stale.due.isEmpty())
    }
    @Test fun taskClockAndRunDeduplication() {
        val task = row("kind" to "task","start" to clock)
        assertEquals("open",task.clockState(clock,zone))
        assertEquals("late",task.clockState(clock.plusSeconds(1),zone))
        assertEquals("done",task.with("state" to "done").clockState(clock.plusSeconds(1),zone))
        val run = row("kind" to "run","id" to "r")
        assertEquals(listOf(run),listOf(run,row("kind" to "entry","run_id" to "r")).withoutDuplicateRuns())
    }
    @Test fun patchKeepsClearsAndOnlyChangesEditedFields() {
        val old = row("title" to "Dentist","agent" to row("team" to "one","task" to "check"),"remind" to 5)
        assertEquals(row("agent" to row("task" to "changed"),"remind" to null),
            delta(old,old.with("agent" to old.obj("agent").with("task" to "changed"),"remind" to null)))
    }
    @Test fun policyComesBeforeTheFirstPageByte() {
        val html = localPage("<script>run()</script>")
        for (directive in listOf("default-src 'none'","form-action 'none'","connect-src 'none'","frame-src 'none'","base-uri 'none'"))
            assertTrue(directive in html.substringBefore("<script>"))
    }
    @Test fun firstConnectionAndPastEditsAreQuiet() {
        val fresh = copy(listOf(alarm)).with("checked" to null)
        assertTrue(alarmPlan(fresh,clock,zone).due.isEmpty())
        val old = copy(emptyList())
        val justAdded = refreshedAlarms(old,fresh,clock.plusSeconds(1),zone)
        assertTrue(alarmPlan(justAdded,clock.plusSeconds(2),zone).due.isEmpty())
        val after = copy(listOf(alarm),alarmPlan(copy(listOf(alarm)),clock,zone).fired)
        val changed = fresh.with("entries" to row("1" to row("remind" to -530)))
        assertTrue(alarmPlan(refreshedAlarms(after,changed,clock.plusSeconds(4),zone),clock.plusSeconds(5),zone).due.isEmpty())
    }
    @Test fun setElsewhereWhileThisPhoneWasAwayStillTells() {
        val old = copy(emptyList())
        fun fresh(set: Instant) = copy(listOf(alarm)).with("entries" to row("1" to row("remind" to -540,"updated_at" to set)))
        val now = clock.plusSeconds(600)
        assertEquals(1,alarmPlan(refreshedAlarms(old,fresh(clock.minusSeconds(300)),now,zone),now,zone).due.size)
        assertEquals(0,alarmPlan(refreshedAlarms(old,fresh(clock.plusSeconds(300)),now,zone),now,zone).due.size)
    }
    @Test fun twoHoursAsleepOneNoticeWithTime() {
        val visit = alarm.with("start" to clock.plusSeconds(1800))
        val before = copy(listOf(visit))
        val now = clock.plusSeconds(7200)
        val plan = alarmPlan(refreshedAlarms(before,before,now,zone),now,zone)
        val ring = plan.due.single()
        assertEquals("9:30 AM, in 30 min",ring.text(clock,zone,"h:mm a"))
        assertEquals("Was at 09:30",ring.text(now,zone,"HH:mm"))
        assertEquals("Now, 09:30",ring.text(ring.start,zone,"HH:mm"))
        assertTrue(alarmPlan(copy(listOf(visit),plan.fired),now,zone).due.isEmpty())
        assertEquals("Today",alarmPlan(copy(listOf(alarm)),clock,zone).due.single().text(clock,zone,"HH:mm"))
    }
    @Test fun noticeNamesTheDay() {
        fun text(start: String, now: String = "2026-12-28T10:00:00+07:00") = alarmPlan(copy(listOf(alarm.with(
            "start" to start,"remind_at" to now))),now.moment(),zone).due.single().text(now.moment(),zone,"h:mm a")
        assertEquals("Tomorrow, 10:00 AM",text("2026-12-29T10:00:00+07:00"))
        assertEquals("Thu 31 Dec, 10:00 AM",text("2026-12-31T10:00:00+07:00"))
        assertEquals("11:30 AM, in 1 h 30 min",text("2026-12-28T11:30:00+07:00"))
        assertEquals("8:00 AM, in 10 h",text("2026-12-29T08:00:00+07:00","2026-12-28T22:00:00+07:00"))
        assertEquals("10:10 AM, in 10 min",text("2026-12-28T10:10:00+07:00"))
        assertEquals("Now, 10:00 AM",text("2026-12-28T10:00:00+07:00"))
    }
    @Test fun newerCopyKeepsWhatAgentsDidThatDay() {
        val day = LocalDate.of(2026,12,28)
        val entry = row("id" to "d","kind" to "entry","title" to "Dentist","start" to "2026-12-28T16:00:00+07:00")
        val run = row("id" to "r","kind" to "run","title" to "Plan","state" to "finished","start" to "2026-12-28T08:00:00+07:00")
        val copy = row("from" to day,"to" to day.plusDays(61),"items" to JsonArray(listOf(entry)))
        val page = row("items" to JsonArray(listOf(run,entry.with("start" to "2026-12-28T14:00:00+07:00"))),"earlier" to row("finished" to 1))
        val shown = copy.cachedDay(day,zone,emptyList(),page)
        assertEquals(setOf(entry,run),shown.items("items").toSet())
        assertEquals(1,shown.obj("earlier").num("finished"))
    }
}
