package app.bob.companion

import app.bob.companion.look.*
import app.bob.companion.link.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test
import java.time.*

class WorkFixTest {
    private class Fake : WorkLink {
        override var online = true
        override var role = "approve"
        val vault = mutableMapOf<String,RowData>()
        val writes = mutableListOf<Triple<String,String,RowData?>>()
        var respond: suspend (String,RowData?) -> RowData = { _,_ -> row("change_id" to 1) }
        override suspend fun call(path:String, method:String, body:RowData?): RowData {
            if (method!="GET") writes += Triple(path,method,body)
            return respond(path,body)
        }
        override suspend fun save(name: String, data: RowData) { vault[name] = data }
    }
    private val scope = CoroutineScope(SupervisorJob()+Dispatchers.Unconfined)
    private val fake = Fake()
    private fun store(saved: RowData = empty) = WorkStore(SampleBob(scope),scope,saved,fake)
    private val today = LocalDate.of(2026,12,28)
    private val zone = ZoneId.of("Asia/Jakarta")
    private val at = today.atTime(10,37).atZone(zone)
    private val entry = row("type" to "calendar","original" to empty)
    private val f = entry.initialFields(today,at).with("title" to " Dentist ")
    private val task = row("id" to "a","kind" to "task","title" to "Bread","start" to today)
    @Test fun lateOffersAndSavedDuplicates() {
        val page = row("items" to JsonArray(listOf(task,task)))
        val w = store(row("offers" to strings(listOf("today")),"pages" to row("/projects" to page)))
        w.connected(null)
        assertEquals(listOf("today"),w.available.value)
        assertEquals(listOf(task),w.pages["/projects"]!!.items("items"))
        w.connected(emptyList())
        assertTrue(w.available.value.isEmpty())
    }
    @Test fun changedPagesRetryAndDedupe() = runBlocking {
        var calls = 0
        fake.respond = { path,_ ->
            calls++
            val first = path.endsWith("offset=0")
            val start = if (first) 0 else 99
            val end = if (first) 100 else 130
            row("items" to JsonArray((start until end).map { row("id" to "p$it") }),
                "stamp" to calls,"total" to if (first) 130 else 131)
        }
        val page = store().readAll("/projects")
        assertEquals(6,calls)
        assertEquals(130,page.items("items").size)
    }
    @Test fun savedCreateRetriedThenPatchOnlyCorrection() {
        val w = store()
        w.edit("calendar")
        val form = w.editor!!
        fake.respond = { _,body ->
            if (fake.writes.size==1) error("lost")
            row("item" to body!!.with("revision" to 99),"change_id" to 31)
        }
        w.draft(form,f)
        w.saveForm(form,f)
        assertTrue(w.pending.isNotEmpty())
        assertEquals(w.pending,fake.vault["workStep"]!!.obj("pending"))
        w.draft(form,f.with("title" to "Dentist with Anna"))
        w.retry()
        assertEquals(3,fake.writes.size)
        assertEquals(fake.writes[0],fake.writes[1])
        assertEquals(Triple("/calendar/"+form.id(),"PATCH",row("title" to "Dentist with Anna","revision" to 99)),fake.writes[2])
        assertNull(w.editor)
        assertTrue(w.drafts.isEmpty())
    }
    @Test fun otherConfirmationDoesNotCloseFormAndRefusalRollsBackTick() {
        val w = store()
        w.edit("calendar")
        val form = w.editor
        w.tick(task,false)
        assertEquals(row("done" to true),fake.writes.first().third)
        assertSame(form,w.editor)
        fake.respond = { _,_ -> throw GatewayError(403,"denied","No change.") }
        w.tick(task,true)
        assertTrue(w.checking.isEmpty())
        assertEquals("No change.",w.message)
        assertSame(form,w.editor)
    }
    @Test fun lateTaskCannotOverwriteNewEntry() {
        val response = CompletableDeferred<RowData>()
        fake.respond = { _,_ -> response.await() }
        val w = store()
        w.editTask(task)
        assertTrue(w.editor!!.flag("loading"))
        w.edit("calendar")
        val form = w.editor!!
        w.draft(form,f)
        response.complete(row("items" to JsonArray(listOf(task)),"total" to 1))
        assertEquals(form,w.editor)
        assertEquals(f,w.drafts[form.draftKey()])
    }
    @Test fun formValuesAndDraftIsolation() {
        assertEquals("11:00",f.str("time"))
        assertEquals("Dentist",entry.fields(f).str("title"))
        assertEquals(60,entry.fields(f).num("minutes"))
        val all = f.with("timed" to false,"amount" to "9","after" to true,"unit" to 60)
        assertEquals(-540,entry.fields(all).num("remind"))
        assertEquals(0,entry.fields(all).num("minutes"))
        assertEquals("That morning, 9 AM",reminderText(-540,true))
        assertEquals("Every year",repeatText("monthly",12))
        assertEquals("Every 3 weeks",repeatText("weekly",3))
        assertEquals("45 min before",reminderText(45,false))
        assertEquals("A B","A\r\nB".oneLine())
        assertEquals(setOf("team","task"),entry.formErrors(f.with("agent" to true)).keys)
        assertNotEquals(row("type" to "tasks","project" to "a").draftKey(),row("type" to "tasks","project" to "b").draftKey())
    }
    @Test fun monthTimeAndSavedSearch() {
        val early = task.with("id" to "early","start" to at.toInstant(),"kind" to "entry","title" to "Lesson")
        val late = early.with("id" to "late","start" to at.plusHours(5).toInstant())
        val finished = early.with("id" to "run","state" to "failed")
        assertEquals(listOf(task,early,late,finished),listOf(finished,late,task,early).clockOrder())
        val copy = row("from" to today,"to" to today.plusDays(61),"entries" to row("early" to row("notes" to "Swim","repeat" to "weekly")),
            "items" to JsonArray(listOf(early.with("start" to at.plusWeeks(1).toInstant()),early)))
        val found = calendarSearch(copy,empty,emptyList(),"SWIM",today,zone).single()
        assertEquals(today.toString(),found.str("day"))
        assertEquals("every week",found.str("description"))
        assertEquals(1,copy.cachedDay(today.plusWeeks(1),zone,emptyList()).items("items").size)
        assertTrue(copy.cachedDay(today.minusDays(1),zone,emptyList()).flag("missing"))
    }
    @Test fun firstLetterSurvivesKillAndCannotLeaveBeforeChat() {
        var saved = JsonArray(emptyList())
        val a = Outbox(saved) { saved = it }
        a.edit("new","Garden")
        a.startChat("new","id","builder","project","board","Garden")
        val b = Outbox(saved) { saved = it }
        assertNull(b.next())
        assertNull(b.draft("new"))
        assertEquals("board",b.pendingChats().single().createTab)
        b.created("id")
        val c = Outbox(saved) {}
        assertEquals("Garden",c.next()!!.str("content"))
        assertNull(c.next())
    }
    @Test fun enterOnlyForEmptySuggestedBox() {
        assertTrue(acceptLineBreak("","\n",true,true,false))
        assertFalse(acceptLineBreak("","\n",true,true,true))
        assertFalse(acceptLineBreak("","\n",true,false,false))
        assertFalse(acceptLineBreak("A","A\n",true,true,false))
        assertFalse(acceptLineBreak("","\n\n",true,true,false))
        assertFalse(acceptLineBreak("","a",true,true,false))
    }
    @Test fun textPiecesAndIncompleteUnicode() {
        assertEquals(listOf(""),textRows(byteArrayOf(),false))
        val rows = textRows(("a".repeat(1999)+"🌱"+"b".repeat(5000)).toByteArray(),false)!!
        assertTrue(rows.all { it.length<=2000 && !it.last().isHighSurrogate() })
        val bytes = "a🌱".toByteArray().copyOf(3)
        assertNull(textRows(bytes,false))
        assertEquals(listOf("a"),textRows(bytes,true))
    }
    @Test fun projectLateDoneAndRenameUndo() {
        val p = row("name" to "House","id" to "1","due" to LocalDate.now().minusDays(1))
        assertTrue(p.dueDate().startsWith("Late, "))
        assertEquals("",p.with("board_column" to "done").dueDate())
        val w = store()
        w.edit("projects",p)
        val form = w.editor!!
        w.saveForm(form,form.initialFields(today).with("title" to "Garden"))
        assertEquals(row("name" to "Garden"),fake.writes.first().third)
        w.undo(w.undo)
        assertEquals(row("name" to "House"),fake.writes.last().third)
    }
    @Test fun returnFromMonthAndReselectToday() {
        val w = store()
        w.selected = LocalDate.now().plusMonths(2)
        w.month = true
        w.goToday()
        assertFalse(w.month)
        assertEquals(LocalDate.now(),w.selected)
        assertEquals(0,w.scrollNow)
        w.goToday()
        assertEquals(1,w.scrollNow)
    }
    @Test fun lostAnswerReopenedAfterRestartUsesSameId() {
        val w = store()
        w.edit("calendar")
        val first = w.editor!!
        w.draft(first,f)
        fake.respond = { _,_ -> error("lost") }
        w.saveForm(first,f)
        val restored = store(row("drafts" to JsonObject(w.drafts.toMap()),"pending" to fake.vault.getValue("workStep")["pending"]))
        restored.edit("calendar")
        val form = restored.editor!!
        assertNotEquals(first["form"],form["form"])
        assertEquals(f,restored.drafts[form.draftKey()])
        restored.draft(form,f.with("title" to "Dentist Anna"))
        fake.respond = { _,body -> row("item" to body!!.with("revision" to 37),"change_id" to 203) }
        restored.retry()
        assertEquals(fake.writes[0],fake.writes[1])
        assertEquals("/calendar/"+first.id(),fake.writes[2].first)
        assertEquals(row("revision" to 37,"title" to "Dentist Anna"),fake.writes[2].third)
        assertNull(restored.editor)
    }
    @Test fun incomingNoticeLeavesDraftAndClosesOldSheets() {
        val w = store()
        w.edit("calendar")
        val form = w.editor!!
        w.draft(form,f)
        w.file = task
        w.preview = task
        w.move = task
        w.detail = task
        w.run = task
        w.leaveSheets()
        assertTrue(listOf(w.editor,w.run,w.file,w.preview,w.move,w.detail).all { it==null })
        assertEquals(f,w.drafts[form.draftKey()])
    }
    @Test fun offlineCannotSaveOrTick() {
        val w = store()
        w.edit("calendar")
        val form = w.editor!!
        w.draft(form,f)
        fake.online = false
        w.tick(task,false)
        w.saveForm(form,f)
        assertTrue(fake.writes.isEmpty())
        assertTrue(w.checking.isEmpty())
        assertEquals(form,w.editor)
        assertEquals(f,w.drafts[form.draftKey()])
    }
    @Test fun cachedCalendarIncludesNonRingingEntriesAndTasks() = runBlocking {
        val copy = row("from" to today,"to" to today.plusDays(61),"items" to JsonArray(listOf(task.with(
            "id" to "lesson","kind" to "entry","start" to today.plusDays(1)))))
        val w = store()
        w.keepCalendar(copy)
        val day = fake.vault.getValue("calendarCopy").cachedDay(today.plusDays(1),zone,listOf(task.with("due" to today.plusDays(1))))
        assertEquals(setOf("lesson","a"),day.items("items").map { it.id() }.toSet())
    }
    private val dentist = row("id" to "d","title" to "Dentist","start" to "2026-12-28T14:00:00+07:00","zone" to "Asia/Jakarta",
        "minutes" to 60,"repeat" to "none","every" to 1,"until" to null,"remind" to 30,"notes" to "","who" to "person","agent" to null,
        "project_id" to null,"conversation_id" to null,"revision" to 7)
    private fun WorkStore.type(vararg f: Pair<String,Any?>) = editor!!.let { form ->
        draft(form,(drafts[form.draftKey()] ?: form.initialFields(selected)).with(*f))
    }
    private fun WorkStore.save() = editor!!.let { saveForm(it,drafts[it.draftKey()] ?: it.initialFields(selected)) }
    @Test fun returnedTextLeavesChangesMadeElsewhere() {
        val w = store()
        w.edit("calendar",dentist)
        w.type("notes" to "Bring letter")
        w.leaveSheets()
        val moved = dentist.with("title" to "Dr Lee","start" to "2026-12-28T16:00:00+07:00","revision" to 9)
        // Also after Bob was restarted.
        val next = store(row("drafts" to JsonObject(w.drafts.toMap())))
        next.edit("calendar",moved)
        val shown = next.drafts.getValue("calendar:d")
        assertEquals(listOf("Dr Lee","16:00","Bring letter"),listOf("title","time","notes").map(shown::str))
        next.save()
        assertEquals(Triple("/calendar/d","PATCH",row("notes" to "Bring letter","revision" to 9)),fake.writes.single())
    }
    @Test fun sameFieldChangedTwiceIsAskedAndClearShowsTheNewOne() {
        val w = store()
        w.edit("calendar",dentist)
        w.type("title" to "Dentist at 2")
        w.leaveSheets()
        val renamed = dentist.with("title" to "Dr Lee","revision" to 9)
        w.edit("calendar",renamed)
        fake.respond = { _,_ -> throw GatewayError(409,"changed","",row("item" to renamed)) }
        w.save()
        assertEquals(row("title" to "Dentist at 2","revision" to 7),fake.writes.single().third)
        assertEquals(renamed,w.conflict)
        fake.respond = { _,body -> row("item" to renamed.with(*body!!.toList().toTypedArray()),"change_id" to 3) }
        w.useMine()
        assertEquals(row("title" to "Dentist at 2","revision" to 9),fake.writes.last().third)
        assertTrue(w.drafts.isEmpty())
        w.edit("calendar",dentist)
        w.type("title" to "Dentist at 2")
        w.leaveSheets()
        w.edit("calendar",renamed)
        w.startOver(w.editor!!)
        assertEquals("Dr Lee",w.editor!!.initialFields(today).str("title"))
        assertTrue(w.drafts.isEmpty())
    }
    @Test fun lostChangeThatArrivedIsNotAskedAbout() {
        val w = store()
        w.edit("calendar",dentist)
        w.type("title" to "Dr Lee")
        fake.respond = { _,_ -> error("lost") }
        w.save()
        w.dismiss()
        w.leaveSheets()
        w.edit("calendar",dentist.with("title" to "Dr Lee","revision" to 8))
        assertEquals("8",w.editor!!.obj("original").id("revision"))
        assertTrue(w.drafts.isEmpty())
    }
    @Test fun returnedTaskTextLeavesNewDate() {
        val bread = task.with("due" to "2026-12-31","revision" to 4,"notes" to "")
        val w = store(row("pages" to row("/tasks" to row("items" to JsonArray(listOf(bread))))))
        fake.online = false
        w.editTask(bread)
        w.type("notes" to "Rye")
        w.leaveSheets()
        fake.online = true
        fake.respond = { _,_ -> row("items" to JsonArray(listOf(bread.with("due" to "2027-01-04","revision" to 5))),"total" to 1) }
        w.editTask(bread)
        w.save()
        assertEquals(row("notes" to "Rye","revision" to 5),fake.writes.single().third)
    }
    // Bob answers a repeated id with the item as it is. Only the very same request gets its change_id again.
    private val kept = linkedMapOf<String,RowData>()
    private val changes = mutableMapOf<RowData,Int>()
    private var loseAnswer = false
    private fun likeBob() { fake.respond = { path,body ->
        val id = body?.id().orEmpty().ifEmpty { path.substringAfterLast('/') }
        if (kept[id]?.flag("deleted")==true) throw GatewayError(409,"id_taken","This was added before and then deleted. Add it again as a new one.")
        val new = id !in kept
        if (new) kept[id] = body!!.with("title" to body.str("title"),"done_at" to null,"revision" to kept.size + 1)
        else if ("revision" in body!!) kept[id] = kept.getValue(id).with(*body.toList().toTypedArray())
        if (new || "revision" in body!!) changes[body!!] = changes.size + 1
        if (loseAnswer) { loseAnswer = false; error("lost") }
        row("item" to kept[id],"change_id" to changes[body])
    } }
    private fun titles() = kept.values.filterNot { it.flag("deleted") }.map { it.str("title") }
    @Test fun correctionAfterDismissedLostAnswerIsSaved() {
        for (kind in listOf("calendar","tasks")) {
            kept.clear()
            fake.writes.clear()
            likeBob()
            val w = store()
            w.edit(kind)
            w.type("title" to "Paint")
            loseAnswer = true
            w.save()
            assertTrue(w.pending.isNotEmpty())
            w.dismiss()
            w.type("title" to "Paint white")
            w.save()
            assertEquals(listOf("Paint white"),titles())
            assertEquals(row("title" to "Paint white","revision" to 1),fake.writes.last().third)
            assertNull(w.editor)
            assertTrue(w.drafts.isEmpty())
        }
    }
    @Test fun newItemIsSavedOnceEvenWhenBobTidiesIt() {
        val w = store()
        fake.respond = { _,body -> row("item" to body!!.with("title" to "paint","revision" to 1),"change_id" to 5) }
        w.edit("calendar")
        w.type("title" to "Paint")
        w.save()
        assertEquals(1,fake.writes.size)
        assertEquals("5",w.undo.id("change_id"))
    }
    @Test fun lostProjectNameIsCorrected() {
        val w = store()
        fake.respond = { _,_ -> error("lost") }
        w.edit("projects")
        w.type("title" to "Kitchen")
        w.save()
        w.dismiss()
        w.type("title" to "Kitchen floor")
        fake.respond = { _,body -> row("id" to "p","name" to if (fake.writes.size==2) "Kitchen" else body!!.str("name")) }
        w.save()
        assertEquals(3,fake.writes.size)
        assertEquals(row("name" to "Kitchen floor"),fake.writes.last().third)
        // Shown on the Board already: the next one does not rename it.
        fake.respond = { _,_ -> error("lost") }
        w.edit("projects")
        w.type("title" to "Shed")
        w.save()
        w.dismiss()
        w.pages["/projects"] = row("items" to JsonArray(listOf(row("id" to w.editor!!.id(),"name" to "Shed"))))
        w.leaveSheets()
        w.edit("projects")
        assertTrue(w.drafts.isEmpty())
    }
    @Test fun lostTextComesBackWithTheSameId() {
        likeBob()
        val w = store()
        w.edit("calendar")
        w.type("title" to "Bulbs")
        loseAnswer = true
        w.save()
        w.dismiss()
        val id = w.editor!!.id()
        w.leaveSheets()
        // The phone has not read the day again yet: the text is back and is not added twice.
        w.edit("calendar")
        assertEquals(id,w.editor!!.id())
        assertEquals("Bulbs",w.drafts.getValue("calendar:new").str("title"))
        w.save()
        assertEquals(listOf("Bulbs"),titles())
        // The day shows it already: a new form is empty, and the next entry does not replace the first one.
        w.edit("calendar")
        assertNotEquals(id,w.editor!!.id())
        w.type("title" to "Paint")
        loseAnswer = true
        w.save()
        w.dismiss()
        w.leaveSheets()
        w.calendarCopy = row("entries" to JsonObject(kept))
        w.edit("calendar")
        assertTrue(w.drafts.isEmpty())
        w.type("title" to "Milk")
        w.save()
        assertEquals(listOf("Bulbs","Paint","Milk"),titles())
    }
    @Test fun clearedTextDoesNotReplaceTheSavedOne() {
        likeBob()
        val w = store()
        w.edit("calendar")
        w.type("title" to "Paint")
        loseAnswer = true
        w.save()
        w.dismiss()
        w.leaveSheets()
        w.edit("calendar")
        w.startOver(w.editor!!)
        w.type("title" to "Milk")
        w.save()
        assertEquals(listOf("Paint","Milk"),titles())
    }
    @Test fun deletedMeanwhileCanBeAddedAgain() {
        likeBob()
        val w = store()
        w.edit("calendar")
        w.type("title" to "Paint")
        loseAnswer = true
        w.save()
        w.dismiss()
        val id = w.editor!!.id()
        kept[id] = kept.getValue(id).with("deleted" to true)
        w.save()
        assertEquals("This was added before and then deleted. Add it again as a new one.",w.message)
        assertTrue(w.pending.isEmpty())
        assertNotEquals(id,w.editor!!.id())
        assertEquals("Paint",w.drafts.getValue("calendar:new").str("title"))
        // Closing the form in between changes nothing.
        w.leaveSheets()
        w.edit("calendar")
        w.save()
        assertEquals(listOf("Paint"),titles())
        assertNull(w.editor)
    }
}
