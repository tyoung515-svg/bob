package app.bob.companion

import app.bob.companion.link.*
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test

class Phone061Test {
    @Test fun blocksForTheAppAreNoTextForAPerson() {
        for (line in listOf("```bob-builder-approval","```bob-action","  ```bob-work","```bob-anything-new")) assertTrue(line,forTheApp(line))
        for (line in listOf("```","```kotlin","```bob","bob-action","`bob-action`")) assertFalse(line,forTheApp(line))
    }

    @Test fun aRefusalIsNoLostConnection() {
        assertEquals("Bob did not accept this from this device. Answer on your computer.",GatewayError(403,"channel_not_allowed","x").decisionProblem())
        assertEquals("Your decision may not have reached Bob. Check this request again.",Exception().decisionProblem())
    }

    @Test fun theListIsReadAgainWhileAnUndoRuns() = runBlocking {
        val asked = java.util.concurrent.atomic.AtomicInteger()
        fun list(pressing: Boolean) = Json.parseToJsonElement(
            """{"kind":"changes","conversation_id":"c","replies":[{"id":"r","line":"x"${if (pressing) ",\"pressing\":true,\"running\":true" else ""}}]}""").jsonObject
        val store = ChangeStore(CoroutineScope(SupervisorJob() + Dispatchers.Unconfined),{ true },20) { _,_,_ -> list(asked.incrementAndGet() < 4) }
        store.read("c")
        delay(400)
        assertEquals(4,asked.get()) // Until it is done, and not once more.
        assertFalse(store.replies("c").single().flag("pressing"))
    }
}
