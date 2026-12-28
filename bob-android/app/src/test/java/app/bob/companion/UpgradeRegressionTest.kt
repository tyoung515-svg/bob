package app.bob.companion

import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test
import java.time.*

/** These cases also compile on the original calendar release. */
class UpgradeRegressionTest {
    private val scope = CoroutineScope(Dispatchers.Unconfined)
    private val project = row("id" to "garden","name" to "Garden","board_column" to "planned",
        "due" to LocalDate.now().minusDays(1))
    private fun reopen() = WorkStore(SampleBob(scope),scope,row("pages" to row(
        "/projects" to row("items" to JsonArray(listOf(project,project))),
        "/library/example/picture" to row("id" to "old"))))

    @Test fun firstPairingDoesNotRingForAnHourAgo() {
        val now = Instant.parse("2026-12-28T03:30:00Z")
        val event = row("id" to "call","title" to "Call","start" to now.minusSeconds(3600),"remind_at" to now.minusSeconds(3600))
        assertTrue(alarmPlan(row("items" to JsonArray(listOf(event))),now,ZoneId.of("UTC")).due.isEmpty())
    }
    @Test fun storedProjectsAreUnique() {
        assertEquals(listOf(project),reopen().pages.getValue("/projects").items("items"))
    }
    @Test fun pictureIsKeptOutOfPageCache() {
        assertFalse("/library/example/picture" in reopen().pages)
    }
    @Test fun sameEntryOpenedTwiceHasTwoFormIds() {
        val w = reopen()
        w.edit("projects",project)
        val previous = w.editor!!.str("form")
        w.edit("projects",project)
        assertNotEquals(previous,w.editor!!.str("form"))
    }
    @Test fun onlyAnOpenProjectIsLate() {
        assertTrue(project.dueDate().startsWith("Late, "))
        assertEquals("",project.with("board_column" to "done").dueDate())
    }
}
