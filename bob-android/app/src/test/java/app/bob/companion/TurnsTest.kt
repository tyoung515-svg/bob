package app.bob.companion

import app.bob.companion.link.*
import app.bob.companion.look.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test
import kotlin.random.Random

class TurnsTest {
    private var disk = JsonArray(emptyList())
    private fun start() = Outbox(disk) { disk = it }
    private fun Turns.send(chat: String): Target {
        enqueue(chat,"hello")
        val letter = take()!!
        return Target(letter.chat,letter.request)
    }

    @Test fun textMetadataAndWakeNotes() {
        val meta = buildJsonObject { put("request_id","abc"); put("steps",strings(listOf("Read a page"))) }
        for (value in listOf(meta,JsonPrimitive(meta.toString()))) {
            val row = buildJsonObject { put("role","user"); put("metadata",value) }.message()!!
            assertEquals("abc",row.request)
            assertEquals(listOf("Read a page"),row.steps)
        }
        assertNull(field("role",JsonPrimitive("system")).message())
        assertEquals("",preview("""{"events":[{"event_id":"abc"""))
        assertEquals("the photo page",preview("the **[photo](https://example.org)** _page_"))
    }

    @Test fun checkedHistoryOutranksAnErrorAndReconnect() {
        val q = start()
        val a = q.send("a")
        q.history("a",setOf(a.request))
        q.refused(a,"model_failed",0)
        assertTrue(start().entries.isEmpty())
        assertNull(start().take())
    }

    private fun Turns.first(text: String): Target {
        startChat("new:bar","phone","planner","garden","board",text)
        return Target("phone",pendingChats().single { it.text == text }.request)
    }

    @Test fun aNewChatMovesToTheIdBobGives() {
        val q = start()
        q.edit("new:bar","Plant beans")
        val first = q.first("Plant beans")
        assertNull(q.draft("new:bar"))
        q.enqueue("phone","And peas")
        q.edit("phone","half a wo")
        q.edit("other","stays")
        assertNull(q.take())
        q.created("phone","bob")
        val after = start()
        assertTrue(after.pendingChats().isEmpty())
        assertTrue(after.entries.none { it.chat == "phone" })
        assertEquals("half a wo",after.draft("bob")!!.text)
        assertEquals("stays",after.draft("other")!!.text)
        assertEquals(listOf("Plant beans","And peas"),after.display("bob",emptyList()).map { it.text })
        val sent = after.take()!!
        assertEquals("bob" to first.request,sent.chat to sent.request)
        assertEquals("Plant beans",sent.text)
    }

    @Test fun aNewChatKeepsItsOwnIdWhenBobAcceptsIt() {
        val q = start()
        val first = q.first("Plant beans")
        q.edit("phone","more")
        q.created("phone")
        assertEquals("more",start().draft("phone")!!.text)
        assertEquals(first,start().take()!!.let { Target(it.chat,it.request) })
    }

    @Test fun aRefusedNewChatCanBeRepeatedOrRemoved() {
        val q = start()
        val first = q.first("Plant beans")
        q.edit("phone","more")
        q.enqueue("other","hello")
        q.fail(first)
        assertEquals(Stage.Failed,start().pendingChats().single().stage)
        q.retry(first.request)
        assertEquals(Stage.Ready,start().pendingChats().single().stage)
        q.fail(first)
        q.forget("phone")
        assertEquals(listOf("other"),start().entries.map { it.chat })
        assertTrue(start().pendingChats().isEmpty())
    }

    @Test fun aHalfWrittenNewChatOpensAgainFromItsId() {
        for (project in listOf("","garden","a \"b\", [c]")) {
            val id = newChatId("board",project,"planner")
            val (tab,chat) = newChatFrom(id)!!
            assertEquals("board",tab)
            assertEquals(listOf(id,"planner",project),listOf(chat.id,chat.agent,chat.projectId))
        }
        for (id in listOf("","phone","3f0c1c0e-0000-4000-8000-000000000000","new:","new:[]","new:[\"board\"]","new:{}"))
            assertNull(id,newChatFrom(id))
    }

    @Test fun automaticRetryOnlyForTemporaryRefusals() {
        for (code in listOf("turn_storage_unavailable","concurrency_limit","connection_lost")) {
            val q = start()
            val a = q.send("a")
            q.refused(a,code,10)
            assertNull(start().take(now = 100))
            val r = start()
            assertEquals(a.request,r.take(now = 5010)!!.request)
            r.history("a",setOf(a.request))
        }
    }

    @Test fun rejectedDraftSurvivesKillAndResend() {
        val q = start()
        val a = q.send("a")
        q.refused(a,"archived",0)
        val after = start()
        assertEquals(Delivery.Failed,after.display("a",emptyList()).single().delivery)
        assertNull(after.take())
        after.retry(a.request)
        assertEquals(a.request,after.take()!!.request)
    }

    @Test fun refusalNeverOverwritesAnotherDraft() {
        val q = start()
        val a = q.send("a")
        q.edit("a","other")
        q.refused(a,"archived",0)
        val r = start()
        assertEquals("other",r.draft("a")!!.text)
        assertEquals(Delivery.Failed,r.display("a",emptyList()).single().delivery)
        r.retry(a.request)
        assertEquals(a.request,r.take()!!.request)
    }

    @Test fun taggedTurnsCanOverlapAndStopIndependently() {
        val q = start()
        val a = q.send("a")
        q.progress(q.route("a",a.request,"chunk")!!,100) { it.copy(text = "part") }
        val b = q.send("b")
        q.finish(q.route("b",b.request,"generation_stopped")!!)
        assertEquals("part",q.replies.getValue("a").text)
        assertFalse("b" in q.replies)
        assertNull(q.route("","unknown","error"))
    }

    @Test fun legacyFramesSerializeUntilFinishedEvenAfterHistory() {
        val q = start()
        val a = q.send("a")
        q.enqueue("a","later")
        q.enqueue("b","also")
        assertNull(q.take())
        q.progress(q.route("","","chunk")!!,100)
        q.history("a",setOf(a.request))
        assertNull(q.take())
        assertEquals(Delivery.Next,q.display("a",emptyList()).single().delivery)
        q.finish(q.route("","","message_complete")!!)
        assertEquals("later",q.take()!!.text)
    }

    @Test fun queuedRemainsVisibleUntilSaved() {
        val q = start()
        val a = q.send("a")
        q.queued(a)
        val r = start()
        assertEquals(Delivery.Next,r.display("a",emptyList()).single().delivery)
        assertNull(r.take())
        r.history("a",setOf(a.request))
        assertTrue(r.entries.isEmpty())
    }

    @Test fun staleClockTracksFramesNotRefreshes() {
        val q = start()
        val a = q.send("a")
        q.progress(a,1)
        q.progress(a,30_000)
        assertFalse(q.replies.getValue("a").stale(89999))
        assertTrue(q.replies.getValue("a").stale(90000))
        q.idle("a")
        assertTrue(q.replies.isEmpty())
    }

    @Test fun stepTiming() {
        val r = Reply("a",0).tool("pc.read","start",null,100).tool("pc.read","result",null,244)
            .tool("web_search","start",null,300).tool("web_search","result",87,400)
        assertEquals(listOf("Read a file on this PC","Searched the web"),r.steps.map { it.label() })
    }

    @Test fun onlyExplicitRemoval() {
        for (reason in listOf("Phone not allowed (code 403)","Phone removed (code 403)"))
            assertTrue(removedByOwner(reason))
        for (reason in listOf("Phone removed (code 0)","Phone not allowed","Cannot check phone access (code 403)",
            "something else (code 403)","not_allowed","Phone removed (code 4030)")) assertFalse(removedByOwner(reason))
    }

    @Test fun pagingAndTitleAndUnread() {
        val old = (1..250).map { Message("Note $it",false,it.toLong(),id = "$it") }
        val updated = mergeHistory(old,old.takeLast(49) + Message("new",false,251,id = "251"))
        assertEquals(251,updated.size)
        assertEquals(old.first(),updated.first())
        assertEquals("Day one",firstTitle("Day one\nDay two"))
        assertEquals("🌲".repeat(60),firstTitle("🌲".repeat(61)))
        val row = field("updated_at",JsonPrimitive(55))
        assertTrue(row.conversation(54_000).unread)
        assertFalse(row.conversation(55_000).unread)
    }

    @Test fun errorSurvivesKillBeforeHistoryCanBeRead() {
        val q = start()
        val first = q.send("a")
        q.recordError(first,"archived")
        val restored = start()
        assertNull(restored.take())
        restored.resolveErrors("a",10)
        assertEquals(Delivery.Failed,restored.display("a",emptyList()).single().delivery)
        assertNull(start().take())
    }

    @Test fun lateHistoryWinsOverRecordedRefusal() {
        val q = start()
        val target = q.send("a")
        q.recordError(target,"turn_storage_unavailable")
        val restored = start()
        restored.history("a",setOf(target.request))
        restored.resolveErrors("a",10)
        assertTrue(start().entries.isEmpty())
    }

    @Test fun taggedWakeAndFollowUp() {
        val q = start()
        q.following()
        q.progress(q.route("a","wake","chunk")!!,5)
        q.enqueue("a","please wait")
        val next = q.next()!!
        assertEquals("queue",next.str("when_busy"))
        q.queued(Target("a",next.str("request_id")))
        assertEquals("wake",q.replies.getValue("a").request)
        assertEquals(Delivery.Next,q.display("a",emptyList()).single().delivery)
    }

    @Test fun randomizedDeliveryAcrossKillsAndLostFrames() {
        repeat(2500) { seed ->
            disk = JsonArray(emptyList())
            val rnd = Random(seed)
            val chats = listOf("a","b","c")
            val writes = mutableListOf<Letter>()
            val server = mutableListOf<Letter>()
            val inTransit = mutableListOf<Letter>()
            var phone = start()
            fun sync() {
                for (id in chats) phone.history(id,server.filter { it.chat == id }.map { it.request }.toSet())
            }
            fun deliver(letter: Letter) {
                // Count actual admissions, including repeats. No set-based deduplication.
                server += letter
            }
            fun recover(kill: Boolean) {
                inTransit.clear()
                if (kill) phone = start() else phone.disconnected()
                sync()
                chats.forEach { phone.idle(it) }
            }
            repeat(45) { n ->
                when (rnd.nextInt(10)) {
                    0,1,2 -> {
                        phone.enqueue(chats.random(rnd),"message $n")
                        writes += phone.entries.last()
                    }
                    3,4 -> phone.take(now = Long.MAX_VALUE)?.let { inTransit += it }
                    5,6 -> if (inTransit.isNotEmpty()) {
                        val row = inTransit.removeAt(rnd.nextInt(inTransit.size))
                        val t = Target(row.chat,row.request)
                        when (rnd.nextInt(6)) {
                            0 -> phone.refused(t,"archived",0)
                            1 -> phone.refused(t,"concurrency_limit",0)
                            2 -> phone.queued(t)
                            3 -> { deliver(row); recover(true) }
                            else -> {
                                deliver(row)
                                phone.progress(phone.route(row.chat,row.request,"chunk")!!,n.toLong())
                                if (rnd.nextBoolean()) phone.finish(t)
                            }
                        }
                    }
                    7 -> recover(true)
                    8 -> recover(false)
                    else -> sync()
                }
            }
            recover(true)
            while (true) {
                val row = phone.take(now = Long.MAX_VALUE) ?: break
                deliver(row)
                sync()
                phone.finish(Target(row.chat,row.request))
            }
            for (letter in writes) {
                val count = server.count { it.text == letter.text }
                val failed = phone.display(letter.chat,emptyList()).count {
                    it.text == letter.text && it.delivery == Delivery.Failed
                } + if (phone.draft(letter.chat)?.text == letter.text) 1 else 0
                assertEquals("seed $seed: ${letter.text}",1,count + failed)
            }
        }
    }
}
