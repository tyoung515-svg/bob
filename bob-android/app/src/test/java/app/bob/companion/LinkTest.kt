package app.bob.companion

import app.bob.companion.link.*
import app.bob.companion.look.*
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test
import java.nio.ByteBuffer

class LinkTest {
    @Test fun framingUsesByteCountAndBigEndian() = runBlocking {
        val row = field("text",JsonPrimitive("สวัสดี 🌏"))
        val encoded = frame(row)
        assertEquals(row.toString().encodeToByteArray().size,ByteBuffer.wrap(encoded).int)
        val input = encoded.inputStream()
        assertEquals(row, receive { input.readNBytes(it) })
        assertEquals(0,input.available())
    }

    @Test fun invalidFramesStopBeforeAllocation() {
        for (size in listOf(-1,0,MAX_FRAME+1)) {
            var calls = 0
            assertThrows(IllegalArgumentException::class.java) {
                runBlocking { receive { calls++; ByteBuffer.allocate(4).putInt(size).array() } }
            }
            assertEquals(1,calls)
        }
        assertThrows(IllegalArgumentException::class.java) {
            val truncated = byteArrayOf(0,0,0,5,123,125).inputStream()
            runBlocking { receive { truncated.readNBytes(it) } }
        }
        assertThrows(IllegalArgumentException::class.java) { frame(field("big",JsonPrimitive("x".repeat(MAX_FRAME)))) }
    }

    @Test fun unsignedDigitsAndLeadingZero() {
        val secret = ByteArray(16) { it.toByte() }
        assertEquals("0777",digits(secret,ByteArray(32) { it.toByte() },ByteArray(32) { 38 }))
        val uri = "bob://pair?v=1&k=test&r=https%3A%2F%2Frelay.example&s=AAECAwQFBgcICQoLDA0ODw&n=Bob"
        assertArrayEquals(secret,Invitation(uri).bytes)
        assertEquals("https://relay.example",Invitation(uri).relay)
        assertThrows(IllegalArgumentException::class.java) { Invitation(uri.replace("v=1","v=2")) }
        assertThrows(IllegalArgumentException::class.java) { Invitation(uri.replace("Dw&","Dw==&")) }
    }

    @Test fun retryScheduleCapsAtThirtySeconds() {
        assertEquals(listOf(1000L,2000L,5000L,10000L,30000L,30000L),(0..5).map(::retryMillis))
    }

    @Test fun interruptedDeliveryReusesIdAndAcknowledgementSurvivesRestart() {
        var disk = JsonArray(emptyList())
        fun restart() = Outbox(disk) { disk = it }
        val first = restart()
        first.enqueue("a","Hello")
        first.enqueue("b","Hello")
        val wire = first.next()!!
        assertNull(first.next())
        assertFalse("time" in wire)
        val afterCrash = restart()
        assertEquals(wire,afterCrash.next())
        afterCrash.disconnected()
        assertEquals(wire,afterCrash.next())
        val delivered = mutableSetOf<String>()
        repeat(2) {
            delivered += wire.str("request_id")
            afterCrash.acknowledge(wire.str("request_id"))
        }
        val second = restart().next()!!
        assertNotEquals(wire.str("request_id"),second.str("request_id"))
        delivered += second.str("request_id")
        assertEquals(2,delivered.size)
        restart().acknowledge(second.str("request_id"))
        assertNull(restart().next())
    }

    private fun row(kind: String, status: String = "pending", revision: Int = 7) = buildJsonObject {
        put("kind",kind); put("id","a"); put("status",status); put("extra","ignored")
        putJsonObject("about") {
            put("title","Review"); put("risk","low"); put("risk_reason","Read only")
            put("says","Please check")
            putJsonArray("facts") { addJsonObject { put("label","File"); put("value","guide") } }
        }
        putJsonObject("data") {
            put("decidable",true); put("runnable",true); put("revision",revision)
            put("run_id","r"); put("digest","d"); put("proposal_digest","d")
            putJsonArray("choices") { addJsonObject { put("label","Friday"); put("value","fri") } }
        }
    }

    @Test fun allWaitingKindsUseTheirOwnDecisionShape() {
        for ((kind,path) in mapOf(
            "approval" to "/approvals/a/decide", "question" to "/chat/questions/a/answer",
            "builder" to "/api/builder/approve", "pc" to "/channel/pc-requests/a/decide",
            "gate" to "/workflow-runs/r/gates/a", "flag" to "/agent-services/flags/a/resolve",
            "job" to "/api/tool-jobs/a/proposal/decision", "proposal" to "/workflow-proposals/a/start"
        )) {
            val state = if (kind == "proposal") "proposed" else "pending"
            val item = row(kind,state).waitingItem()!!
            assertEquals(listOf("File · guide"),item.facts)
            assertEquals("Low risk",item.risk)
            assertEquals(if (kind == "question") "" else "Please check",item.says)
            val request = item.decision(true,item.values.first())!!
            assertEquals(path,request.path)
            assertNotEquals(item.key,row(kind,state,8).waitingItem()!!.key)
            when (kind) {
                "approval" -> assertEquals(field("decision",JsonPrimitive("reject")),item.decision(false)!!.body)
                "question" -> assertEquals("fri",request.body.str("answer"))
                "pc","builder" -> assertEquals("allow_once",request.body.str("decision"))
                "proposal" -> assertEquals(7,request.body.num("proposal_revision"))
                else -> assertEquals(7,request.body.num("expected_revision"))
            }
        }
        assertNull(row("run","running").waitingItem())
        assertNotNull(row("run","running").runningItem())
        assertFalse(row("run","needs_you").waitingItem()!!.actionable)
        assertNull(row("pc","awaiting_pc").waitingItem())
        assertNull(row("run","completed").waitingItem())
    }

    @Test fun futureKindsAndMissingVersionStayReadable() {
        val card = row("future").waitingItem()!!
        assertEquals("Review",card.title)
        assertNull(card.decision(true))
        val missing = merge(row("gate"),field("data",field("revision",JsonNull)))
        assertNull(missing.waitingItem()!!.decision(true))
        val extra = Json.parseToJsonElement("""{"id":"x","running":true,"unrecognised":34}""").jsonObject
        assertTrue(extra.conversation().running)
        assertEquals("assistant",extra.conversation().agent)
        assertNull(merge(row("builder"),field("data",field("app_only",JsonPrimitive(true)))).waitingItem()!!.decision(true))
    }
}
