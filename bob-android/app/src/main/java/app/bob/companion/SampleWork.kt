package app.bob.companion

import app.bob.companion.look.*
import kotlinx.serialization.json.*
import java.time.*
import java.util.Base64

// Sample uses the same JSON boundaries as the phone link, including revision, move and undo.
fun compareChange(now: RowData, base: RowData?, wanted: RowData): RowData {
    val set = delta(now,wanted)
    val clashes = set.keys.filter { base == null || (base[it] ?: JsonNull) != (now[it] ?: JsonNull) }
    return if (clashes.isEmpty()) row("set" to set) else row("conflict" to strings(clashes))
}
fun reverseChange(now: RowData, before: RowData, after: RowData): RowData {
    val keys = delta(before,after).keys
    val set = keys.filter { now[it] == after[it] }.associateWith { before[it] ?: JsonNull }
    return row("set" to JsonObject(set),"left" to strings(keys.filter { it !in set && now[it] != before[it] }))
}

class LocalCalendar(private val data: RowData, private val zone: ZoneId, private val now: Instant) {
    private fun item(kind: String, source: RowData) = buildJsonObject {
        for (k in "id date start end state remind_at title who face_id conversation_id project_id project_name run_id proposal_id run_kind text activity".split(" "))
            put(k,source[k] ?: JsonNull)
        put("kind",kind)
    }
    fun items(day: LocalDate): List<RowData> = buildList {
        data.items("entries").forEach { e ->
            e.occurrences(day,day,zone).forEach { o ->
                val r = JsonObject(item("entry",e) + o)
                add(r.with("state" to r.clockState(now,zone)))
            }
        }
        for (t in data.items("tasks")) if (t.str("due").isNotEmpty()) {
            val r = item("task",t).with("who" to "person","start" to t["due"])
            if (r.touches(day,zone)) add(r.with("state" to t.with("kind" to "task").clockState(now,zone)))
        }
        for (run in data.items("runs")) {
            val end = run.str("ended_at").ifEmpty { null }?.moment()
            val state = when (run.str("status")) {
                "completed","replied" -> "finished"
                "needs_you","paused" -> run.str("status")
                "cancelled","stopped","suppressed" -> "stopped"
                "expired","blocked","failed","unknown","interrupted" -> "failed"
                else -> if (end == null) "working" else "failed"
            }
            val a = run.str("started_at").moment()
            val b = if (state == "working") null else end ?: a
            val r = item("run",run).with("who" to "agent","state" to state,"start" to a.iso(zone),"end" to b?.iso(zone))
            if (r.with("end" to (b ?: now).iso(zone)).touches(day,zone) ||
                state in listOf("paused","needs_you") && day == now.atZone(zone).toLocalDate()) add(r)
        }
    }.sortedBy { it.str("start") }

    fun dots(first: LocalDate,last: LocalDate) = JsonArray(first.daysThrough(last).map { day ->
        val rows = items(day)
        val mine = rows.count { it.str("kind") == "entry" && it.str("who") == "person" }
        row("date" to day,"you" to (mine > 0),"agents" to (mine < rows.size))
    }.toList())

    fun today(day: LocalDate, first: LocalDate): RowData {
        val lo = day.atStartOfDay(zone).toInstant()
        val hi = day.plusDays(1).atStartOfDay(zone).toInstant()
        val rows = items(day)
        val ended = rows.filter { it.str("kind") == "run" && it.str("end").isNotBlank() && it.str("end").localDay(zone) == day }
        val bars = rows.mapNotNull {
            if (it.str("start").length == 10 || it.str("state") == "ran") return@mapNotNull null
            val a = it.str("start").moment()
            val b = it.str("end").ifEmpty { null }?.moment() ?: if (it.str("state") == "working") null else a
            if (b != null && b < lo) return@mapNotNull null
            JsonObject(it.filterKeys { key -> key in listOf("who","face_id","id","kind","state") })
                .with("from" to maxOf(a,lo).iso(zone),"to" to if (b == null && now < hi) null else minOf(b ?: now,hi).iso(zone))
        }
        return row("date" to day,"zone" to zone,"from" to lo.iso(zone),"to" to hi.iso(zone),
            "items" to JsonArray(rows),"total" to rows.size,"map" to JsonArray(bars),"week" to dots(first,first.plusDays(6)),
            "earlier" to JsonObject(endedStates.associateWith { state -> JsonPrimitive(ended.count { it.str("state") == state }) }))
    }
}

class SampleWork(private val client: SampleBob) {
    private val zone = ZoneId.systemDefault()
    private val day = LocalDate.now()
    private fun at(hour: Int, minute: Int = 0) = day.atTime(hour,minute).atZone(zone).toInstant().iso(zone)
    private val agent = row("team" to "balance-budget","task" to "Compare this week’s prices with last week’s.","max_calls" to 50)
    private fun entry(id: String,title: String,start: String,minutes: Int, plan: RowData? = null) =
        row("id" to id,"title" to title,"start" to start,"zone" to zone,"minutes" to minutes,"revision" to 1,
            "agent" to plan,"who" to if (plan == null) "person" else "agent","repeat" to "none","every" to 1)
    private fun project(id: String,name: String,face: String,column: String = "in_progress",priority: String? = null) =
        row("id" to id,"name" to name,"board_column" to column,"faces" to strings(listOf(face)),"default_face_id" to face,"priority" to priority)
    private val app = row("id" to "recipe","name" to "Recipe box","project_id" to "recipe","kind" to "app","opens" to "anywhere")
    private var lists = mapOf(
        "projects" to listOf(project("garden","Garden planner","builder").with("activity" to row("is" to "needs_you","text" to "Check the files","conversation_id" to "cleanup")),
            project("recipe","Recipe box","builder",priority = "high").with("activity" to row("is" to "working","text" to "trying it for 10 people")),
            project("plants","Balcony planters","scout"),project("family","Family call","planner",priority = "low"),
            project("guide","Field guide","writer","review"),project("trip","Weekend trip","planner","planned")),
        "tasks" to listOf("Round to spoons and cups","Bigger text while cooking","Shopping list for the week","Write the recipe").mapIndexed { i,title ->
            row("id" to "task$i","revision" to 1,"title" to title,"project_id" to "recipe","conversation_id" to "brief",
                "due" to day.plusDays(4).takeIf { i == 2 },"done_at" to at(9).takeIf { i == 3 })
        },
        "calendar" to listOf(entry("lunch","Lunch with grandparents",at(12,30),90).with("notes" to "courtyard table"),
            entry("price","Weekly price check",Instant.now().minusSeconds(1440).iso(zone),30,agent),
            entry("water","Water the seedlings",at(17),0).with("repeat" to "daily","every" to 2,"remind" to 0),
            entry("call","Family call",at(19),45).with("conversation_id" to "week","project_id" to "family"),
            entry("news","Draft the Monday newsletter",at(21),60,agent.with("task" to "Draft the newsletter")).with("face_id" to "writer")),
        "library" to listOf(app,app.with("id" to "garden","name" to "Garden planner","project_id" to "garden","opens" to "pc"),
            app.with("id" to "map","name" to "Market map","project_id" to null,"opens" to null)))
    private val history = mutableMapOf<Int,Map<String,List<RowData>>>()
    init { client.projects.value = lists.getValue("projects") }
    private var revision = 1
    private fun list(name: String) = lists[name].orEmpty()
    fun read(path: String): RowData {
        val args = path.substringAfter('?',"").split('&').associate { it.substringBefore('=') to it.substringAfter('=') }
        val key = path.substringBefore('?').drop(1)
        if (key.startsWith("projects")) {
            val projects = list("projects").map { p ->
                val tasks = list("tasks").filter { it["project_id"] == p["id"] }
                val open = tasks.filter { it.str("done_at").isBlank() }
                val chats = client.conversations.value.filter { it.projectId == p.str("id") }
                p.with("priority" to p["priority"],"tasks" to row("open" to open.size,"done" to tasks.size-open.size),
                    "due" to open.mapNotNull { it["due"].string() }.minOrNull(),"task_items" to JsonArray(tasks),
                    "conversation_count" to chats.size,"chats" to JsonArray(chats.map { row("id" to it.id,"title" to it.title,"face_id" to it.agent) }),
                    "files" to row("items" to JsonArray(listOf(row("name" to "Recipe notes.txt","path" to "notes")))),
                    "app" to list("library").find { it["project_id"] == p["id"] })
            }
            return if ('/' in key) projects.find { it.str("id") == key.substringAfter('/') } ?: empty else row("items" to JsonArray(projects))
        }
        if (key == "today" || key == "calendar") {
            val runs = listOf("builder","scout","writer","planner").mapIndexed { i,face ->
                row("id" to face,"face_id" to face,"status" to if (i<2) "running" else if (i==2) "failed" else "completed",
                    "started_at" to Instant.now().minusSeconds(240L + i*1800).iso(zone),
                    "ended_at" to Instant.now().minusSeconds(i*1800L).iso(zone).takeIf { i>=2 },
                    "title" to listOf("Recipe box","Balcony planters","Newsletter","Plan the week")[i])
            }
            val cal = LocalCalendar(row("entries" to JsonArray(list("calendar")),"tasks" to JsonArray(list("tasks")),
                "runs" to JsonArray(runs)),zone,Instant.now())
            fun date(k: String) = LocalDate.parse(args.getValue(k))
            return (if (key == "today") cal.today(date("date"),date("week_from"))
                else row("items" to JsonArray(date("from").daysThrough(date("to")).flatMap { cal.items(it) }.distinct().toList()),
                    "days" to cal.dots(date("from"),date("to"))))
                .with("entries" to JsonObject(list("calendar").associateBy { it.str("id") }))
        }
        return row("items" to JsonArray(list(key)))
    }

    fun write(path: String, method: String, body: RowData): RowData {
        if (path == "/api/builder/preview") {
            val page = """<style>body{background:#f8f2e7;color:#30261c;margin:8%;font:19px sans-serif}h1{font-family:serif}button{padding:16px;color:white;background:#36563e;border:0;border-radius:10px}</style>
                <h1>Pumpkin soup</h1><p>35 min, serves 4</p><button onclick="this.textContent='Simmer for 25 minutes'">Start cooking</button><h2>You need</h2>
                <p><input type=checkbox>800 g pumpkin, cubed</p><p><input type=checkbox>1 onion</p><p><input type=checkbox>750 ml vegetable stock</p><p><input type=checkbox>2 spoons of cream</p>"""
            return row("bytes_b64" to Base64.getEncoder().encodeToString(page.toByteArray()))
        }
        if (path == "/files/read") return row("content" to "Roast the pumpkin first. Add the cream just before serving.")
        if (path == "/work/undo") {
            lists = history.remove(body.num("change_id")) ?: lists
            return empty
        }
        val section = path.split('/')[1]
        val id = path.split('/').getOrNull(2) ?: body.str("id")
        val old = list(section).find { it.str("id") == id } ?: empty
        history[++revision] = lists
        var data = merge(old,compareChange(old,old,body).obj("set")).with("revision" to revision)
        if ("done" in body) data = data.with("done_at" to Instant.now().takeIf { body.flag("done") })
        if (path.endsWith("/run")) data = data.with("run_id" to "started")
        var rows = list(section).filterNot { it.str("id") == id }
        if (method != "DELETE") {
            val index = list(section).indexOf(old).takeIf { it >= 0 } ?: rows.size
            rows = rows.toMutableList().apply { add(index,data) }
        }
        if (path.endsWith("/board")) {
            val columns = JsonObject(stages.associateWith { stage -> strings(list(section).filter { it.str("board_column")==stage }.map { it.str("id") }) })
            val placed = place(columns,id,body.str("column"),body.str("before_id"),emptyList())
            rows = stages.flatMap { stage -> placed.ids(stage).mapIndexed { i,k ->
                rows.first { it.str("id") == k }.with("board_column" to stage,"board_position" to i)
            } }
        }
        lists = lists + (section to rows)
        return row("item" to data,"change_id" to revision,"state" to "ran")
    }
}
