package app.bob.companion

import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.first
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test

class SampleTest {
    @Test fun shortcutStaysSafeAndOnlyConsecutiveFastCrashesTriggerIt() {
        assertTrue(Recovery().launch(RECOMMENDED).launch(null).safe)
        val once = Recovery().crash(9999,17)
        assertFalse(once.safe)
        assertFalse(once.crash(10000,17).crash(1,17).safe)
        assertFalse(once.crash(12,18).safe)
        assertTrue(once.crash(12,17).launch(null).safe)
    }

    @Test fun streamAndStop() = runBlocking {
        val bob = SampleBob(this)
        assertEquals(5,bob.agents.value.size)
        assertEquals(2,bob.running.value.size)
        assertEquals(3,bob.waiting.value.size)
        bob.open("guide")
        withTimeout(2500) { bob.messages.first { it.getValue("guide").last().text.isNotBlank() } }
        bob.stop("guide")
        assertEquals(1,bob.running.value.size)
        assertEquals("Stopped.",bob.messages.value.getValue("guide").last().text)
        assertFalse(bob.conversations.value.first { it.id == "guide" }.unread)
        bob.stop("compare")
        assertTrue(bob.running.value.isEmpty())
    }

    @Test fun decisionsAndFreeAnswer() = runBlocking {
        val bob = SampleBob(this)
        bob.decide("notes",true)
        bob.decide("cleanup",false)
        bob.answer("week","  ")
        assertTrue("Sunday" in bob.waiting.value.single().options)
        bob.answer("week","Monday")
        assertTrue(bob.waiting.value.isEmpty())
        val messages = bob.messages.value
        assertEquals("Approved",messages.getValue("notes").last().text)
        assertEquals("Denied",messages.getValue("cleanup").last().text)
        assertEquals("Monday",messages.getValue("week").last().text)
    }

    @Test fun firstActionOnlyFillsAndChangingTheTextOrAgentResetsIt() = runBlocking {
        val store = mutableMapOf<String,String>()
        val bob = SampleBob(this,store::get,store::put)
        val action = buildJsonObject { put("agent","assistant"); put("text","Hello"); put("send",true) }
        assertFalse(bob.directSend(action))
        val id = bob.newConversation("assistant")
        bob.send(id,"Hello")
        assertTrue(bob.directSend(action))
        assertFalse(bob.directSend(merge(action,field("agent",JsonPrimitive("builder")))))
        assertFalse(bob.directSend(merge(action,field("text",JsonPrimitive("hello")))))
        assertTrue(SampleBob(this,store::get,store::put).directSend(action))
        withTimeout(5000) { bob.running.first { jobs -> jobs.none { it.conversation == id } } }
        assertEquals(2,bob.messages.value.getValue(id).size)
        assertTrue(bob.messages.value.getValue(id).last().text.endsWith("first."))
    }

    @Test fun durableChangesUndoResetAndNewVersions() = runBlocking {
        val store = mutableMapOf<String,String>()
        val bob = SampleBob(this,store::get,store::put)
        bob.saveLook(Json.parseToJsonElement("""{"theme":"dark","future":[3,null]}""").jsonObject,"First")
        bob.saveLook(field("theme",JsonPrimitive("light")),"Second")
        bob.undoLook(0)
        assertEquals("light",bob.look.value.patch.str("theme"))
        bob.resetLook()
        assertEquals(empty,bob.look.value.patch)
        bob.undoLook(3)
        assertEquals("light",SampleBob(this,store::get,store::put).look.value.patch.str("theme"))
        bob.saveLook(field("v",JsonPrimitive(5)),"From a newer app")
        val old = bob.look.value
        bob.resetLook()
        bob.saveLook(field("theme",JsonPrimitive("dark")),"No change")
        bob.undoLook(old.revisions.lastIndex)
        assertEquals(old,bob.look.value)
    }

    @Test fun shortcutCanStartWithoutReadingTheLookAndDraftIdsSurvive() = runBlocking {
        val store = mutableMapOf<String,String>()
        var readLook = false
        val bob = SampleBob(this, { key ->
            if (key == "look") readLook = true
            store[key]
        },store::put)
        val id = bob.newConversation("builder")
        assertFalse(readLook)
        val next = SampleBob(this, store::get,store::put)
        assertEquals("builder",next.conversations.value.first { it.id == id }.agent)
        assertTrue(next.messages.value.getValue(id).isEmpty())
    }

    @Test fun rawUnknownSectionsAreNeverRebuiltFromTheResolvedView() = runBlocking {
        val store = mutableMapOf<String,String>()
        val bob = SampleBob(this,store::get,store::put)
        val original = Json.parseToJsonElement("""{"unrecognised":{"empty":{},"list":[2.50,null]}}""").jsonObject
        bob.saveLook(original,"Future settings")
        bob.saveLook(field("theme",JsonPrimitive("dark")),"Change theme")
        val next = SampleBob(this,store::get,store::put)
        assertEquals(original["unrecognised"].toString(),next.look.value.patch["unrecognised"].toString())
    }
}
