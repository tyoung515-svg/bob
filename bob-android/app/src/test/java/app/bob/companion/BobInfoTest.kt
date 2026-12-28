package app.bob.companion

import kotlinx.serialization.encodeToString
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Test

class BobInfoTest {
    @Test
    fun title_isBob() {
        assertEquals("Bob", BobInfo.TITLE)
    }

    @Test
    fun appInfo_roundTripsThroughJson() {
        val original = AppInfo(name = BobInfo.TITLE, applicationId = "app.bob.companion")
        val text = BobInfo.json.encodeToString(original)
        assertEquals(original, BobInfo.json.decodeFromString<AppInfo>(text))
    }

    @Test
    fun httpClient_isCreated() {
        assertNotNull(BobInfo.newHttpClient())
    }
}
