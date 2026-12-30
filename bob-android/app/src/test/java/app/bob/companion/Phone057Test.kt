package app.bob.companion

import app.bob.companion.look.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test
import java.io.File
import java.time.*
import java.util.Locale

class Phone057Test {
    private fun read(file: String) = Json.parseToJsonElement(File("src/main/assets/look/$file.json").readText()).jsonObject
    private val engine = LookEngine(read("recommended"),read("catalog"))
    private fun obj(text: String) = Json.parseToJsonElement(text).jsonObject
    private val zone = ZoneId.of("Asia/Jakarta")

    @Test fun weeksStartOnMondayInEveryRegion() {
        val before = Locale.getDefault()
        try {
            for (region in listOf(Locale.US,Locale.UK,Locale.forLanguageTag("ar-EG"))) {
                Locale.setDefault(region)
                assertEquals(LocalDate.of(2026,12,28),LocalDate.of(2026,12,28).weekStart())
                assertEquals(LocalDate.of(2026,12,28),LocalDate.of(2027,1,3).weekStart())
            }
        } finally { Locale.setDefault(before) }
    }

    private fun request(at: Double, facts: String, details: String = "{}", id: String = "a$at") = obj("""{"kind":"approval","id":"$id",
        "status":"pending","at":$at,"data":{"summary":"work_change","details":$details},"about":{"title":"Change your calendar?",
        "facts":$facts,"risk":"low","risk_reason":"You can undo recent changes."}}""").waitingItem()!!

    @Test fun theLongestWaitComesFirst() {
        val question = obj("""{"question_id":"q","question":"Which day?","choices":[]}""").liveQuestion("c")!!
        val rows = listOf(question,request(300.5,"[]"),request(100.25,"[]").copy(risk = "Low risk"),request(200.0,"[]").copy(risk = "High risk"))
        assertEquals(listOf("a100.25","a200.0","a300.5","q"),rows.longestFirst().map { it.source.str("id") })
    }

    @Test fun storedValuesGetWords() {
        val item = request(1.0,"""[{"label":"Change","value":"Change Drive to the lake for 2027-01-02 at 08:15."},
            {"label":"Start","value":"2027-01-02T08:15:00+07:00 (was: 2027-01-02T08:30:00+07:00)"},{"label":"Minutes","value":"180 (was: 165)"}]""",
            """{"kind":"calendar","action":"change","summary":"Change Drive to the lake for 2027-01-02 at 08:15.",
            "changes":{"minutes":[165,180],"start":["2027-01-02T08:30:00+07:00","2027-01-02T08:15:00+07:00"],"remind":[null,60],"secret_revision":[1,2]}}""")
        assertEquals(listOf(Detail("Change","Change Drive to the lake."),
            Detail("When","Saturday 2 January, 08:15","Saturday 2 January, 08:30"),
            Detail("Length","3 h","2 h 45 min"),Detail("Reminder","1 h before","None"),Detail("Secret revision","2","1")),item.details(zone,"HH:mm"))
        assertEquals("Length · 3 h (was: 2 h 45 min)",item.details(zone,"HH:mm")[2].text)
        // Nothing but the card: the times in it still get words.
        val bare = item.copy(source = obj("{}")).details(zone,"h:mm a")
        assertEquals("Saturday 2 January, 8:15 AM",bare[1].value)
        assertEquals("Saturday 2 January, 8:30 AM",bare[1].old)
    }

    private fun change(facts: String, changes: String, action: String = "change", summary: String = "Change Yoga.") =
        request(1.0,facts,"""{"kind":"calendar","action":"$action","summary":"$summary","changes":$changes}""")

    // Seen on 2026-12-29: the card said only "Change Yoga." and Approve made it every 2 weeks.
    @Test fun aChangeOfHowOftenIsOnTheCard() {
        val item = change("""[{"label":"Every","value":"2 (was: 1)"},{"label":"Change","value":"Change Yoga."}]""","""{"every":[1,2]}""")
        for (whole in listOf(false,true)) assertEquals(listOf(Detail("Change","Change Yoga."),
            Detail("Repeats","Every 2nd time","Every time")),item.details(zone,"HH:mm",whole))
        // "Weekly" alone does not say how often: the interval that stays is not in the request.
        assertEquals(Detail("Repeats","Weekly","Daily"),
            change("""[{"label":"Repeat","value":"weekly (was: daily)"}]""","""{"repeat":["daily","weekly"]}""").details(zone,"HH:mm")[1])
        assertEquals(Detail("Repeats","Every 2 weeks","Never"),
            change("""[{"label":"Every","value":"2 (was: 1)"}]""","""{"every":[1,2],"repeat":["none","weekly"]}""").details(zone,"HH:mm")[1])
    }

    @Test fun nothingThatChangesIsLeftOut() {
        val facts = """[{"label":"Minutes","value":"60 (was: 45)"},{"label":"Colour","value":"green (was: blue)"}]"""
        fun shown(changes: String, action: String = "change") = change(facts,changes,action).details(zone,"HH:mm").drop(1)
        val length = Detail("Length","1 h","45 min")
        assertEquals(listOf(length,Detail("Time zone","Lisbon","Jakarta"),Detail("Type","Tool","App"),Detail("Icon","Leaf","None"),
            Detail("Colour","green","blue")),shown("""{"minutes":[45,60],"zone":["Asia/Jakarta","Europe/Lisbon"],"kind":["app","tool"],"icon":[null,"leaf"]}"""))
        // Bob has its own line for what this app does not know. Without one, the name of the field has to do.
        assertEquals(listOf(length,Detail("Colour","green","blue")),shown("""{"minutes":[45,60],"color":["blue","green"]}"""))
        assertEquals(listOf(length,Detail("Colour","green","blue"),Detail("Color","green","blue"),Detail("Sound file","Changed")),
            shown("""{"minutes":[45,60],"color":["blue","green"],"sound_file":[null,{"id":1}]}"""))
        // Every field that Bob can name has words here, whatever else changes with it.
        for (key in "agent.task agent.team agent.workflow agent.max_calls title name who start zone minutes repeat every until remind notes project_id conversation_id done due before_id place kind status summary icon".split(" "))
            assertEquals(key,2,change("""[{"label":"Every","value":"x"}]""","""{"$key":["1","2"]}""").details(zone,"HH:mm").size)
        // Several changes that share one line of the card.
        val grouped = change("""[{"label":"Details","value":"Every: 2 (was: 1) · Minutes: 60 (was: 45)"}]""","""{"minutes":[45,60],"every":[1,2]}""")
        assertEquals(listOf(length,Detail("Repeats","Every 2nd time","Every time")),grouped.details(zone,"HH:mm").drop(1))
    }

    @Test fun aNewEntryElsewhereSaysWhere() {
        fun shown(place: String, start: String) = change("""[{"label":"Start","value":"$start"}]""","""{"start":[null,"$start"],
            "zone":[null,"$place"],"repeat":["none","weekdays"]}""","create","Add Call for 2027-01-04 at 20:00 ($place).").details(zone,"h:mm a")
            .also { assertEquals(Detail("Change","Add Call."),it[0]) }.drop(1)
        assertEquals(listOf(Detail("When","Tuesday 5 January, 8:00 AM"),Detail("Repeats","Weekdays in New York"),Detail("Time zone","New York")),
            shown("America/New_York","2027-01-04T20:00:00-05:00"))
        assertEquals(listOf(Detail("When","Monday 4 January, 8:00 PM"),Detail("Repeats","Weekdays")),
            shown("Asia/Jakarta","2027-01-04T20:00:00+07:00"))
    }

    // Bob writes 16:00. The rest of the phone may say 4:00 PM.
    @Test fun timesUseTheClockOfThePhone() {
        val lines = listOf("What" to "Add Film at 20:00","When" to "Saturday 2 January, 16:00 (was 0:10)","Due" to "Friday 8 January, 10:00 UTC+5:30",
            "Reminder" to "18:00 the day before (was 9:00 on the day)","Time zone" to "New York, where it is 20:00 then","Notes" to "Doors 19:30")
        val facts = lines.joinToString(",","[","]") { (label,value) -> """{"label":"$label","value":"$value"}""" }
        val words = lines.joinToString(",","{","}") { (label,value) -> "\"$label\":\"$value\"" }
        val item = request(1.0,facts,words)
        fun shown(pattern: String, whole: Boolean = false) = item.details(zone,pattern,whole).map { it.text }
        val twelve = listOf("What · Add Film at 20:00","When · Saturday 2 January, 4:00 PM (was 12:10 AM)","Due · Friday 8 January, 10:00 AM UTC+5:30",
            "Reminder · 6:00 PM the day before (was 9:00 AM on the day)","Time zone · New York, where it is 8:00 PM then","Notes · Doors 19:30")
        assertEquals(twelve,shown("h:mm a"))
        assertEquals("When · Saturday 2 January, 16:00 (was 00:10)",shown("HH:mm")[1])
        assertEquals("Saturday 2 January, 4:00 PM (was 12:10 AM)",item.copy(source = obj("""{"data":{"summary":"work_change","details":$words}}"""))
            .details(zone,"h:mm a",whole = true)[1].value)
        assertEquals("Details · Title: Film 20:00 · Reminder: 6:00 PM the day before · For: you",request(1.0,
            """[{"label":"Details","value":"Title: Film 20:00 · Reminder: 18:00 the day before · For: you"}]""").details(zone,"h:mm a")[0].text)
        // Bob already wrote it for a look with a 12-hour clock.
        assertEquals("When · Sunday, 8:15 PM",request(1.0,"""[{"label":"When","value":"Sunday, 8:15 PM"}]""").details(zone,"h:mm a")[0].text)
        assertEquals("When · Sunday, 20:15",request(1.0,"""[{"label":"When","value":"Sunday, 8:15 PM"}]""").details(zone,"HH:mm")[0].text)
    }

    @Test fun aNewEntryHasNoOldValues() {
        val item = request(1.0,"""[{"label":"Start","value":"2027-01-02T08:15:00+07:00 (was: nothing)"}]""",
            """{"action":"create","summary":"Add Lunch for 2027-01-02 at 08:15.","changes":{"title":["","Lunch"],"notes":["",""],
            "agent.team":[null,"balance-budget"],"agent.max_calls":[null,20],"start":[null,"2027-01-02"],"repeat":["none","weekly"],"every":[1,2]}}""")
        assertEquals(listOf(Detail("Change","Add Lunch."),Detail("When","Saturday 2 January"),
            Detail("Team","Balance budget"),Detail("Limit","At most 20 steps"),Detail("Title","Lunch"),Detail("Repeats","Every 2 weeks")),item.details(zone,"HH:mm"))
    }

    @Test fun wordsFromBobStayAsTheyAre() {
        val item = request(1.0,"""[{"label":"When","value":"Saturday 2 January, 8:15 (was: 8:30)"},{"label":"Name","value":"Tea (green)"},{"value":"3 files"}]""",
            """{"changes":{"start":["2027-01-02T08:30:00+07:00","2027-01-02T08:15:00+07:00"]}}""")
        assertEquals(listOf(Detail("When","Saturday 2 January, 8:15 AM","8:30 AM"),Detail("Name","Tea (green)"),Detail("","3 files")),
            item.details(zone,"h:mm a"))
    }

    // The words Bob's server sends since 2026-12-29.
    @Test fun aShortenedCardOpensTheWholeList() {
        val facts = """[{"label":"What","value":"Change Drive to the lake"},
            {"label":"When","value":"Saturday 2 January, 8:15 (was 8:30)"},{"label":"Notes","value":"Bring the … (shortened)"}]"""
        val item = obj("""{"kind":"approval","id":"a","status":"pending","data":{"summary":"work_change",
            "details":{"What":"Change Drive to the lake","When":"Saturday 2 January, 8:15 (was 8:30)","Notes":"Bring the keys\nand the map"},
            "text":"What: Change Drive to the lake"},"about":{"title":"Change your calendar?","facts":$facts,"risk":"low"}}""").waitingItem()!!
        assertFalse(item.complete)
        assertEquals(Detail("When","Saturday 2 January, 08:15 (was 08:30)"),item.details(zone,"HH:mm")[1])
        assertEquals(listOf(Detail("What","Change Drive to the lake"),Detail("When","Saturday 2 January, 08:15 (was 08:30)"),
            Detail("Notes","Bring the keys\nand the map")),item.details(zone,"HH:mm",whole = true))
        // Stored values, and the files of another kind of request, are not such a list.
        val old = request(1.0,"[]","""{"summary":"Move A.","changes":{"status":["planned","done"]}}""")
        assertTrue(old.written().isEmpty())
        assertTrue(obj("""{"kind":"approval","id":"b","data":{"action_type":"file_write","details":{"path":"a.txt","content":"x"}},
            "about":{"title":"Write?"}}""").waitingItem()!!.written().isEmpty())
    }

    @Test fun theAccentThatIsShownIsMarked() {
        fun look(text: String) = engine.resolve(obj(text))
        assertEquals("",look("{}").accent("light"))
        assertEquals("#08796a",look("""{"accent":"#08796A"}""").accent("dark"))
        val own = look("""{"theme":"light","accent":"#08796a","colors":{"light":{"action":"#8a2f5c","link":"#8a2f5c","canvas":"#fff8ec"}}}""")
        assertEquals("#8a2f5c",own.accent("dark"))
        assertEquals("#8a2f5c",own.colors("light")["action"])
        // Another accent takes the place of the look's own colour and leaves its paper alone.
        val saved = merge(own.mine,own.withAccent("#176aa0"))
        val next = engine.resolve(saved)
        assertEquals("#176aa0",next.accent("light"))
        assertEquals("#176aa0",next.colors("light")["action"])
        assertEquals("#fff8ec",next.colors("light")["canvas"])
        assertEquals("",engine.resolve(merge(own.mine,own.withAccent(""))).accent("light"))
        assertEquals(field("accent",JsonPrimitive("#176aa0")),look("{}").withAccent("#176aa0"))
    }

    @Test fun anEntryNamesItsAgent() {
        val agents = listOf(Agent("planner","Planner",""),Agent("builder","Builder",""))
        val chats = listOf(Conversation("c","builder","Pictures"))
        val item = row("kind" to "entry","who" to "agent","face_id" to null,"conversation_id" to null)
        fun entry(agent: String = "{}", more: String = "") = obj("""{"agent":$agent$more}""")
        assertEquals("planner",item.with("face_id" to "planner").doer(empty,chats,agents).first)
        assertEquals("builder",item.with("conversation_id" to "c").doer(empty,chats,agents).first)
        assertEquals("planner",item.doer(entry(more = ""","created_by":{"kind":"agent","name":"Planner"}"""),chats,agents).first)
        assertEquals("" to "Balance budget",item.doer(entry("""{"team":"balance-budget"}""",""","conversation_id":"c""""),chats,agents))
        assertEquals("" to "Weekly plan",item.doer(entry("""{"team":null,"workflow":{"id":"w1","name":"Weekly plan"}}"""),chats,agents))
        assertEquals("" to "Agent",item.doer(entry(more = ""","created_by":{"kind":"person","name":"You"}"""),chats,agents))
    }

    @Test fun everyIconInTheCatalogHasADrawing() {
        val drawn = File("src/main/java/app/bob/companion/Components.kt").readText()
        for (id in read("catalog").ids("icons")) assertTrue(id,"    \"$id\" to \"" in drawn)
    }
}
