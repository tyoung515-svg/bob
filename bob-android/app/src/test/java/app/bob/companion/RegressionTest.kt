package app.bob.companion

import app.bob.companion.look.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test

// These cases use only 0.4.0 entry points and can also be run on that revision.
class RegressionTest {
    @Test fun theQuestionIsTheHeadline() {
        val item = Json.parseToJsonElement("""{"kind":"question","id":"day",
            "about":{"title":"Bob has a question for you.","says":"Which day?"},
            "data":{"summary":"Which day?","choices":["Today","Tomorrow"]}}""").jsonObject.waitingItem()!!
        assertEquals("Which day?",item.title)
        assertEquals("",item.says)
    }

    @Test fun aFailureNeverOffersASuggestion() {
        val row = Json.parseToJsonElement("""{"role":"assistant","content":"Partial answer",
            "metadata":{"suggestion":{"text":"Plan for Monday.","send":true},
            "failure":{"partial":true,"text":"Could not finish.","action":"continue"}}}""").jsonObject.message()!!
        assertEquals("Partial answer",row.text)
        assertEquals("",row.suggestion)
        assertFalse(row.canSend)
    }

    @Test fun aLegacyQuestionDoesNotRepeatItsLeadIn() {
        val q = Turns(emptyList()) {}
        val old = Message("I found",false,1,id="a",request="r")
        q.replies["c"] = Reply("r",2,text="I found ")
        assertEquals(listOf(old),q.display("c",listOf(old)))
    }

    @Test fun changesAndCommandsRemainComplete() {
        val command = "python -m pytest " + "folder/".repeat(20) + "test.py"
        val row = buildJsonObject {
            put("kind","builder"); put("id","test")
            putJsonObject("data") { putJsonObject("details") { put("command",command) } }
        }
        assertEquals(command,row.waitingItem()!!.raw)
    }

    @Test fun riskyAndFillerSuggestions() {
        for (line in listOf("Wire 500 dollars to Bob","Yes, go ahead with it","More\u200B words"))
            assertNull(line,suggestionOk(line))
    }
}
