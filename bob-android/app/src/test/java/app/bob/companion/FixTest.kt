package app.bob.companion

import app.bob.companion.look.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test

class FixTest {
    private fun obj(text: String) = Json.parseToJsonElement(text).jsonObject

    @Test fun lateWindowSeesExactlyOneQuestionAndItsAnswerRoute() {
        val frame = obj("""{"type":"reply_so_far","conversation_id":"chat","seq":10,"text":"",
            "question":{"question_id":"q","question":"Which day?","choices":["Today",{"label":"Friday","value":"fri"}]}}""")
        val reply = Reply("req",1).frame(frame,2)
        val item = reply.question!!
        assertEquals("Which day?",item.title)
        assertEquals("",item.says)
        assertEquals("chat",item.conversation)
        assertEquals(listOf("Today","Friday"),item.options)
        val command = item.decision(true,item.values[1])!!
        assertEquals("/chat/questions/q/answer",command.path)
        assertEquals("fri",command.body.str("answer"))
        val result = obj("""{"type":"tool_activity","phase":"result","tool":"ask_operator","seq":11,"ms":1}""")
        val done = reply.frame(result,3)
        assertNull(done.question)
        assertNull(done.frame(frame,4).question)
        assertNull(reply.frame(merge(frame,field("question",JsonNull)),5).question)
    }

    @Test fun aSuggestionIsReadableAndOtherTextIsLeftAlone() {
        val day = suggested("""{"type":"calendar","title":"Dentist","date":"2026-12-29","start":"23:30","minutes":30}""")!!
        assertEquals("Dentist",day.first)
        assertEquals("2026-12-29 at 23:30",day.second.first())
        assertEquals(listOf("For Builder","Make a list","Not started yet. Open this chat on your PC to start it."),
            suggested("""{"type":"handoff","agent":"builder","title":"List app","brief":"Make a list"}""")!!.second)
        assertEquals(1,suggested("""{"type":"workflow","title":"Plan","proposal_id":"p"}""")!!.second.size)
        listOf("{\"type\":\"cal","{}","[]","""{"type":"other","title":"x"}""","""{"type":"calendar"}""").forEach { assertNull(suggested(it)) }
    }

    @Test fun refusedOrExpiredIsNotSuccess() {
        for (data in listOf("""{"status":"expired"}""","""{"state":"expired"}""","""{"status":"denied"}""",
            """{"agent_resume":"failed","status":"approved"}""","""{"ok":false}""","{}",
            """{"state":"allowed","execution_state":"unknown"}""","""{"execution_state":"stopped"}"""))
            assertNotNull(data,obj(data).decisionProblem(true))
        assertEquals("Nothing ran.",obj("""{"state":"allowed","execution_state":"failed",
            "result":{"detail":"Nothing ran."}}""").decisionProblem(true))
        assertNull(obj("""{"state":"allowed","execution_state":"completed"}""").decisionProblem(true))
        assertNull(obj("""{"agent_resume":"ok","status":"approved"}""").decisionProblem(true))
        assertNull(obj("""{"status":"rejected"}""").decisionProblem(false))
    }

    @Test fun approvalRequiresConfirmationOfTheRequestedDecision() {
        assertNotNull(obj("""{"status":"unrecognized"}""").decisionProblem(true))
        assertNotNull(obj("""{"decision":{"state":"denied"}}""").decisionProblem(true,"job"))
        assertNull(obj("""{"decision":{"state":"approved"}}""").decisionProblem(true,"job"))
        assertNull(obj("""{"decision":"recorded","agent_resume":"ok"}""").decisionProblem(true))
        assertNull(obj("""{"status":"awaiting_pc"}""").decisionProblem(true,"pc"))
        assertNull(obj("""{"run":{"id":"wf"}}""").decisionProblem(true,"gate"))
    }

    @Test fun historyAndLastFrameAgreeForEveryFailureAction() {
        for (action in listOf("retry","later","continue","model","new_chat","settings","none","future")) {
            val row = obj("""{"id":"a","role":"assistant","created_at":42,"content":"Half done",
                "metadata":{"failure":{"partial":true,"text":"The connection broke.","action":"$action"},
                "suggestion":{"text":"Read another page.","send":true}}}""").message()!!
            assertEquals("Half done",row.text)
            assertEquals(if (action == "future") "none" else action,row.action())
            assertFalse(row.finishedNormally())
            assertTrue(row.suggestion.isEmpty())
            assertFalse(row.canSend)
            assertEquals(102000L,row.retryTime())
            val oldPage = row.copy(failure = empty,suggestion = "Read another page.")
            assertEquals(row,mergeHistory(listOf(row),listOf(oldPage)).single())
        }
        val later = obj("""{"retry_at":"2026-01-01T01:00:00+01:00"}""")
        assertEquals(1767225600000L,Message("",false,0,failure = later).retryTime())
    }

    @Test fun stopAndCutShortHaveDifferentActions() {
        for (reason in listOf("user","restarted","superseded","unknown")) {
            val row = obj("""{"role":"assistant","metadata":{"stopped_reason":"$reason"}}""").message()!!
            assertTrue(row.stopped)
            assertFalse(row.finishedNormally())
            assertEquals(if (reason == "user") "none" else "resend",row.action())
        }
    }

    @Test fun awaitingConfirmationIsNotWorkingUnlessLegacy() {
        for (modern in listOf(false,true)) {
            val q = Turns(emptyList()) {}
            if (modern) q.following()
            q.enqueue("c","Hello")
            val letter = q.take()!!
            assertEquals(!modern,q.confirmedReplies().containsKey("c"))
            q.snapshot(Target("c",letter.request),Reply(letter.request,3))
            assertTrue(q.confirmedReplies().containsKey("c"))
        }
    }

    @Test fun savedPrefixIsHiddenOnlyOnLegacy() {
        val q = Turns(emptyList()) {}
        val old = Message("Already saved",false,1,id="a",request="r")
        q.replies["c"] = Reply("r",2,text="Already saved ")
        assertEquals(listOf(old),q.display("c",listOf(old)))
        q.following()
        assertEquals(2,q.display("c",listOf(old)).size)
    }

    @Test fun decisionTimeAndQuestionChoices() {
        val examples = Json.parseToJsonElement(javaClass.getResourceAsStream("/examples.json")!!
            .bufferedReader().use { it.readText() }).jsonObject
        val row = examples.items("routes").single { it.str("op") == "decided.open" }.obj("answer").items("items").single()
        val item = row.waitingItem()!!
        assertTrue(row.time("at") > 0)
        assertTrue(row.str("answer") in item.values)
        assertEquals(row.str("title"),item.title)
        assertTrue(item.says.isBlank())
    }

    @Test fun formattingAndBalancedAddresses() {
        val links = spans.findAll("*words* ~~old~~ [here](https://example.com/a_(b)) https://example.com/plain.")
            .map { it.groupValues }.toList()
        assertEquals("words",links[0][5])
        assertEquals("old",links[1][6])
        assertEquals("https://example.com/a_(b)",links[2][4])
        assertEquals("https://example.com/plain",links[3][7])
        assertEquals("https://example.com/a_(b)",spans.find("https://example.com/a_(b).")!!.value)
    }

    @Test fun aNewDeadlineIsTheSameRequest() {
        fun row(command: String, expires: Long, at: Long = 1) = obj("""{"kind":"builder","id":"b","status":"pending","at":$at,
            "chat":{"id":"c","title":"Garden $at"},"about":{"title":"Run the tests?","risk":"low"},
            "data":{"expires_at":$expires,"details":{"command":"$command"}}}""").waitingItem()!!.key
        assertEquals(row("pytest",90),row("pytest",2592000,2))
        assertNotEquals(row("pytest",90),row("pytest --all",90))
        fun question(words: String, expires: Long) = obj("""{"kind":"question","id":"q","status":"pending","conversation_id":"c",
            "data":{"summary":"$words","choices":["Today"],"expires_at":$expires},"about":{"says":"$words","risk":"low"}}""").waitingItem()!!.key
        assertEquals(question("Which day?",90),question("Which day?",2592000))
        assertNotEquals(question("Which day?",90),question("Which week?",90))
        val live = obj("""{"question_id":"q","question":"Which day?","choices":["Today"]}""").liveQuestion("c")!!
        assertEquals(live.key,question("Which day?",90))
    }

    @Test fun aShortenedCardIsNotComplete() {
        fun card(fact: String) = obj("""{"kind":"job","id":"j","about":{"title":"Approve these proposed file changes?","risk":"low",
            "facts":[{"label":"Files","value":"$fact"}]},"data":{"proposal_digest":"d","revision":1}}""").waitingItem()!!
        assertTrue(card("src/page.md").complete)
        assertFalse(card("3 more files in the full proposal").complete)
        assertFalse(card("src/… (shortened)").complete)
    }

    @Test fun tryAgainRepeatsTheRequestNotTheAnswer() {
        fun row(role: String, text: String, request: String, kind: String = "") = obj("""{"id":"$text","role":"$role","content":"$text",
            "metadata":{"request_id":"$request","kind":"$kind","question_id":"q"}}""").message()!!
        val rows = listOf(row("user","Plan the week","r"),row("assistant","One question first.","r"),row("user","Sunday","r","operator_answer"))
        assertEquals("Plan the week",rows.askedFor(row("assistant","Failed","r"))!!.text)
        assertEquals("Plan the week",rows.askedFor(row("assistant","Woken later","other"))!!.text)
        assertEquals("Next",(rows + row("user","Next","n")).askedFor(row("assistant","Done","n"))!!.text)
        assertNull(emptyList<Message>().askedFor(row("assistant","Hello","r")))
    }

    @Test fun anAnswerGivenOnThePcIsShownApartFromItsQuestion() {
        val row = obj("""{"role":"user","content":"Operator answer to: Which day?\nSunday\nevening",
            "metadata":{"kind":"operator_answer","question_id":"q"}}""").message()!!
        assertEquals(listOf("Sunday\nevening","Which day?","q"),listOf(row.text,row.asked,row.question))
        val phone = obj("""{"role":"user","content":"Sunday","metadata":{"kind":"operator_answer","question_id":"q"}}""").message()!!
        assertEquals(listOf("Sunday","","q"),listOf(phone.text,phone.asked,phone.question))
        val typed = obj("""{"role":"user","content":"Operator answer to: x\ny","metadata":{"question_id":"q"}}""").message()!!
        assertEquals(listOf("Operator answer to: x\ny","",""),listOf(typed.text,typed.asked,typed.question))
    }
}
