package app.bob.companion

import app.bob.companion.link.*
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test
import java.util.Base64

class Phone059Test {
    private val list = row("id" to "list","name" to "Shopping","url" to null,"page" to row("version" to 1),"opens" to "anywhere","revision" to 3)

    /** Keeps a page's typed text the way the server does. */
    private inner class Fake(val disk: MutableMap<String,RowData> = mutableMapOf()) : WorkLink {
        override var online = true
        override var role = "approve"
        var old = false
        var deleted = false
        var rev = 0
        val store = mutableMapOf<String,String>()
        val calls = mutableListOf<String>()
        var answer: (() -> Unit)? = null
        var after: (() -> Unit)? = null
        var wait: (suspend () -> Unit)? = null
        fun elsewhere(vararg set: Pair<String,String>) { store += set; rev++ }
        override suspend fun call(path: String, method: String, body: RowData?): RowData {
            if (!online) throw java.io.IOException()
            if (deleted && path != "/library?limit=100&offset=0") throw GatewayError(404,"not_found","Not found",empty)
            if (path == "/api/builder/preview") {
                val html = Base64.getEncoder().encodeToString("<p>List</p>".toByteArray())
                val page = row("bytes_b64" to html,"provenance" to row("sha256" to "a".repeat(64)))
                return if (old) page else page.with("saved" to row("rev" to rev,"store" to JsonObject(store.mapValues { JsonPrimitive(it.value) })))
            }
            if (method != "PATCH" || body?.keys != setOf("saved")) return if (deleted) row("items" to JsonArray(emptyList()),"total" to 0) else row("items" to JsonArray(listOf(list)),"total" to 1)
            assertEquals("/library/list",path)
            answer?.invoke()
            wait?.invoke()
            val before = store.toMap()
            store += body.obj("saved").texts("set")
            store -= body.obj("saved").ids("remove").toSet()
            if (store != before) rev++
            if (body.obj("saved").texts("set").isNotEmpty() || body.obj("saved").ids("remove").isNotEmpty()) calls += body.obj("saved").toString()
            after?.invoke()
            return row("id" to "list","saved" to row("rev" to rev,"size" to 1))
        }
        override suspend fun save(name: String, data: RowData) { disk[name] = data }
        override suspend fun read(name: String) = disk[name]
        override suspend fun names(prefix: String) = disk.keys.filter { it.startsWith(prefix) }
        override suspend fun remove(name: String) { disk -= name }
    }
    private val scope = CoroutineScope(SupervisorJob()+Dispatchers.Unconfined)
    private fun Fake.work() = WorkStore(SampleBob(scope),scope,empty,this)

    @Test fun typedTextIsKeptKeyByKey() = runBlocking {
        val fake = Fake().apply { elsewhere("milk" to "1") }
        val w = fake.work()
        assertEquals(mapOf("milk" to "1"),w.typed.open(list).typed)
        w.typed.changed("list",mapOf("tea" to "2"),listOf("milk"))
        assertTrue(fake.calls.isEmpty())
        w.typed.flush("list")
        assertEquals(mapOf("tea" to "2"),fake.store)
        assertEquals(1,fake.calls.size)
        w.typed.flush("list")
        assertEquals(1,fake.calls.size)
        // After a restart it is all there.
        assertEquals(mapOf("tea" to "2"),Fake(fake.disk).apply { online = false }.work().typed.open(list).typed)
    }

    @Test fun aChangeGoesAwayOnItsOwn() = runBlocking {
        val fake = Fake()
        val w = fake.work()
        w.typed.open(list)
        w.typed.changed("list",mapOf("a" to "1"),emptyList())
        delay(100)
        w.typed.changed("list",mapOf("a" to "12"),emptyList())
        assertTrue(fake.calls.isEmpty())
        withTimeout(3000) { while (fake.calls.isEmpty()) delay(20) }
        assertEquals(listOf("""{"set":{"a":"12"},"remove":[]}"""),fake.calls)
    }

    @Test fun offlineTextWaitsAndKeepsWhatOthersDid() = runBlocking {
        val fake = Fake().apply { elsewhere("a" to "old","b" to "old") }
        val first = fake.work()
        first.typed.open(list)
        fake.online = false
        first.typed.changed("list",mapOf("a" to "mine"),emptyList())
        first.typed.flush("list")
        assertTrue(fake.calls.isEmpty())
        // The app ends. Meanwhile somebody changes another part.
        fake.elsewhere("b" to "theirs")
        val w = fake.work()
        fake.online = true
        w.connected(sampleOffers)
        assertEquals(mapOf("a" to "mine","b" to "theirs"),fake.store)
        assertEquals(listOf("""{"set":{"a":"mine"},"remove":[]}"""),fake.calls)
        assertFalse(w.typed.clash("list"))
    }

    @Test fun theSamePartOnTwoDevicesIsAsked() = runBlocking {
        for (own in listOf(true,false)) {
            val fake = Fake().apply { elsewhere("a" to "old") }
            val w = fake.work()
            w.typed.open(list)
            fake.online = false
            w.typed.changed("list",mapOf("a" to "mine","c" to "new"),emptyList())
            fake.elsewhere("a" to "theirs")
            fake.online = true
            w.typed.flush("list")
            assertTrue(w.typed.clash("list"))
            assertEquals(mapOf("a" to "theirs","c" to "new"),fake.store)
            assertTrue(w.message,w.message.contains("“Shopping” was changed here and on another device"))
            w.typed.choose("list",own)
            assertFalse(w.typed.clash("list"))
            assertEquals(if (own) "mine" else "theirs",fake.store["a"])
            assertEquals(fake.store,w.typed.open(list).typed)
        }
    }

    @Test fun anAnswerThatWasLostIsNotAClash() = runBlocking {
        val fake = Fake().apply { elsewhere("a" to "old") }
        val w = fake.work()
        w.typed.open(list)
        w.typed.changed("list",mapOf("a" to "mine"),emptyList())
        fake.elsewhere("a" to "mine") // It did arrive.
        w.typed.flush("list")
        assertFalse(w.typed.clash("list"))
        assertTrue(w.typed["list"]!!.mine.isEmpty())
        assertTrue(fake.calls.isEmpty())
    }

    @Test fun typingGoesOnWhileItIsSent() = runBlocking {
        val fake = Fake()
        val w = fake.work()
        w.typed.open(list)
        w.typed.changed("list",mapOf("a" to "1"),emptyList())
        var times = 0
        fake.answer = { if (++times == 2) w.typed.changed("list",mapOf("a" to "12"),emptyList()) }
        w.typed.flush("list")
        assertEquals("12",fake.store["a"])
        assertTrue(w.typed["list"]!!.mine.isEmpty())
    }

    @Test fun typingFasterThanBobAnswersIsNotAClash() = runBlocking {
        val fake = Fake()
        val w = fake.work()
        w.typed.open(list)
        w.typed.changed("list",mapOf("a" to "1"),emptyList())
        // Bob takes it, but the answer is lost, and more is typed.
        var times = 0
        fake.after = { if (++times == 2) throw java.io.IOException() }
        w.typed.flush("list")
        assertEquals("1",fake.store["a"])
        w.typed.changed("list",mapOf("a" to "12"),emptyList())
        w.typed.flush("list")
        assertFalse(w.typed.clash("list"))
        assertEquals("12",fake.store["a"])
        assertTrue(w.typed["list"]!!.let { it.mine.isEmpty() && it.tried.isEmpty() && it.stale.isEmpty() })
    }

    @Test fun aSendingIsNotCutShort() = runBlocking {
        val fake = Fake()
        val w = fake.work()
        w.typed.open(list)
        val slow = CompletableDeferred<Unit>()
        var done = false
        fake.wait = { slow.await(); done = true }
        w.typed.changed("list",mapOf("a" to "1"),emptyList())
        delay(500)
        w.typed.changed("list",mapOf("a" to "12"),emptyList())
        slow.complete(Unit)
        assertTrue(done)
        withTimeout(3000) { while (fake.store["a"] != "12") delay(20) }
        assertFalse(w.typed.clash("list"))
    }

    @Test fun aPartThatIsOldOnTheScreenIsNotWrittenBlindly() {
        val page = Typed("x",rev = 1,store = mapOf("a" to "1","b" to "1")).meet(2,mapOf("a" to "2","b" to "1"))
        assertEquals(setOf("a"),page.stale)
        assertTrue(page.clash.isEmpty())
        assertEquals(setOf("a"),page.change(mapOf("a" to "1+"),emptyList()).clash)
        assertTrue(page.change(mapOf("b" to "2"),emptyList()).clash.isEmpty())
        assertTrue(page.fresh().change(mapOf("a" to "3"),emptyList()).clash.isEmpty())
        // Removed there, changed here.
        assertEquals(setOf("b"),page.change(mapOf("b" to "2"),emptyList()).meet(3,mapOf("a" to "2")).clash)
    }

    @Test fun textForADeletedAppWaitsUntilItIsBack() = runBlocking {
        val fake = Fake().apply { elsewhere("a" to "old") }
        val first = fake.work()
        first.typed.open(list)
        fake.online = false
        first.typed.changed("list",mapOf("a" to "Eggs"),emptyList())
        fake.deleted = true
        fake.online = true
        first.typed.flush("list")
        assertTrue(first.message,first.message.contains("“Shopping” was deleted. What you typed is still on this device"))
        // Asked once more after a restart, and not told twice.
        val w = fake.work()
        assertEquals("",w.message)
        w.load("/library")?.await()
        assertEquals(listOf("list"),w.typed.deleted.map { it.id })
        assertEquals(mapOf("a" to "Eggs"),w.typed.open(list).typed)
        assertTrue(fake.calls.isEmpty())
        fake.deleted = false
        w.load("/library")?.await()
        assertEquals(mapOf("a" to "Eggs"),fake.store)
        assertTrue(w.typed.deleted.isEmpty())
        assertNull(w.typed.trouble("list"))
    }

    @Test fun anOpenPageGoesOnAfterItsAppWasDeleted() = runBlocking {
        val fake = Fake()
        val w = fake.work()
        w.typed.open(list)
        w.preview = list
        fake.deleted = true
        w.typed.changed("list",mapOf("a" to "One"),emptyList())
        w.typed.flush("list")
        assertEquals("This app was deleted. Your text is still on this device.",w.typed.trouble("list"))
        assertEquals("",w.message) // The page itself says it.
        fake.deleted = false
        w.typed.changed("list",mapOf("b" to "Two"),emptyList())
        w.typed.flush("list")
        assertEquals(mapOf("a" to "One","b" to "Two"),fake.store)
        assertNull(w.typed.trouble("list"))
    }

    @Test fun whatWaitsForADeletedAppCanBeThrownAway() = runBlocking {
        val fake = Fake()
        val w = fake.work()
        w.typed.open(list)
        w.typed.changed("list",mapOf("a" to "One"),emptyList())
        fake.deleted = true
        w.typed.flush("list")
        assertEquals(1,w.typed.deleted.size)
        w.typed.drop("list")
        assertTrue(w.typed.deleted.isEmpty())
        assertTrue(fake.disk.keys.none { it.startsWith("typed:") || it.startsWith("page:") })
    }

    @Test fun aDeletedAppWithNothingWaitingDoesNotOpen() = runBlocking {
        val fake = Fake()
        val w = fake.work()
        w.typed.open(list)
        fake.deleted = true
        assertEquals(404,(runCatching { w.typed.open(list) }.exceptionOrNull() as GatewayError).status)
        assertTrue(w.typed.deleted.isEmpty())
    }

    @Test fun theQuestionShowsWhatDiffers() {
        fun page(here: String?, there: String?) = Typed("x",store = there?.let { mapOf("items" to it) }.orEmpty(),mine = mapOf("items" to here),clash = setOf("items"))
        fun list(vararg names: String) = names.joinToString(",","[","]") { """{"id":"k1","text":"$it","done":false,"at":"2026-12-30T08:00:00Z"}""" }
        assertEquals("FromPhone" to "FromPC, Tea",page(list("Milk","FromPhone"),list("Milk","FromPC","Tea")).sides())
        assertEquals("two" to "three",page("one\ntwo","one\nthree").sides())
        assertEquals("Removed" to "Milk",page(null,list("Milk")).sides())
        assertEquals("Nothing more" to "Tea",page(list("Milk"),list("Milk","Tea")).sides())
        // Only a tick differs: the question says it without the lists.
        assertEquals("Nothing more" to "Nothing more",page("""[{"text":"Milk","done":true}]""",list("Milk")).sides())
        assertEquals(161,page("x".repeat(9999),"y").sides().first.length)
    }

    @Test fun aWebsiteThatKeepsAskingGetsAWayOut() {
        var now = 1000L
        val nagging = Nagging { now }
        fun asks(wait: Long): Boolean { now += wait; return nagging.again().also { now += 700; nagging.answered() } }
        assertEquals(listOf(false,false,true,true),List(4) { asks(10) })
        // Somebody who had time for the header needs no other way.
        assertFalse(asks(5000))
        assertFalse(asks(300))
        assertTrue(asks(300))
        assertEquals(listOf(false,false),List(2) { asks(60_000) })
    }

    @Test fun moreTilesOnlyWhereThereIsRoom() {
        for (phone in listOf(328f,379f)) {
            assertEquals(3,tilesAcross(phone,false))
            assertEquals(2,tilesAcross(phone,true))
        }
        assertEquals(7,tilesAcross(1168f,false))
        assertEquals(6,tilesAcross(1168f,true))
    }

    @Test fun aPhoneThatMayOnlyLookKeepsNothing() = runBlocking {
        val fake = Fake().apply { role = "chat"; elsewhere("a" to "1") }
        val w = fake.work()
        assertFalse(w.typed.keeps)
        assertEquals(mapOf("a" to "1"),w.typed.open(list).typed)
        w.typed.changed("list",mapOf("a" to "2"),emptyList())
        w.typed.flush("list")
        assertEquals(mapOf("a" to "1"),fake.store)
        assertTrue(fake.disk.keys.none { it.startsWith("typed:") || it.startsWith("page:") })
    }

    @Test fun anOldServerKeepsNothingAsBefore() = runBlocking {
        val fake = Fake().apply { old = true }
        val w = fake.work()
        assertNull(w.typed.open(list).typed)
        assertNull(w.typed["list"])
        val before = row("id" to "list","name" to "Shopping","opens" to null)
        assertFalse(before.knowsPages())
        assertFalse(before.opens())
        assertTrue(before.with("opens" to "anywhere").opens())
    }

    @Test fun aPageThatWasNeverOpenedNeedsBob() = runBlocking {
        val why = runCatching { Fake().apply { online = false }.work().typed.open(list) }.exceptionOrNull() as GatewayError
        assertTrue(why.detail,why.detail.contains("opens when Bob is connected"))
    }

    @Test fun aPageIsNotTakenAtItsWord() {
        assertEquals(mapOf("a" to "1") to listOf("b"),typedChange("""{"set":{"a":"1","c":2},"remove":["b"]}"""))
        for (bad in listOf(null,"","[]","{}","""{"set":{}}""","x".repeat(2*ROOM+1))) assertNull(typedChange(bad))
        val script = pageBridge(mapOf("a" to "TELLS </script> \"quoted\""),false)
        assertTrue(script.contains(""""a":"TELLS </script> \"quoted\"""""))
        assertTrue(script.contains("tells = false"))
    }

    @Test fun aPageMayNotGrowWithoutEnd() = runBlocking {
        val fake = Fake()
        val w = fake.work()
        w.typed.open(list)
        w.typed.changed("list",mapOf("a" to "x".repeat(ROOM)),emptyList())
        w.typed.changed("list",(0..KEYS).associate { "k$it" to "" },emptyList())
        assertTrue(w.typed["list"]!!.mine.isEmpty())
    }

    @Test fun aChatKnowsItsApp() {
        val site = row("id" to "wiki","name" to "Wikipedia","url" to "https://en.wikipedia.org","project_id" to "p1")
        val apps = listOf(site,list)
        fun chat(title: String, project: String = "") = Conversation("c","assistant",title,projectId = project)
        assertEquals(site,apps.of(chat("App · Wikipedia")))
        assertEquals(list,apps.of(chat("App · Shopping")))
        assertEquals(site,apps.of(chat("A plan","p1")))
        assertNull(apps.of(chat("A plan")))
        assertNull(apps.of(chat("App · Gone")))
        // Two with the same name: only the project can tell.
        assertNull((apps + site.with("id" to "wiki2","project_id" to "p2")).of(chat("App · Wikipedia")))
        assertEquals(120,chatTitle("x".repeat(300)).length)
    }

    @Test fun anAppIsEditedLikeEverythingElse() {
        val app = row("id" to "wiki","name" to "Wikipedia","summary" to "To look things up","url" to null,"revision" to 4)
        val form = row("type" to "library","original" to app)
        val fields = form.initialFields(java.time.LocalDate.now())
        assertEquals("To look things up",fields.str("notes"))
        assertTrue(form.formErrors(fields.with("url" to "wikipedia")).containsKey("url"))
        assertTrue(form.formErrors(fields.with("url" to "en.wikipedia.org")).isEmpty())
        assertEquals("https://en.wikipedia.org",form.fields(fields.with("url" to "en.wikipedia.org")).str("url"))
        assertEquals(JsonNull,form.fields(fields)["url"])
    }
}
