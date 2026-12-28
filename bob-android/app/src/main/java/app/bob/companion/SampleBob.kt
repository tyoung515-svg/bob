package app.bob.companion

import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.serialization.json.*

/** A single, local sample profile. Calls and stream updates are confined to the UI dispatcher. */
class SampleBob(
    private val scope: CoroutineScope,
    private val read: (String) -> String? = { null },
    private val write: (String, String) -> Unit = { _, _ -> },
    private val now: () -> Long = System::currentTimeMillis
) : BobClient {
    val sharedWork by lazy { WorkStore(this,scope) }
    private val defaults by lazy { Json.parseToJsonElement("""{"face_id": "builder", "effective": {"backend": "fjord", "model": "fjord-flash", "source": "conversation", "label": "fjord / Fjord Flash", "reason": null, "name": "Fjord Flash"}, "automatic": {"backend": "fjord", "model": "fjord-flash", "source": "default", "label": "fjord / Fjord Flash", "reason": null, "name": "Fjord Flash"}, "choices": [{"backend": "fjord", "model": "fjord-flash", "label": "fjord / Fjord Flash", "available": true, "reason": null, "name": "Fjord Flash", "where": "online"}, {"backend": "tern", "model": "tern-max", "label": "tern / Tern Max", "available": false, "reason": "This subscription has ended.", "name": "Tern Max", "where": "online"}, {"backend": "local", "model": "cedar-8b", "label": "local / Cedar 8B", "available": true, "reason": null, "name": "Cedar 8B", "where": "home"}], "effort": {"choices": ["low", "medium", "high"], "value": null}}""").jsonObject }
    override val models = MutableStateFlow(emptyMap<String,JsonObject>())
    override val projects = MutableStateFlow(listOf(buildJsonObject { put("id","guide"); put("name","Field guide") }))
    override suspend fun model(id: String, patch: JsonObject?) {
        val prefs = models.value[id] ?: defaults
        val pick = patch?.obj("model")
        val effective = if (pick == null) prefs.obj("effective") else prefs.items("choices").find {
            it.str("model") == pick.str("model")
        }?.let { merge(it,field("source",JsonPrimitive("conversation"))) } ?: prefs.obj("automatic")
        models.value += id to JsonObject(prefs + mapOf("effective" to effective, "effort" to
            if (effective.str("where") == "home") empty else JsonObject(defaults.obj("effort") +
                ("value" to (patch?.get("effort") ?: prefs.obj("effort")["value"] ?: JsonNull)))))
    }
    override suspend fun changeChat(id: String, action: String, title: String): Boolean {
        conversations.value = conversations.value.mapNotNull { c ->
            if (c.id != id) c else when (action) {
                "delete" -> null
                "rename" -> c.copy(title = title)
                "archive" -> c.copy(archived = !c.archived)
                "unread" -> c.copy(unread = true)
                else -> c.copy(pinned = !c.pinned)
            }
        }
        storeChats()
        return true
    }
    override suspend fun changeQueue(id: String, request: String, action: String, text: String): Boolean {
        val rows = messages.value[id].orEmpty()
        val row = rows.find { it.pending && it.request == request } ?: return false
        messages.value += id to when (action) {
            "remove" -> rows - row
            "now" -> rows.filterNot { it.pending } + row + rows.filter { it.pending && it != row }
            else -> rows.map { if (it == row) it.copy(text = text) else it }
        }
        if (action == "now") stop(id)
        return true
    }
    override val agents = MutableStateFlow(listOf(
        Agent("assistant","Assistant","star"), Agent("builder","Builder","tool"),
        Agent("scout","Scout","search"), Agent("writer","Writer","book"), Agent("planner","Planner","calendar")
    ))
    // Keep new conversation IDs stable so Android can restore their drafts after process death.
    private val created = read("added")?.let { Json.parseToJsonElement(it).jsonArray }.orEmpty().map {
        val row = it.jsonObject
        Conversation(row.str("id"),row.str("agent"),row.str("title"))
    }
    override val conversations = MutableStateFlow(created + listOf(
        Conversation("brief","assistant","Morning brief", true, projectId = "recipe", project = "Recipe box"),
        Conversation("cleanup","builder","Clean up exports", projectId = "garden", project = "Garden planner"),
        Conversation("compare","scout","Compare notebooks"),
        Conversation("guide","writer","Field guide", true, projectId = "guide", project = "Field guide"),
        Conversation("week","planner","Plan the week", projectId = "family", project = "Family call"),
        Conversation("notes","builder","Update the notes", projectId = "guide", project = "Field guide"),
        Conversation("pack","assistant","Packing list", projectId = "recipe", project = "Recipe box")
    ))
    private fun ago(minutes: Int) = now() - minutes * 60_000L
    private fun exchange(request: String, reply: String, minutes: Int, vararg steps: String) = listOf(
        Message(request,true,ago(minutes + 1)), Message(reply,false,ago(minutes),steps.toList(),suggestion = "Turn this into a checklist.",canSend = true)
    )
    override val messages = MutableStateFlow(created.associate { it.id to emptyList<Message>() } + mapOf(
        "brief" to exchange("What should I focus on today?", """
            ## A clear morning
            Start with the **field guide** while it’s quiet. Your outline is ready.

            - Review the opening paragraph
            - Choose a notebook for the trip
            - Leave a few minutes for packing

            | When | Focus | Time |
            | --- | --- | --- |
            | Morning | Writing | 45 min |
            | Afternoon | Packing | 20 min |
        """.trimIndent(), 2, "Read today’s tasks", "Grouped related notes", "Made a short plan"),
        "cleanup" to exchange("Which exports are safe to remove?", """
            I found three old previews. Here’s how to list them first.
            ```sh
            ls -lh previews/*.pdf
            ```
            I’ll wait for your decision before removing anything.
        """.trimIndent(), 5, "Checked the exports folder", "Compared three previews"),
        "compare" to exchange("Find a pocket notebook for sketching.", "I’m comparing paper weight, binding and size.", 7),
        "guide" to exchange("Write a short guide to sketching outdoors.", "I have the outline ready.", 9),
        "week" to exchange("Make room for a weekly review.", "Which day would you prefer?", 13),
        "notes" to exchange("Tidy up the headings.", "Two headings use different spacing.", 24),
        "pack" to exchange("What should I take on a sketch walk?", "1. A soft pencil\n2. A pocket notebook\n3. Water and a light jacket", 42)
    ))
    override val waiting = MutableStateFlow(listOf(
        Waiting("cleanup", "Delete three previews", listOf("Three PDF files in the previews folder", "The original drawings will stay in place"),
            "High risk", "These files will skip the trash.", "I checked that the drawings are saved separately.",
            "rm -- previews/draft-1.pdf previews/draft-2.pdf previews/draft-3.pdf"),
        Waiting("notes", "Edit the project notes", listOf("Two headings in the field guide", "No paragraphs will change"),
            "Low risk", "The previous version is saved.", "I’ll match the spacing used in the rest of the guide.",
            "sed -i 's/^##  /## /' field-guide.md"),
        Waiting("week", "Choose a review day", listOf("A weekly reminder at the end of the day"),
            "", "", "Which day works for you?", options = listOf("Friday", "Sunday"))
    ))
    override val running = MutableStateFlow(listOf(
        Running("guide","Writing the field guide",ago(2),listOf("Reviewed the outline","Drafting the guide")),
        Running("compare","Comparing notebooks",ago(7),listOf("Checked three sizes","Comparing paper weight"))
    ))

    // Read lazily so the recommended-look shortcut can launch without parsing the cache.
    override val look by lazy {
        val history = read("look")?.let { Json.parseToJsonElement(it).jsonArray }.orEmpty()
        MutableStateFlow(LookHistory(history.map {
            val row = it.jsonObject
            Revision(row.obj("patch"),row.str("note"),row.getValue("time").jsonPrimitive.long,row.str("author"))
        }))
    }
    private fun record(patch: JsonObject, note: String) {
        if (look.value.newer) return
        val history = LookHistory(look.value.revisions + Revision(patch,note,now()))
        write("look", buildJsonArray {
            history.revisions.forEach {
                add(buildJsonObject {
                    put("patch", it.patch)
                    put("author", it.author)
                    put("note", it.note)
                    put("time", it.time)
                })
            }
        }.toString())
        look.value = history
    }
    override suspend fun saveLook(patch: JsonObject, note: String) {
        record(merge(look.value.patch, patch), note)
    }
    override suspend fun undoLook(index: Int) {
        if (index in look.value.revisions.indices) record(look.value.undoAt(index), "Undid a change")
    }
    override suspend fun resetLook() = record(empty, "Back to recommended")

    private val jobs = mutableMapOf<String, Job>()
    private fun append(id: String, message: Message) {
        messages.value += id to (messages.value.getValue(id) + message)
    }
    private fun stream(id: String, text: String) {
        val work = running.value.firstOrNull { it.conversation == id } ?: return
        if (id in jobs) return
        append(id, Message("", false, now(), work.steps))
        jobs[id] = scope.launch {
            for (part in text.chunked(6)) {
                delay(85)
                val list = messages.value.getValue(id)
                val current = list.indexOfLast { !it.mine }
                messages.value += id to list.mapIndexed { i, row ->
                    if (i == current) row.copy(text = row.text + part) else row
                }
            }
            running.value = running.value.filterNot { it.conversation == id }
            jobs.remove(id)
            runNext(id)
        }
    }

    override fun open(id: String) {
        scope.launch { model(id) }
        conversations.value = conversations.value.map { if (it.id == id) it.copy(unread = false) else it }
        when (id) {
            "guide" -> stream(id, guide)
            "compare" -> stream(id, "## My pick\nA stitched pocket book opens flat and fits in a jacket. Choose heavier paper for ink and lighter paper for pencil.")
        }
    }
    private fun storeChats() {
        write("added", buildJsonArray {
            conversations.value.filter { it.id.startsWith("sample-") }.forEach {
                add(buildJsonObject { put("id",it.id); put("agent",it.agent); put("title",it.title) })
            }
        }.toString())
    }
    override suspend fun newConversation(agent: String, project: String): String {
        val id = "sample-" + java.util.UUID.randomUUID()
        messages.value += id to emptyList()
        conversations.value = listOf(Conversation(id, agent, "New conversation", projectId = project, project = projects.value.find { it.str("id") == project }?.str("name").orEmpty())) + conversations.value
        storeChats()
        return id
    }

    private fun sentKey(agent: String, text: String) = "sent" + strings(listOf(agent, text))
    override fun sentHere(agent: String, text: String) = read(sentKey(agent, text)) == "yes"
    override suspend fun send(id: String, text: String) {
        if (text.isBlank()) return
        if (running.value.any { it.conversation == id }) {
            append(id,Message(text,true,now(),request = java.util.UUID.randomUUID().toString(),delivery = Delivery.Next))
            return
        }
        val chat = conversations.value.first { it.id == id }
        write(sentKey(chat.agent, text), "yes")
        if (messages.value[id].isNullOrEmpty()) conversations.value = conversations.value.map {
            if (it.id == id) it.copy(title = text.lineSequence().first().take(56)) else it
        }
        if (id.startsWith("sample-")) storeChats()
        append(id, Message(text,true,now()))
        running.value += Running(id,"Writing a reply",now(),listOf("Read your message","Writing a reply"))
        stream(id, "I’ve added that to our conversation.\n\n**Next step**\nWe can turn it into a short checklist and choose what to do first.")
    }

    override suspend fun stop(id: String) {
        if (running.value.none { it.conversation == id }) return
        jobs.remove(id)?.cancel()
        running.value = running.value.filterNot { it.conversation == id }
        append(id, Message("Stopped.", false, now()))
        runNext(id)
    }

    private suspend fun runNext(id: String) {
        val rows = messages.value[id].orEmpty()
        val next = rows.firstOrNull { it.pending } ?: return
        messages.value += id to (rows - next)
        send(id,next.text)
    }

    override suspend fun answer(id: String, text: String) {
        if (text.isBlank() || waiting.value.none { it.conversation == id && it.options.isNotEmpty() }) return
        waiting.value = waiting.value.filterNot { it.conversation == id }
        append(id,Message(text,true,now()))
    }
    override suspend fun decide(id: String, approve: Boolean) {
        if (waiting.value.none { it.conversation == id && it.options.isEmpty() }) return
        waiting.value = waiting.value.filterNot { it.conversation == id }
        append(id,Message(if (approve) "Approved" else "Denied",true,now()))
    }
}

private val guide = """
    # Sketching outdoors
    Leave the studio with one pencil and a book that fits in your hand. A small kit makes it easier to stop whenever a shape catches your eye.

    ## Find a frame
    Look through a rectangle made with your fingers. Try the same subject twice, first with plenty of sky and then with the horizon high on the page. Pick the frame with the clearest silhouette.

    ## Start with three shapes
    1. Mark the lightest area and leave it untouched.
    2. Block the middle value with the side of your pencil.
    3. Join the darkest shadows into one connected shape.

    ## Watch the edges
    Follow the outline of a tree until it disappears against another branch. Let the line break there. A few missing edges can say more about distance than a page of details.

    ## A ten-minute exercise
    | Minutes | Exercise |
    | --- | --- |
    | 1–2 | Choose the frame |
    | 3–6 | Place the shadows |
    | 7–9 | Draw one detail |
    | 10 | Add a date |

    When the light changes, turn the page. Draw the same view with a different balance of light and shade. Side by side, the two sketches will remind you how the air felt.
""".trimIndent()
