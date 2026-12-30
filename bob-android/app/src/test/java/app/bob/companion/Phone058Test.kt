package app.bob.companion

import app.bob.companion.link.*
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test

class Phone058Test {
    private val project = row("id" to "garden","name" to "Garden","board_column" to "planned","priority" to "low")

    // Answers the way Bob does for a project, and keeps what it was asked.
    private class Fake(private var saved: RowData) : WorkLink {
        override var online = true
        override var role = "approve"
        val writes = mutableListOf<Triple<String,String,RowData?>>()
        private var before = saved
        override suspend fun call(path: String, method: String, body: RowData?): RowData {
            if (method=="GET") return row("items" to JsonArray(listOf(saved)),"total" to 1)
            writes += Triple(path,method,body)
            if (path=="/work/undo") saved = before.also { before = saved }
            else { before = saved; saved = JsonObject(saved + body!!) }
            return saved.with("change_id" to 40+writes.size)
        }
        override suspend fun save(name: String, data: RowData) {}
    }
    private val scope = CoroutineScope(SupervisorJob()+Dispatchers.Unconfined)

    @Test fun aPriorityIsSaidInWords() {
        assertEquals(listOf("High priority","Medium priority","Low priority"),
            listOf("high","medium","low").map { project.with("priority" to it).priorityWords() })
        assertEquals("",project.with("priority" to null).priorityWords())
        // A Bob that is not updated yet does not send the field at all.
        assertEquals("",(project - "priority").let(::JsonObject).priorityWords())
    }

    @Test fun oneTapSetsClearsAndUndoesAPriority() {
        val fake = Fake(project)
        val w = WorkStore(SampleBob(scope),scope,empty,fake)
        fun shown() = w.pages["/projects"]!!.items("items").single()
        w.active = listOf("/projects")
        w.move = project.with("form" to "sheet")
        w.setPriority(w.move!!,"high")
        assertEquals(Triple("/projects/garden","POST",row("priority" to "high")),fake.writes.single())
        assertEquals("Garden now has high priority",w.undo.str("label"))
        assertNull(w.move)
        assertEquals("High priority",shown().priorityWords())
        w.undo(w.undo)
        assertEquals(Triple("/work/undo","POST",row("change_id" to 41)),fake.writes.last())
        assertEquals("Low priority",shown().priorityWords())
        w.setPriority(shown(),null)
        assertEquals(row("priority" to null),fake.writes.last().third)
        assertEquals("Garden now has no priority",w.undo.str("label"))
        // The field is still there, so it can be set again.
        assertEquals(JsonNull,shown()["priority"])
    }

    @Test fun aPhoneThatMayNotApproveChangesNothing() {
        val fake = Fake(project).apply { role = "chat" }
        WorkStore(SampleBob(scope),scope,empty,fake).setPriority(project,"high")
        assertTrue(fake.writes.isEmpty())
    }

    @Test fun aRequestThatHasToWaitSaysWhy() {
        val why = "Work in Glue is not finished. Stop it or let it finish, then try again."
        assertEquals(why,GatewayError(409,"busy",why).decisionProblem())
        assertEquals("This request changed or was answered elsewhere.",GatewayError(409,"changed","x").decisionProblem())
        assertEquals("This request expired.",GatewayError(410,"","").decisionProblem())
        assertEquals("Your decision may not have reached Bob. Check this request again.",Exception().decisionProblem())
    }

    @Test fun theSampleKeepsTheFieldWithoutAPriority() {
        val sample = SampleWork(SampleBob(scope))
        fun recipe() = sample.read("/projects").items("items").first { it.id()=="recipe" }
        assertEquals("High priority",recipe().priorityWords())
        sample.write("/projects/recipe","POST",row("priority" to null))
        assertTrue("priority" in recipe())
        assertEquals("",recipe().priorityWords())
    }
}
