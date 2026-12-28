package app.bob.companion

import app.bob.companion.link.*
import app.bob.companion.look.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test
import kotlin.random.Random
import java.time.Instant

class WorkTest {
    private val examples by lazy { Json.parseToJsonElement(
        javaClass.getResourceAsStream("/examples.json")!!.bufferedReader().use { it.readText() }).jsonObject }

    @Test fun frozenChatCases() {
        var checked = 0
        for (case in examples.items("cases")) {
            val i = case.obj("input")
            fun instant(key: String) = i[key].string()?.let { Instant.parse(it).toEpochMilli() }
            val actual = when (case.str("rule")) {
                "shown" -> {
                    val reply = i.items("frames").fold(Reply("a",0)) { old, frame -> old.frame(frame,1) }
                    buildJsonObject { put("text",reply.text); put("seq",reply.seq); put("ended",reply.ended) }
                }
                "unread" -> JsonPrimitive(!conversationRead(instant("newest_reply_at"),instant("seen_at")))
                "seen" -> i[if (advanceSeen(instant("old"),instant("new")!!) == instant("old")) "old" else "new"]
                "options" -> strings(options(i.str("text")))
                "suggestion_wanted" -> JsonPrimitive(suggestionWanted(i.obj("c")))
                "suggestion_ok" -> JsonPrimitive(suggestionOk(i.str("text")))
                else -> continue // Board, events, extensions, import and conflict resolution belong to other steps.
            }
            assertEquals(case.str("name"),case["expect"],actual)
            checked++
        }
        assertEquals(98,checked)
    }

    @Test fun frozenRoutesAndSteps() {
        val page = examples.items("routes").first { it.str("op") == "conversations.get" }.obj("answer")
        val chat = page.conversation()
        assertEquals("Recipe box",chat.project)
        assertFalse(chat.unread)
        assertEquals("working",chat.activity)
        val message = page.items("messages").single().message()!!
        assertEquals(900L,message.trail.single().duration)
        assertTrue(message.canSend)
        val frames = examples.items("frames").map { it.obj("frame") }
        val first = frames.first { it.str("type") == "reply_so_far" }
        val reply = frames.filter { it.str("request_id") == first.str("request_id") }.take(4)
            .fold(Reply("r",0)) { old,f -> old.frame(f,1) }
        assertEquals(2,reply.steps.size)
        assertEquals(400L,reply.steps.last().duration)
        assertEquals("Changed a project file",reply.steps.last().words())
        assertFalse(reply.ended)
        assertEquals("The servings button now changes every amount.",reply.text)
        val routes = examples.items("routes")
        val prefs = routes.first { it.str("op") == "conversations.preferences.get" }.obj("answer")
        assertEquals(routes.first { it.str("op") == "conversations.preferences.update" }["body"],
            modelPatch(prefs.items("choices").last()))
        assertEquals(JsonNull,modelPatch(null)["model"])
    }

    @Test fun noQueueWithoutFollowing() {
        val q = Outbox(JsonArray(emptyList())) {}
        q.enqueue("a","First")
        val first = q.next()!!
        assertFalse("when_busy" in first)
        q.progress(q.route("a",first.str("request_id"),"chunk")!!,100)
        q.enqueue("a","Second")
        assertNull(q.next())
        q.following()
        assertEquals("queue",q.next()!!.str("when_busy"))
    }

    @Test fun timersAndRestrictions() {
        var time = 42L
        val guard = PressGuard { time }
        assertTrue(guard.start())
        time += 4000
        assertFalse(guard.start())
        guard.end()
        time += 999
        assertFalse(guard.start())
        time++
        assertTrue(guard.start())
        assertEquals(Acceptance.Ignore,acceptance(699,true,true,true,1))
        assertEquals(Acceptance.Delay,acceptance(700,true,true,true,2))
        assertEquals(Acceptance.Ignore,acceptance(800,true,false,true,2))
        assertEquals(Acceptance.Fill,acceptance(800,false,false,false,2))
        assertEquals(Acceptance.Fill,acceptance(800,false,true,true,3))
    }

    @Test fun randomizedQueueEditsStopAndFollow() {
        repeat(2500) { seed ->
            val random = Random(seed)
            var disk = JsonArray(emptyList())
            fun restart() = Outbox(disk) { disk = it }
            var phone = restart()
            val waiting = linkedMapOf<String,String>()
            val removed = mutableSetOf<String>()
            val sent = mutableSetOf<String>()
            var active: Target? = null
            fun follow() {
                phone.following()
                active?.let {
                    val frame = buildJsonObject { put("type","reply_so_far"); put("seq",100); put("text","part") }
                    phone.snapshot(it,Reply(it.request,0).frame(frame,1).frame(frame,1))
                    assertEquals("part",phone.replies.getValue("a").text)
                    phone.history("a",setOf(it.request))
                }
            }
            fun stop() {
                active?.let { assertEquals(it.request,phone.finish(it)?.request) }
                active = null
            }
            fun admit() {
                if (active != null || waiting.isEmpty()) return
                val wire = phone.next()!!
                val request = wire.str("request_id")
                assertEquals(waiting.keys.first(),request)
                assertEquals(waiting.remove(request),wire.str("content"))
                assertTrue(sent.add(request))
                assertFalse(request in removed)
                active = Target("a",request)
                follow()
            }
            follow()
            repeat(40) { i ->
                val key = waiting.keys.randomOrNull(random)
                when (random.nextInt(8)) {
                    0,1 -> {
                        phone.enqueue("a","note $i")
                        waiting[phone.entries.last().request]="note $i"
                    }
                    2 -> if (key != null) {
                        assertTrue(phone.localChange(Target("a",key),"edit","changed $i"))
                        waiting[key]="changed $i"
                    }
                    3 -> if (key != null) {
                        assertTrue(phone.localChange(Target("a",key),"remove",""))
                        waiting.remove(key)
                        removed += key
                    }
                    4 -> if (key != null) {
                        assertTrue(phone.localChange(Target("a",key),"now",""))
                        val reordered = mapOf(key to waiting.getValue(key)) + waiting
                        waiting.clear()
                        waiting.putAll(reordered)
                        stop()
                        admit()
                    }
                    5 -> { stop(); admit() }
                    6 -> { phone = restart(); follow() }
                    else -> { follow(); admit() }
                }
                assertEquals(waiting.values.toList(),phone.entries.map { it.text })
            }
            while (waiting.isNotEmpty()) { stop(); admit() }
            assertTrue(restart().entries.isEmpty())
        }
    }

    @Test fun reviewUsesFullTextAndOrderedArguments() {
        val card = Json.parseToJsonElement("""{"kind":"pc","id":"test","decidable":true,
            "about":{"raw":true,"risk":"risky","title":"Check","facts":[{"label":"Command","value":"short…"}]},
            "data":{"decidable":true,"args":{"argv":["one","two words","last"]}}}""").jsonObject
        assertEquals("one\ntwo words\nlast",card.waitingItem()!!.raw)
        val details = buildJsonObject { put("old","original"); put("new","changed") }
        val change = merge(card,field("data",field("details",details)))
        assertEquals("Before\noriginal\nAfter\nchanged",change.waitingItem()!!.changes())
        assertNull(merge(card,field("needs_you",JsonPrimitive(false))).waitingItem())
    }
}
