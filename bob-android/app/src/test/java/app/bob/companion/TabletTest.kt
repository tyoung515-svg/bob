package app.bob.companion

import app.bob.companion.look.*
import java.io.File
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test

class TabletTest {
    private fun asset(name: String) = Json.parseToJsonElement(File("src/main/assets/look/$name.json").readText()).jsonObject
    private val engine = LookEngine(asset("recommended"),asset("catalog"))
    private fun look(patch: String = "{}") = engine.resolve(Json.parseToJsonElement(patch).jsonObject,"tablet")

    @Test fun distanceVelocityAndReversalAreMirrored() {
        for (right in listOf(false,true)) {
            val dir = if (right) -1f else 1f
            fun open(start: Boolean, dx: Int, speed: Int = 0) = showChats(start,dx*dir,400f,speed*dir,right)
            assertFalse(open(false,199))
            assertTrue(open(false,201))
            assertTrue(open(true,-190,-599))
            assertFalse(open(true,-210))
            assertTrue(open(false,30,670))
            assertFalse(open(true,-30,-670))
            assertTrue(open(true,-320,900))
            assertFalse(open(false,340,-900))
        }
    }

    @Test fun diagonalAndVerticalGesturesAreLeftAlone() {
        assertFalse(horizontal(5f,0f,8f))
        assertFalse(horizontal(19f,15f,8f))
        assertFalse(horizontal(-10f,-54f,8f))
        assertTrue(horizontal(-17f,6f,8f))
    }

    @Test fun usableSpaceKeepsTheChatAndListReadable() {
        assertEquals(320f,listWidth(1316f,280),0f)
        assertEquals(320f,listWidth(840f,200),0f)
        assertEquals(480f,listWidth(1316f,480),0f)
        assertEquals(240f,listWidth(724f,480),0f)
        for (width in 724..1440) for (requested in listOf(200,280,320,480)) {
            val list = listWidth(width.toFloat(),requested)
            assertTrue(list >= if (width >= 804) 320 else 240)
            assertTrue(width - RailWidth - list >= 400)
        }
    }

    @Test fun bothTabletPositionsUsePhoneTabsAndPages() {
        val look = look()
        assertEquals("wide",windowClass(1316,823,100))
        assertEquals("mid",windowClass(823,823,100))
        assertEquals("mid",windowClass(900,410,100))
        assertEquals("mid",windowClass(840,700,160))
        assertEquals("narrow",windowClass(390,390,100))
        val tabs = look.androidTabs(sampleOffers)
        assertEquals(listOf("tasks","board","agents","needs","library"),tabs.bar)
        assertEquals(listOf("Today","Board","Chats","Needs you","Explore"),tabs.bar.map { look.title(it,"narrow") })
        assertEquals(listOf("calendar","board","chat","bell","explore"),tabs.bar.map { look.icon(it) })
        assertFalse("memory" in tabs.more)
        assertTrue("settings" in tabs.more)
        assertEquals("tasks",tabs.page("",sampleOffers))
        assertEquals("board",tabs.page("board",sampleOffers))
        assertEquals("board",tabFor("project:one","board",tabs))
        assertEquals("agents",tabFor("thread","needs",tabs))
        assertEquals("more",tabFor("settings","",tabs))
        assertEquals("agents",look.androidTabs(emptyList()).start)
    }

    @Test fun phoneOrderAndStartWinOverPcEvenAfterTurning() {
        val look = look("""{"narrow":{"tabs":{"order":["needs","agents","board","tasks"],"start":"board"}},
            "wide":{"tabs":{"order":["memory","agents"],"start":"memory"}}}""")
        val tabs = look.androidTabs(sampleOffers)
        assertEquals(listOf("needs","agents","board","tasks"),tabs.bar)
        assertEquals("board",tabs.start)
        assertEquals("library",tabs.page("library",sampleOffers))
        assertEquals("more",tabFor("library","",tabs))
    }

    @Test fun typingCommitsOnlyTheVisiblePreviewAndRotationKeepsIt() {
        val tabs = look().androidTabs(sampleOffers)
        assertEquals("agents",tabs.page("agents",sampleOffers))
        assertEquals("thread",tabs.page(pageAfterEdit("agents","abc","abc"),sampleOffers))
        assertEquals("agents",pageAfterEdit("agents","other","abc"))
        assertEquals("needs",pageAfterEdit("needs","abc","abc"))
        assertEquals("thread",tabs.page("thread",sampleOffers))
    }

    @Test fun aBoxThatComesBackWithItsTextContinuesAtTheEnd() {
        val field = FieldEditor()
        assertEquals(3,field.value("kit").selection.start)
        var text = "kit"
        val typed = field.value(text).let { it.copy(text = it.text + "chen",selection = androidx.compose.ui.text.TextRange(7)) }
        field.change(typed,text) { text = it }
        assertEquals("kitchen",text)
        field.change(typed.copy(selection = androidx.compose.ui.text.TextRange(2)),text) { text = it }
        assertEquals(2,field.value(text).selection.start)
    }
}
