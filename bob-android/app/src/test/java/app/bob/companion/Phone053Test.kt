package app.bob.companion

import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test
import java.time.*

class Phone053Test {
    private val zone = ZoneId.of("Asia/Jakarta")
    private val day = LocalDate.parse("2026-12-29")
    private val entry = row("id" to "camp","title" to "Camp","start" to "2026-12-29T08:00:00+07:00",
        "zone" to zone.id,"minutes" to 3420,"repeat" to "weekly","who" to "person")
    private val form = row("type" to "calendar","original" to entry)
    private val fields = form.initialFields(day)
    private val task = row("id" to "pots","title" to "Paint pots","due" to null,"project_id" to null)
    private val linked = task.with("id" to "red","project_id" to "p","conversation_id" to "c","done_at" to "yesterday")

    @Test fun changingEndKeepsDayAndMovingStartKeepsLength() {
        val edited = form.changeEnd(fields,time = LocalTime.of(15,0))
        assertEquals(3300,form.fields(edited).num("minutes"))
        assertEquals(day.plusDays(3),form.endOf(edited.with("date" to day.plusDays(1))).toLocalDate())
        val overnight = fields.with("time" to "23:30","minutes" to 90)
        assertEquals(60,form.changeEnd(overnight,time = LocalTime.of(0,30)).num("minutes"))
    }

    @Test fun endDayAndLimit() {
        assertNotNull(form.formErrors(fields.with("minutes" to -1))["end"])
        assertTrue(form.formErrors(form.changeEnd(fields,day,LocalTime.of(8,0))).isEmpty())
        val week = form.changeEnd(fields,day.plusWeeks(1),LocalTime.of(8,0))
        assertEquals(10080,week.num("minutes"))
        assertTrue(form.formErrors(week).isEmpty())
        assertNotNull(form.formErrors(form.changeEnd(week,time = LocalTime.of(8,1)))["end"])
        assertNotNull(form.formErrors(form.changeEnd(fields,day.minusDays(1)))["end"])
    }

    @Test fun allDayWarnsBeforeShorteningAndRestores() {
        val all = fields.with("timed" to false)
        assertTrue(form.firstDayOnly(all))
        assertFalse(form.firstDayOnly(fields))
        assertFalse(form.firstDayOnly(all.with("minutes" to 60)))
        assertEquals(0,form.fields(all).num("minutes"))
        assertEquals(3420,form.fields(all.with("timed" to true)).num("minutes"))
    }

    private val repeatDay = day.plusWeeks(1)
    private val occurrence = entry.occurrences(repeatDay,repeatDay,zone).single().with("id" to "camp","kind" to "entry")
    private val calendar = row("items" to JsonArray(listOf(occurrence)),"entries" to row("camp" to entry))
    private fun ring(id: String, seconds: Long = 0): Ring {
        val start = occurrence.str("start").moment()
        return Ring(id,id,start.plusSeconds(seconds),id,start,repeatDay,false,"")
    }

    @Test fun reminderOpensOccurrenceOverDayAndKeepsOtherDraft() {
        val scope = CoroutineScope(Dispatchers.Unconfined)
        val w = WorkStore(SampleBob(scope),scope)
        w.edit("tasks")
        val other = w.editor!!
        w.draft(other,other.initialFields(day).with("title" to "Half written"))
        w.month = true
        w.calendarCopy = Json.parseToJsonElement(calendar.toString()).jsonObject
        w.leaveSheets()
        w.openReminder(ring("camp").target)
        assertEquals(repeatDay,w.selected)
        assertFalse(w.month)
        assertEquals(entry,w.editor?.obj("original"))
        assertEquals(repeatDay.toString(),w.editor?.str("occurrence"))
        w.leaveSheets()
        assertEquals(repeatDay,w.selected)
        assertEquals("Half written",w.drafts[other.draftKey()]?.str("title"))
        w.openReminder(ring("gone").target)
        assertNull(w.editor)
        assertTrue(w.message.isNotBlank())
        w.pages[todayPath(repeatDay)] = calendar.with("readAt" to 1000)
        w.calendarCopy = calendar.with("items" to JsonArray(emptyList()),"from" to repeatDay,"to" to repeatDay,"readAt" to 10000)
        assertTrue(w.useSavedCalendar(todayPath(repeatDay)))
        w.openReminder(ring("camp").target)
        assertNull(w.editor)
        assertTrue(w.message.isNotBlank())
    }

    @Test fun summaryKeepsChildrenAndOneSoundPerTime() {
        val due = listOf(ring("Camp"),ring("Dentist"),ring("Visit",60))
        val notices = reminderNotices(due)
        assertEquals(listOf(true,false,true),notices.map { it.sound })
        assertEquals(3,notices.map { it.tag }.distinct().size)
        val summary = reminderSummary(notices)
        assertEquals(listOf("Visit","Camp","Dentist"),summary!!.titles)
        assertEquals(repeatDay,summary.day)
        assertFalse(summary.autoCancel)
        assertEquals(listOf("Visit","Dentist"),reminderSummary(notices.drop(1))!!.titles)
        assertFalse(reminderNotices(listOf(ring("Extra")),notices).single().sound)
        val tomorrow = repeatDay.plusDays(1)
        assertEquals(tomorrow,reminderSummary(notices + notices.last().copy(day = tomorrow,at = due.last().at.plusSeconds(1)))?.day)
        assertNull(reminderSummary(emptyList()))
    }

    @Test fun noDateSectionAndAllTaskSearch() {
        val dated = task.with("id" to "later","due" to day.plusYears(1))
        val tasks = listOf(task,linked,dated)
        val hits = calendarSearch(empty,empty,tasks,"POTS",day,zone)
        assertEquals(setOf("pots","red","later"),hits.map { it.str("id") }.toSet())
        assertEquals(2,hits.count { it.str("day").isEmpty() })
        assertEquals(listOf(task),tasks.noDateTasks())
        assertTrue(listOf(task.with("done_at" to "today")).noDateTasks().isEmpty())
    }

    @Test fun boardFindsAndShowsEvenCompletedTask() {
        val p = row("id" to "p","name" to "Garden")
        val rows = listOf(task.with("project_id" to "p","title" to "Other"),linked)
        val matches = rows.boardMatches("POTS")
        assertTrue(p.matchesBoard("POTS",matches))
        assertEquals(listOf(linked),matches["p"])
        assertFalse(p.with("id" to "q").matchesBoard("POTS",matches))
        assertTrue(p.matchesBoard("gard",emptyMap()))
        assertTrue(rows.boardMatches("").isEmpty())
    }

    @Test fun linksFollowDraftForEditorsAndOriginalForReaders() {
        for (kind in listOf("tasks","calendar")) {
            val saved = (if (kind=="tasks") linked else entry.with("project_id" to "p","conversation_id" to "c"))
            val edited = row("type" to kind,"original" to saved).initialFields(day).with("project" to "new")
            val offers = listOf("projects.get")
            assertEquals(mapOf("Open project" to "project:new","Open chat" to "conversation:c"),saved.workLinks(edited,offers))
            assertEquals(mapOf("Open project" to "project:p","Open chat" to "conversation:c"),saved.workLinks(null,offers))
            assertTrue(saved.workLinks(edited.with("chat" to ""),emptyList()).isEmpty())
        }
    }

    @Test fun doneIsNotPastAndRunsStillCount() {
        val done = linked.with("kind" to "task","state" to "done")
        assertEquals(listOf("1 done"),earlierText(listOf(done),empty))
        assertEquals(listOf("1 done","1 past entry","2 runs finished","1 failed"),
            earlierText(listOf(done,occurrence.with("state" to "past")),row("finished" to 2,"failed" to 1)))
    }

    @Test fun readableLengthAndYear() {
        val annual = entry.with("repeat" to "monthly","every" to 12)
        assertEquals("until ${repeatDay.plusDays(2).shortDay()}, every year",annual.listNote(occurrence,zone))
        assertEquals("45 min",entry.with("minutes" to 45,"repeat" to "none").listNote(occurrence.with("end" to null),zone))
    }

    @Test fun offlineTimeIsTheCopyTime() {
        val at = day.atTime(14,17).atZone(zone).toInstant().toEpochMilli()
        assertEquals("Saved copy from 14:17",savedCopyText(at,day,zone,"HH:mm"))
    }
}
