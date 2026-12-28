package app.bob.companion

import app.bob.companion.link.*
import app.bob.companion.look.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test
import java.time.*
import java.time.format.DateTimeFormatter

// Everything that can happen to a reminder, on a pretend phone that takes the real decisions:
// askFirst, earlierDays and checkAlarms. "9:00 Dentist" rang on time, "9:10 Dentist late" was told once later.
class ReminderTableTest {
    private class Phone {
        var real: Instant = Instant.parse("2026-12-28T00:30:00Z") // 7:30 in Jakarta
        var ahead: Duration = Duration.ZERO // What the phone's clock is wrong by.
        var zone: ZoneId = ZoneId.of("Asia/Jakarta")
        var bob = linkedMapOf<String,RowData>()
        var status = Status.Connected
        var reachable = true // Bob answers again, also when the phone is still in the pause between two tries.
        var deaf = false // The connection looks fine, but nothing arrives.
        var on = true
        var alarm: Instant? = null
        var last: Instant = Instant.EPOCH
        var saved = empty
        val told = mutableListOf<String>()
        val rang = mutableListOf<String>()
        var known = setOf<String>()
        val now: Instant get() = real + ahead
        init { check(true) }

        private fun read(): RowData {
            val today = now.atZone(zone).toLocalDate()
            val items = (earlierDays(saved.str("from"),today) + (today to today.plusDays(61))).flatMap { (a,b) ->
                assertTrue(a.daysThrough(b).count() <= 62)
                bob.values.filterNot { it.flag("hidden") }.flatMap { e ->
                    e.occurrences(a,b,zone).map { it.with("id" to e["id"],"title" to e["title"],"run_id" to e["run_id"]) }
                }
            }
            return row("items" to JsonArray(items.filter { it.str("remind_at").isNotBlank() }),"to" to today.plusDays(61),
                "entries" to JsonObject(bob.filterKeys { id -> items.any { it.str("id") == id } }))
        }
        fun check(ask: Boolean) {
            if (ask && status != Status.Offline && reachable) status = Status.Connected
            val fresh = if (ask && status == Status.Connected) read() else null
            if (fresh != null) { last = now; deaf = false; known = bob.filterValues { !it.flag("hidden") }.keys.toSet() }
            if (saved.isEmpty() && fresh == null) return
            val plan = checkAlarms(saved,fresh,now,now,zone)
            saved = Json.parseToJsonElement(plan.keep.toString()).jsonObject
            alarm = plan.next
            val clock = now.atZone(zone).format(DateTimeFormatter.ofPattern("H:mm"))
            for (ring in plan.due) {
                told += "$clock ${ring.title}" + if (now > ring.at.plusSeconds(30)) " late" else ""
                rang += ring.id + "@" + ring.at
            }
            if (plan.missed > 0) told += "$clock ${plan.missed} missed"
        }
        fun wake(action: String) = check(askFirst(action,status,Duration.between(last,now).toMillis()))
        private fun changed() { if (on && status == Status.Connected && !deaf) check(true) }

        // Time passes until h:mm, days later. The phone wakes up at its own alarms.
        fun until(clock: String, days: Long = 0, seconds: Long = 0) {
            val end = LocalDate.of(2026,12,28).plusDays(days).atTime(LocalTime.parse(clock.padStart(5,'0')))
                .plusSeconds(seconds).atZone(ZoneId.of("Asia/Jakarta")).toInstant()
            while (on) {
                val next = alarm?.takeIf { it <= end + ahead } ?: break
                real = maxOf(real,next - ahead)
                alarm = null
                wake(if (now.atZone(zone).toLocalTime() == LocalTime.MIDNIGHT) "midnight" else "ring")
            }
            real = maxOf(real,end)
        }
        private fun moment(clock: String, days: Long) = if (clock.isEmpty()) LocalDate.of(2026,12,28).plusDays(days).toString()
            else LocalDate.of(2026,12,28).plusDays(days).atTime(LocalTime.parse(clock.padStart(5,'0')))
                .atZone(ZoneId.of("Asia/Jakarta")).toInstant().iso(ZoneId.of("Asia/Jakarta"))
        fun set(clock: String, title: String = "Dentist", days: Long = 0, remind: Int? = 0, repeat: String = "none") {
            bob[title] = row("id" to title,"title" to title,"start" to moment(clock,days),"zone" to "Asia/Jakarta","minutes" to 30,
                "repeat" to repeat,"remind" to remind,"created_at" to real,"updated_at" to real)
            changed()
        }
        fun edit(title: String = "Dentist", vararg f: Pair<String,Any?>) {
            bob[title] = bob.getValue(title).with(*f,"updated_at" to real)
            changed()
        }
        fun move(clock: String, title: String = "Dentist", days: Long = 0) = edit(title,"start" to moment(clock,days))
        // Neither changes when the entry was last edited.
        fun runNow(title: String = "Dentist") { bob[title] = bob.getValue(title).with("run_id" to "r"); changed() }
        fun hide(on: Boolean, title: String = "Dentist") { bob[title] = bob.getValue(title).with("hidden" to on); changed() }
        fun delete(title: String = "Dentist"): RowData = bob.remove(title)!!.also { changed() }
        fun undo(e: RowData) { bob[e.str("id")] = e.with("updated_at" to real); changed() }
        fun flight() { status = Status.Offline }
        fun lost() { status = Status.Unreachable; reachable = false }
        fun back() { status = Status.Connected; reachable = true; check(true) }
        fun off() { on = false; alarm = null }
        fun start() { on = true; last = Instant.EPOCH; if (status == Status.Connected) wake("boot") else check(false) }
        fun appKilled() { last = Instant.EPOCH }
        fun clockWrong(by: Duration) { ahead = by; wake("time") }
        fun fly(to: String) { zone = ZoneId.of(to); wake("zone") }
    }
    private val problems = mutableListOf<String>()
    private fun row(name: String, vararg expect: String, script: Phone.() -> Unit) {
        val phone = Phone()
        phone.script()
        phone.check(true) // Nothing may come twice, however often the phone looks.
        phone.check(false)
        if (phone.told != expect.toList()) problems += "$name: expected ${expect.toList()}, was ${phone.told}"
    }
    private fun end() = assertEquals("",problems.joinToString("\n"))

    @Test fun connected() {
        row("set, before its time") { set("9:00"); until("8:59") }
        row("set","9:00 Dentist") { set("9:00"); until("10:00") }
        row("set 10 min before","8:50 Dentist") { set("9:00",remind = 10); until("10:00") }
        row("two at the same time","9:00 Dentist","9:00 Bread") { set("9:00"); set("9:00","Bread"); until("10:00") }
        row("without a reminder") { set("9:00",remind = null); until("10:00") }
        row("moved to later","9:30 Dentist") { set("9:00"); until("8:30"); move("9:30"); until("10:00") }
        row("moved to earlier","8:45 Dentist") { set("9:00"); until("8:30"); move("8:45"); until("10:00") }
        row("moved into the past") { set("9:00"); until("8:30"); move("8:00"); until("10:00") }
        row("deleted") { set("9:00"); until("8:30"); delete(); until("10:00") }
        row("Run now before its time") { set("9:00"); until("8:30"); runNow(); until("10:00") }
        row("Run now after it rang","9:00 Dentist") { set("9:00"); until("9:10"); runNow(); until("10:00") }
        row("set after its own time") { until("9:10"); set("9:00"); until("10:00") }
        row("reminder added after its time") { set("9:00",remind = null); until("9:10"); edit("Dentist","remind" to 0); until("10:00") }
        row("rang, moved to later, first notice still there","9:00 Dentist","9:40 Dentist") {
            set("9:00"); until("9:10"); move("9:40"); until("10:00") }
        row("rang, notes changed","9:00 Dentist") { set("9:00"); until("9:10"); edit("Dentist","notes" to "x"); until("10:00") }
        row("rang, other reminder in the past","9:00 Dentist") { set("9:00"); until("9:10"); edit("Dentist","remind" to 20); until("10:00") }
        row("rang, deleted, undone","9:00 Dentist") { set("9:00"); until("9:10"); val e = delete(); until("9:11"); undo(e); until("10:00") }
        row("deleted just before, undone just after","9:01 Dentist late") {
            set("9:00"); until("8:59"); val e = delete(); until("9:01"); undo(e); until("10:00") }
        row("rang, project put away and back","9:00 Dentist") { set("9:00"); until("9:10"); hide(true); until("9:20"); hide(false); until("10:00") }
        row("changed, but the phone was not told for over an hour") {
            set("10:30"); deaf = true; until("8:30"); delete(); until("11:00") }
        row("moved, but the phone was not told for over an hour","10:40 Dentist") {
            set("10:30"); deaf = true; until("8:30"); move("10:40"); until("11:00") }
        end()
    }
    @Test fun withoutConnection() {
        for (way in listOf(Phone::flight,Phone::lost)) {
            val how = way.name
            row("$how, known","9:00 Dentist") { set("9:00"); way(this); until("9:10"); back(); until("10:00") }
            row("$how, known, away for hours","12:00 Dentist") { set("12:00"); way(this); until("13:00"); back() }
            row("$how, deleted elsewhere, cannot know","9:00 Dentist") { set("9:00"); way(this); delete(); until("9:10"); back(); until("10:00") }
            row("$how, deleted elsewhere, back in time") { set("9:00"); way(this); delete(); until("8:50"); back(); until("10:00") }
            row("$how, moved elsewhere, cannot know","9:00 Dentist","9:30 Dentist") {
                set("9:00"); way(this); move("9:30"); until("9:10"); back(); until("10:00") }
            row("$how, moved elsewhere, both times over","9:00 Dentist","9:40 Dentist late") {
                set("9:00"); way(this); move("9:30"); until("9:40"); back(); until("10:00") }
            row("$how, set elsewhere, back in time","9:00 Dentist") { way(this); set("9:00"); until("8:50"); back(); until("10:00") }
            row("$how, set elsewhere, back later","9:10 Dentist late") { way(this); set("9:00"); until("9:10"); back(); until("10:00") }
            row("$how, set elsewhere, another one rang meanwhile","9:05 Bread","9:10 Dentist late") {
                set("9:05","Bread"); way(this); set("9:00"); until("9:10"); back(); until("10:00") }
            row("$how, set elsewhere, midnight meanwhile","0:20 Dentist late") {
                way(this); set("23:50"); until("0:20",1); back(); until("1:00",1) }
            row("$how, set elsewhere, then its notes changed","9:10 Dentist late") {
                way(this); set("9:00"); until("9:05"); edit("Dentist","notes" to "x"); until("9:10"); back() }
            row("$how, set and deleted elsewhere") { way(this); set("9:00"); until("9:05"); delete(); until("9:10"); back() }
            row("$how, set elsewhere after its own time") { way(this); until("9:05"); set("9:00"); until("9:10"); back() }
            row("$how, set elsewhere, back after 13 hours","22:00 1 missed") { way(this); set("9:00"); until("22:00"); back() }
            row("$how, two days with a daily one","9:00 Pills","9:00 Pills","9:00 Pills") {
                set("9:00","Pills",repeat = "daily"); way(this); until("10:00",2); back() }
        }
        row("deleted, Bob is back during the pause between two tries") {
            until("8:20"); set("9:00"); until("8:40"); lost(); delete(); until("8:59"); reachable = true; until("10:00") }
        row("the same after some hours") { set("12:00"); lost(); delete(); until("11:59"); reachable = true; until("13:00") }
        end()
    }
    @Test fun restarts() {
        row("app ended by Android","9:00 Dentist") { set("9:00"); appKilled(); until("10:00") }
        row("stopped by force, opened without a connection","9:00 Dentist") { set("9:00"); flight(); off(); start(); until("10:00") }
        row("phone restarted before","9:00 Dentist") { set("9:00"); off(); until("8:40"); start(); until("10:00") }
        row("phone off at its time","9:10 Dentist late") { set("9:00"); off(); until("9:10"); start(); until("10:00") }
        row("phone off, on again in flight mode","9:10 Dentist late") { set("9:00"); off(); flight(); until("9:10"); start(); back() }
        row("phone off, deleted elsewhere") { set("9:00"); off(); delete(); until("9:10"); start(); until("10:00") }
        row("phone off, moved elsewhere","9:30 Dentist") { set("9:00"); off(); move("9:30"); until("9:10"); start(); until("10:00") }
        row("phone off, set elsewhere","9:10 Dentist late") { off(); set("9:00"); until("9:10"); start(); until("10:00") }
        row("phone off for 13 hours","22:00 1 missed") { set("9:00"); off(); until("22:00"); start() }
        row("off for days, one still to come","10:00 Trip late","10:00 2 missed") {
            set("9:00"); set("9:00","Bread",1); set("9:00","Trip",4,4320); off(); until("10:00",2); start() }
        row("rang, then the phone restarted","9:00 Dentist") { set("9:00"); until("9:10"); off(); until("9:20"); start(); until("10:00") }
        end()
    }
    @Test fun clockAndZone() {
        val hours = Duration.ofHours(2)
        row("clock two hours ahead and back","9:50 Dentist late","9:00 Dentist") {
            set("9:00"); until("7:50"); clockWrong(hours); until("7:55"); clockWrong(Duration.ZERO); until("10:00") }
        row("the same, put right two minutes before its time","10:57 Dentist late","9:00 Dentist") {
            set("9:00"); until("8:57"); clockWrong(hours); until("8:58"); clockWrong(Duration.ZERO); until("10:00") }
        row("the same without a connection, one still to come","12:00 Dentist") {
            set("12:00"); flight(); clockWrong(hours); clockWrong(Duration.ZERO); until("13:00") }
        row("the same, set elsewhere meanwhile","9:50 Dentist late") {
            clockWrong(hours.plusMinutes(30)); flight(); clockWrong(Duration.ZERO); until("8:00"); set("9:00"); until("9:50"); back() }
        row("clock put right by two seconds after it rang","9:00 Dentist") {
            set("9:00"); until("9:00"); clockWrong(Duration.ofSeconds(-2)); until("10:00") }
        row("clock was two hours late","9:20 Dentist late") { set("9:00"); clockWrong(hours.negated()); until("9:20"); clockWrong(Duration.ZERO); until("10:00") }
        row("another zone, the same moment","21:00 Dentist") { set("9:00"); fly("America/New_York"); until("10:00") }
        row("all day, rang, then flown west","9:00 Trip") { set("","Trip",remind = -540); until("10:00"); fly("America/New_York"); until("23:00") }
        row("all day, flown west before","9:00 Trip") { set("","Trip",remind = -540); fly("America/New_York"); until("23:00") }
        row("all day, flown east over 9 AM","11:00 Trip late") {
            set("","Trip",remind = -540); fly("Europe/Berlin"); until("10:59"); check(true); until("11:00"); fly("Asia/Jakarta"); until("23:00") }
        end()
    }
    @Test fun otherDays() {
        row("exactly at midnight","0:00 Bus") { set("0:00","Bus",1); until("1:00",1) }
        row("ten past midnight","0:10 Oven") { set("0:10","Oven",1); until("1:00",1) }
        row("a day before","9:00 Trip") { set("9:00","Trip",1,1440); until("10:00",2) }
        row("the evening before","18:00 Bins") { set("","Bins",1,360); until("10:00",2) }
        row("after midnight for an entry before it","0:30 Party") {
            set("23:30","Party",remind = -60); until("0:10",1); set("12:00","Lunch",3); until("1:00",1) }
        row("three days after its entry","9:00 Party") {
            set("9:00","Party",remind = -4320); for (day in 1L..2L) { until("12:00",day); check(true) }; until("10:00",3) }
        row("70 days after its entry","9:00 Party") {
            set("9:00","Party",remind = -100800); for (day in 1L..69L) { until("12:00",day); check(true) }; until("10:00",70) }
        row("two of them, far apart","9:00 Party","9:00 Fair") {
            set("9:00","Party",remind = -100800)
            for (day in 1L..73L) { until("12:00",day); if (day == 64L) set("9:00","Fair",64,-14400) else check(true) }
            until("10:00",74) }
        row("90 days before, told as soon as the phone can see it","0:00 Passport late") {
            set("9:00","Passport",100,129600); until("10:00",101) }
        row("every day","9:00 Pills","9:00 Pills","9:00 Pills") { set("9:00","Pills",repeat = "daily"); until("10:00",2) }
        end()
    }
    @Test fun firstPairingIsQuietAboutThePast() {
        val phone = Phone().apply { saved = empty; set("7:00"); set("9:00","Bread"); saved = empty; until("8:00"); check(true); until("10:00") }
        assertEquals(listOf("9:00 Bread"),phone.told)
    }
    // Thousands of random days. Each reminder is told once if it stood at its time, and never when known to be gone.
    @Test fun randomDays() {
        repeat(4000) { seed ->
            val r = java.util.Random(seed.toLong())
            val steps = mutableListOf<String>()
            val valid = mutableMapOf<String,Boolean>()
            val phone = Phone()
            var minute = 8*60
            var made = 0
            fun clock() = "%d:%02d".format(minute/60 % 24,minute%60)
            fun days() = (minute/1440).toLong()
            fun key(e: RowData) = e.str("id") + "@" + e.str("start").moment()
            repeat(14) {
                minute += 1 + r.nextInt(if (r.nextInt(4) == 0) 400 else 30)
                val seen = phone.rang.size
                val gone = if (phone.on && phone.status == Status.Connected) phone.known - phone.bob.keys else emptySet()
                phone.until(clock(),days())
                assertTrue("$seed $steps rang for a deleted one",phone.rang.drop(seen).none { it.substringBefore('@') in gone })
                phone.bob.values.forEach { if (it.str("start").moment() <= phone.real) valid[key(it)] = true }
                val title = phone.bob.keys.elementAtOrNull(r.nextInt(3))
                val ahead = minute + 1 + r.nextInt(120)
                val at = "%d:%02d".format(ahead/60 % 24,ahead%60)
                when (r.nextInt(9)) {
                    0,1 -> { steps += "${clock()} set $at"; phone.set(at,"e${made++}",(ahead/1440).toLong()) }
                    2 -> title?.let { steps += "${clock()} move $it $at"; phone.move(at,it,(ahead/1440).toLong()) }
                    3 -> title?.let { steps += "${clock()} delete $it"; phone.delete(it) }
                    4 -> { steps += "${clock()} flight"; phone.flight() }
                    5 -> if (phone.on) { steps += "${clock()} lost"; phone.lost() }
                    6 -> if (phone.on) { steps += "${clock()} back"; phone.back() }
                    7 -> if (phone.on) { steps += "${clock()} off"; phone.off() }
                    8 -> if (!phone.on) { steps += "${clock()} start"; phone.start() }
                }
            }
            minute += 200
            phone.until(clock(),days())
            if (!phone.on) phone.start()
            phone.back()
            phone.until(clock(),days())
            phone.bob.values.forEach { valid[key(it)] = true }
            assertEquals("$seed $steps twice",phone.rang.toSet().size,phone.rang.size)
            if (phone.told.none { "missed" in it }) {
                val lost = phone.bob.values.map(::key).filterNot { it in phone.rang }
                assertTrue("$seed $steps never told $lost",lost.isEmpty())
            }
        }
    }
}
