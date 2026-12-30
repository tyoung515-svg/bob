package app.bob.companion

import app.bob.companion.link.GatewayError
import app.bob.companion.link.id
import app.bob.companion.look.*
import kotlinx.serialization.json.*
import java.net.URLEncoder
import java.security.MessageDigest
import java.time.Instant
import java.util.UUID

fun pathId(id: String) = URLEncoder.encode(id,"UTF-8").replace("+","%20")

fun JsonObject.time(field: String = "created_at"): Long {
    val raw = id(field)
    return raw.toDoubleOrNull()?.let { (it * 1000).toLong() }
        ?: runCatching { Instant.parse(raw).toEpochMilli() }.getOrDefault(0)
}

fun preview(text: String): String {
    if (Regex("""^\s*\{\s*"events"\s*:""").containsMatchIn(text)) return ""
    return text.replace(Regex("""!?\[([^]]+)]\([^)]+\)"""),"$1")
        .replace(Regex("""(?m)^\s*(?:#+|>|[-*])\s+|[*`]|__|~~"""),"")
        .replace(Regex("""\b_([^_]+)_\b"""),"$1").trim()
}

fun JsonObject.conversation(seen: Long = 0) = Conversation(id(), str("face_id").ifEmpty { "assistant" },
    str("title").ifBlank { "Conversation" }, if ("unread" in this) flag("unread") else !conversationRead(time("updated_at"),seen),
    preview(str("last_message_preview")), flag("running"),time("updated_at"),
    str("project_name"),obj("activity").str("is"),obj("activity").str("text"), serverRead = "unread" in this, projectId = str("project_id"))

fun JsonObject.message(): Message? {
    if (str("role") !in setOf("user","assistant","agent")) return null
    val metadata = this["metadata"] as? JsonObject ?: runCatching {
        Json.parseToJsonElement(str("metadata")).jsonObject
    }.getOrDefault(empty)
    if (metadata.str("kind") == "wake_note") return null
    val trail = metadata.items("steps").map { it.step() }
    val failure = metadata.obj("failure")
    val reason = metadata.str("stopped_reason")
    val suggestion = if (failure.isEmpty() && reason.isEmpty()) metadata.obj("suggestion") else empty
    // An answer given on the PC is stored together with the question.
    val question = if (metadata.str("kind") == "operator_answer") metadata.str("question_id") else ""
    val content = str("content")
    val both = question.isNotEmpty() && content.startsWith("Operator answer to: ") && '\n' in content
    val asked = if (both) content.removePrefix("Operator answer to: ").substringBefore('\n') else ""
    return Message(if (both) content.substringAfter('\n') else content, str("role") == "user", time(),
        metadata.ids("steps").ifEmpty { trail.map { it.words() } }, id(), metadata.str("request_id"),
        if (metadata.flag("not_answered")) Delivery.Failed else Delivery.Sent,
        trail,suggestionOk(suggestion.str("text")).orEmpty(),suggestion.flag("send"),
        stopped = reason.isNotBlank(), stoppedReason = reason, failure = failure, question = question, asked = asked)
}

fun Message.finishedNormally() = !mine && !stopped && failure.isEmpty()

// A terminal frame can arrive ahead of the corresponding history update.
fun Message.withOutcome(end: Message): Message {
    if (end.failure.isEmpty() && !end.stopped) return this
    return copy(failure = if (failure.isEmpty()) end.failure else failure,stopped = stopped || end.stopped,
        stoppedReason = stoppedReason.ifEmpty { end.stoppedReason },suggestion = "",canSend = false)
}

fun mergeHistory(old: List<Message>, page: List<Message>): List<Message> {
    val previous = old.associateBy { it.id }
    val incoming = page.map { row ->
        val prior = previous[row.id] ?: return@map row
        row.copy(steps = row.steps.ifEmpty { prior.steps }).withOutcome(prior)
    }
    // The gateway also orders by id when timestamps coincide.
    return (incoming + old).distinctBy { it.id }.sortedWith(compareBy<Message> { it.time }.thenBy { it.id })
}

fun firstTitle(text: String): String {
    val line = text.lineSequence().first().trim()
    return line.take(line.offsetByCodePoints(0,minOf(60,line.codePointCount(0,line.length))))
}

fun JsonObject.revision() = Revision(obj("patch"),str("note").ifBlank { str("summary","Changed the look") },
    time(), if (str("author_kind") == "agent") str("author","Bob") else "You", id("revision").toLongOrNull() ?: 0)

private val actionableKinds = setOf("approval","question","builder","pc","flag","job","gate","proposal")
private val activeRuns = setOf("accepted","queued","running","recovering")

fun JsonObject.runningItem(): Running? {
    if (str("kind") != "run" || str("status") !in activeRuns) return null
    val about = obj("about")
    return Running(str("conversation_id"),obj("data").str("name","Work in progress"),
        time("at").takeIf { it > 0 } ?: System.currentTimeMillis(),
        listOf(about.str("title","Working")), "run:" + id())
}

fun JsonObject.waitingItem(): Waiting? {
    if (this["needs_you"] == JsonPrimitive(false)) return null
    val kind = str("kind")
    val data = obj("data")
    val about = obj("about")
    val status = str("status",data.str("status","pending"))
    if (kind == "run") {
        if (status !in setOf("needs_you","paused","blocked","unknown")) return null
    } else if (status !in setOf("pending","proposed","open")) return null
    val choices = data.array("choices").mapNotNull { choice ->
        if (choice is JsonObject) {
            val label = choice.str("label",choice.str("value"))
            label to choice.str("value",label)
        } else choice.string()?.let { it to it }
    }
    val facts = about.items("facts").mapNotNull {
        val value = it.id("value")
        if (value.isBlank()) null else it.str("label").let { label -> if (label.isBlank()) value else "$label · $value" }
    }
    val canAct = kind in actionableKinds && id().isNotEmpty() && !data.flag("app_only") &&
        this["decidable"] != JsonPrimitive(false) && data["decidable"] != JsonPrimitive(false) &&
        when (kind) {
            "pc" -> data.flag("decidable")
            "proposal" -> data.flag("runnable") && status == "proposed" && data.str("digest").isNotBlank()
            "job" -> data.str("proposal_digest").isNotBlank()
            "gate" -> data.str("run_id").isNotBlank()
            else -> true
        } && (kind !in setOf("proposal","job","gate","flag") || data.id("revision").toLongOrNull() != null)
    // A button (including a notification action) belongs to this exact rendering.
    // The deadline is not shown and moves when Bob sets a request aside, so it is not part of it.
    val shown = if (kind == "question") listOf(kind,id(),data["summary"],data.array("choices"),data["revision"])
        else listOf(JsonObject(this - "at" - "chat" + ("data" to JsonObject(data - "expires_at"))))
    val fingerprint = MessageDigest.getInstance("SHA-256").digest(shown.toString().encodeToByteArray()).toHexString()
    val command = data.reviewParts().firstNotNullOfOrNull { part ->
        part.str("command").takeIf(String::isNotBlank) ?: part.ids("argv").takeIf { it.isNotEmpty() }
            ?.joinToString("\n") // Keep argument boundaries. A fact may elide the middle of a command.
    }.orEmpty()
    return Waiting(str("conversation_id",obj("chat").id()),if (kind == "question")
            data.str("summary").ifBlank { about.str("says").ifBlank { about.str("title","Question") } }
        else about.str("title","Review this request"),facts,
        if (about.str("risk") == "low") "Low risk" else "High risk",
        about.str("risk_reason","Review the details on your computer."),
        if (kind == "question") "" else about.str("says"),
        command,
        choices.map { it.first }, kind, fingerprint, this, canAct, choices.map { it.second })
}

// False when the card leaves something out. Then the whole request is shown before it can be approved.
val Waiting.complete get() = facts.none { "(shortened)" in it || it.endsWith("more files in the full proposal") }

data class Decision(val path: String, val body: JsonObject)

fun Waiting.decision(approve: Boolean, answer: String? = null): Decision? {
    if (!actionable) return null
    val data = source.obj("data")
    val id = pathId(source.id())
    val action = if (approve) "approve" else "reject"
    val once = if (approve) "allow_once" else "deny"
    fun post(path: String, version: Int? = null, fields: JsonObjectBuilder.() -> Unit) =
        Decision(path,buildJsonObject {
            if (version != null) {
                put("contract_version",version)
                put("request_key",UUID.randomUUID().toString().replace("-",""))
            }
            fields()
        })
    return when (kind) {
        "approval" -> post("/approvals/$id/decide") { put("decision",action) }
        "question" -> if (answer.isNullOrBlank()) null else post("/chat/questions/$id/answer") { put("answer",answer) }
        "pc" -> post("/channel/pc-requests/$id/decide") { put("decision",once) }
        "builder" -> post("/api/builder/approve",2) { put("approval_id",source.id()); put("decision",once) }
        "job" -> post("/api/tool-jobs/$id/proposal/decision",2) {
            put("decision",if (approve) "approve" else "deny")
            put("expected_revision",data.getValue("revision")); put("proposal_digest",data.str("proposal_digest"))
        }
        "proposal" -> if (!approve) null else post("/workflow-proposals/$id/start",1) {
            put("proposal_revision",data.getValue("revision")); put("proposal_digest",data.str("digest"))
            put("allow_same_model_review",false)
        }
        "gate" -> post("/workflow-runs/${pathId(data.str("run_id"))}/gates/$id",1) {
            put("decision",action); put("expected_revision",data.getValue("revision"))
        }
        "flag" -> if (!approve) null else post("/agent-services/flags/$id/resolve",2) {
            put("decision","inspected"); put("guidance","Reviewed on the phone.")
            put("expected_revision",data.getValue("revision"))
        }
        else -> null
    }
}

private fun JsonObject.reviewParts(): List<JsonObject> {
    val details = obj("details")
    val parts = listOf(details,details.obj("args"),obj("args"),obj("payload").obj("args"),this)
    return parts + parts.flatMap { it.items("files") + it.obj("changes").items("files") + it.items("changes") }
}

// Display the supplied file texts, never the raw gateway envelope.
fun Waiting.changes(): String {
    val parts = source.obj("data").reviewParts()
    val fields = listOf("file_path","path","diff","patch","content","old","old_text","before","new","new_text","after","text")
    return parts.flatMap { part ->
        fields.mapNotNull { name ->
            val value = part.str(name).takeIf { it.isNotBlank() } ?: return@mapNotNull null
            when (name) {
                "old","old_text","before" -> "Before\n$value"
                "new","new_text","after" -> "After\n$value"
                else -> value
            }
        }
    }.joinToString("\n")
}

fun JsonObject.liveQuestion(chat: String): Waiting? {
    val key = id("question_id")
    if (key.isBlank() || str("question").isBlank()) return null
    return buildJsonObject {
        put("id",key); put("kind","question"); put("conversation_id",chat)
        put("data",buildJsonObject { put("summary",str("question")); put("choices",array("choices")) })
        put("about",field("risk",JsonPrimitive("low")))
    }.waitingItem()
}

fun Message.retryTime() = failure.time("retry_at").takeIf { it > 0 } ?: (time + 60_000)
fun Message.action() = when {
    failure.isNotEmpty() -> failure.str("action").takeIf {
        it in setOf("retry","later","continue","model","new_chat","settings")
    } ?: "none"
    stoppedReason.isNotEmpty() && stoppedReason != "user" -> "resend"
    else -> "none"
}

fun Exception.decisionProblem() = when {
    this is GatewayError && code == "busy" && detail.isNotBlank() -> detail // The request waits until it can be done.
    this is GatewayError && status == 403 -> "Bob did not accept this from this device. Answer on your computer."
    this is GatewayError && status == 410 -> "This request expired."
    this is GatewayError && status in listOf(404,409) -> "This request changed or was answered elsewhere."
    else -> "Your decision may not have reached Bob. Check this request again."
}
fun JsonObject.decisionProblem(approve: Boolean, kind: String = "approval"): String? {
    val decision = obj("decision")
    val states = listOf(str("status"), str("state"), str("decision"), decision.str("state"), decision.str("decision"))
    val confirmed = when {
        kind in setOf("question","flag","proposal") -> true // These routes return the updated resource.
        kind == "gate" && obj("run").isNotEmpty() -> true
        else -> states.any { it in setOf("recorded","decided","approved","allowed","approve","awaiting_pc",
            "denied","rejected","deny","reject") }
    }
    return when {
        "expired" in states -> "This request expired."
        states.any { it in setOf("changed","already_decided") } -> "This request changed or was answered elsewhere."
        str("agent_resume") == "failed" -> "Bob has your decision but could not carry on. Send a message to continue."
        str("execution_state") in setOf("failed","unknown","stopped") ->
            obj("result").str("detail").ifBlank { "Bob has your decision but could not finish the work." }
        !confirmed || isEmpty() || get("ok") == JsonPrimitive(false) || obj("error").isNotEmpty() || str("error").isNotBlank() ||
            obj("result")["ok"] == JsonPrimitive(false) ||
            obj("result").str("status") in setOf("failed","unknown","stopped","error") || states.any {
            it in setOf("failed","error","unknown","pending","stopped") || approve && it in setOf("denied","rejected","deny","reject") ||
                !approve && it in setOf("approved","allowed","approve")
        } -> "Bob didn’t confirm your decision. Check this request again."
        else -> null
    }
}
