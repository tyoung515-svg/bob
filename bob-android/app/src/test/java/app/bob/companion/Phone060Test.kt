package app.bob.companion

import app.bob.companion.link.*
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test

class Phone060Test {
    // The made-up data of the form that server, PC and phone share.
    private val sample = Json.parseToJsonElement(javaClass.getResource("/changes.json")!!.readText()).jsonObject
    private val chat = sample.obj("list").str("conversation_id")
    private fun record(name: String) = sample.obj("list").items("replies").single { it.str("reply") == "req-$name" }

    private inner class Fake {
        var online = true
        var list = sample.obj("list")
        var press: suspend () -> RowData = { sample.obj("presses").obj("undo_all_back").obj("answer") }
        val asked = mutableListOf<Pair<String,RowData>>()
        val ids get() = asked.map { it.second.str("approval_id") }
        var fail: Exception? = null
        val store = ChangeStore(CoroutineScope(SupervisorJob()+Dispatchers.Unconfined),{ online },100) { path,body,_ ->
            asked += path to body
            fail?.let { throw it }
            val id = body.str("approval_id")
            when {
                path == "/api/builder/approve" -> press()
                id.startsWith("changes-") -> list
                id.startsWith("change-") -> sample.obj("records").obj(id)
                else -> sample.obj("lines").obj(id)
            }
        }
    }

    @Test fun theListOfAChatComesThroughTheAddressOfTheCards() {
        val fake = Fake()
        fake.store.read(chat)
        assertEquals("/api/builder/approval.get" to row("contract_version" to 2,"approval_id" to "changes-$chat"),fake.asked.single())
        assertEquals(8,fake.store.replies(chat).size)
        assertEquals("Family budget",fake.store.project(chat))
        // The answer for another chat, or a card, is not a list of this one.
        val other = Fake().apply { list = list.with("conversation_id" to "other") }
        other.store.read(chat)
        assertTrue(other.store.replies(chat).isEmpty())
    }

    @Test fun aBobThatIsNotUpdatedShowsNothingAndABrokenConnectionKeepsTheList() = runBlocking {
        val fake = Fake()
        fake.store.read(chat)
        fake.fail = java.io.IOException()
        delay(150)
        fake.store.read(chat)
        assertEquals(8,fake.store.replies(chat).size)
        fake.fail = GatewayError(404,"approval_not_found")
        delay(150)
        fake.store.read(chat)
        assertTrue(fake.store.replies(chat).isEmpty())
    }

    @Test fun manyStepsAskOnceAndThenOnceMore() = runBlocking {
        val fake = Fake()
        repeat(20) { fake.store.read(chat) }
        assertEquals(1,fake.asked.size)
        withTimeout(3000) { while (fake.asked.size < 2) delay(20) }
        delay(300)
        assertEquals(2,fake.asked.size)
    }

    @Test fun theUndoButtonComesAlsoWhenTheRecordIsLate() = runBlocking {
        val fake = Fake()
        fake.store.read(chat,ended = true)
        assertTrue(fake.store.replies(chat).any { it.flag("running") })
        delay(150)
        fake.list = fake.list.with("replies" to JsonArray(fake.list.items("replies").map { it.with("running" to false) }))
        withTimeout(3000) { while (fake.store.replies(chat).any { it.flag("running") }) delay(20) }
        val asked = fake.asked.size
        delay(400)
        assertEquals(asked,fake.asked.size)
        // It does not go on for ever.
        val stuck = Fake()
        stuck.store.read(chat,ended = true)
        delay(800)
        assertEquals(4,stuck.asked.size)
    }

    @Test fun onePressSendsTheIdOfBobAndReadsTheListAgain() = runBlocking {
        val fake = Fake()
        val gate = CompletableDeferred<Unit>()
        val answer = fake.press
        fake.press = { gate.await(); answer() }
        val reply = record("one")
        fake.store.press(chat,reply.str("undo"))
        // A second tap while Bob works on the first does nothing.
        fake.store.press(chat,reply.str("undo"))
        assertEquals(reply.str("undo"),fake.store.busy)
        gate.complete(Unit)
        withTimeout(3000) { while (fake.store.busy.isNotEmpty()) delay(10) }
        assertEquals(listOf(reply.str("undo"),"changes-$chat"),fake.ids)
        val (path,body) = fake.asked.first()
        assertEquals("/api/builder/approve",path)
        assertEquals(setOf("contract_version","approval_id","decision","request_key"),body.keys)
        assertEquals("allow_once",body.str("decision"))
        assertEquals("budget.py is back as it was.",fake.store.said[reply.id()])
        fake.store.press(chat,reply.str("undo") + "-0")
        assertNotEquals(body.str("request_key"),fake.asked.last { it.first == path }.second.str("request_key"))
        assertEquals("budget.py is back as it was.",fake.store.said[reply.id()])
    }

    @Test fun whatBobAnswersIsShownInHisWords() {
        fun said(answer: RowData? = null, error: Exception? = null): String {
            val fake = Fake()
            fake.press = { error?.let { throw it }; answer!! }
            fake.store.press(chat,"undo-" + "a".repeat(32))
            assertEquals("",fake.store.busy)
            return fake.store.said.getValue("a".repeat(32))
        }
        for (name in listOf("undo_some_stay","refused","cut_off","bring_it_back")) {
            val answer = sample.obj("presses").obj(name).obj("answer")
            assertEquals(answer.obj("result").str("detail"),said(answer))
        }
        assertEquals("This device can’t do that. Use your computer.",said(error = GatewayError(403,"channel_not_allowed","x")))
        assertEquals("Bob has no record of this any more.",said(error = GatewayError(404,"approval_not_found")))
        assertEquals("The connection was lost. Look at the files before you press again.",said(error = java.io.IOException()))
        // Without a connection nothing leaves the phone.
        val away = Fake().apply { online = false }
        away.store.press(chat,record("one").str("undo"))
        assertTrue(away.asked.isEmpty())
    }

    @Test fun theLineStandsUnderTheLastMessageOfItsReply() {
        fun message(id: String, request: String, mine: Boolean = false) = Message(id,mine,1,id = id,request = request)
        val one = record("one")
        val two = record("kinds")
        val rows = listOf(message("a","req-one",true),message("b","req-one"),message("answer","req-one",true),message("c","req-one"),
            message("d","req-kinds",true),message("e","",false))
        assertEquals(mapOf(3 to one,4 to two),rows.changesAt(listOf(two,one,record("since"))))
        // A reply that still runs has its line in the part that grows.
        assertEquals(mapOf(3 to one),rows.changesAt(listOf(two,one),"req-kinds"))
        assertTrue(rows.changesAt(listOf(one.with("reply" to ""))).isEmpty())
    }

    @Test fun onlyStepsThatCanChangeAFileAskForTheList() {
        for (tool in listOf("fs_write","fs_edit","fs_delete","fs_move","shell_run","checkpoint_restore","pc_edit","pc.write")) assertTrue(tool,changesFiles(tool))
        for (tool in listOf("fs_read","fs_list","fs_search","web_search","task_finish","")) assertFalse(tool,changesFiles(tool))
    }

    private fun lines(name: String, n: Int) = diffLines(sample.obj("lines").obj("lines-${record(name).id()}-$n").str("diff"))
    private fun List<DiffLine>.kinds() = joinToString("") { it.kind.toString() }

    @Test fun theLinesAreReadFromTheDiff() {
        val budget = lines("one",0)
        assertEquals(5,budget.count { it.kind == '+' })
        assertEquals(DiffLine('-',"    return a"),budget.single { it.kind == '-' })
        assertEquals("def total(rows):",budget.first().text)
        assertEquals("+++++",lines("kinds",0).kinds())
        assertEquals("--",lines("kinds",1).kinds())
        assertTrue(lines("kinds",2).isEmpty())
        // Names of the file are left out, and lines that only look like them are not.
        val tricky = diffLines("--- a/x\n+++ b/x\n@@ -3,2 +3,2 @@ def f\n--- old\n+++ new\n same\n@@ -20 +20 @@\n-\ta\r\n+\tb\n\\ No newline at end of file\n")
        assertEquals("@-+ @-+\\",tricky.kinds())
        assertEquals(listOf("Line 3","-- old","++ new","same","Line 20","    a","    b"),tricky.dropLast(1).map { it.text })
    }

    @Test fun aLineCannotHideWhatItSaysOrFillTheMemory() {
        assertEquals("x \\u{202e}y",diffLines("@@ -0,0 +1 @@\n+x \u202Ey\n").single().text)
        assertEquals(2002,diffLines("@@ -0,0 +1 @@\n+" + "x".repeat(200_000) + "\n").single().text.length)
        assertTrue(diffLines("").isEmpty())
    }
}
