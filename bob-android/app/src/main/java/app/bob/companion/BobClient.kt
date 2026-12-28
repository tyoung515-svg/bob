package app.bob.companion

import app.bob.companion.look.*
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.json.*

@kotlinx.serialization.Serializable
data class Agent(val id: String, val name: String, val icon: String, val description: String = "")
@kotlinx.serialization.Serializable
data class Conversation(val id: String, val agent: String, val title: String, val unread: Boolean = false, val preview: String = "", val running: Boolean = false, val updatedAt: Long = 0,
    val project: String = "", val activity: String = "", val note: String = "", val pinned: Boolean = false,
    val archived: Boolean = false, val serverRead: Boolean = false, val projectId: String = "")
@kotlinx.serialization.Serializable
data class Message(val text: String, val mine: Boolean, val time: Long, val steps: List<String> = emptyList(), val id: String = "", val request: String = "", val delivery: Delivery = Delivery.Sent,
    val trail: List<Step> = emptyList(), val suggestion: String = "", val canSend: Boolean = false,
    val editable: Boolean = true, val stopped: Boolean = false,
    val stoppedReason: String = "", val failure: JsonObject = empty,
    val question: String = "", val asked: String = "") { // The id and the words of the question this answers.
    val pending get() = delivery != Delivery.Sent
}
@kotlinx.serialization.Serializable
data class Waiting(
    val conversation: String, val title: String, val facts: List<String>, val risk: String,
    val risk_reason: String, val says: String, val raw: String = "", val options: List<String> = emptyList(),
    val kind: String = if (options.isEmpty()) "approval" else "question", val key: String = conversation,
    val source: JsonObject = empty, val actionable: Boolean = true, val values: List<String> = options
)
@kotlinx.serialization.Serializable
data class Running(val conversation: String, val title: String, val since: Long, val steps: List<String>, val key: String = conversation, val stale: Boolean = false, val lastFrame: Long = since, val trail: List<Step> = emptyList(), val request: String = "")
@kotlinx.serialization.Serializable
data class Revision(val patch: JsonObject, val note: String, val time: Long, val author: String = "You", val number: Long = 0)
@kotlinx.serialization.Serializable
data class LookHistory(val revisions: List<Revision> = emptyList()) {
    val patch get() = revisions.lastOrNull()?.patch ?: empty
    val newer get() = (patch["v"] as? JsonPrimitive)?.doubleOrNull?.let { it > 1 } == true

    fun undoAt(index: Int) = undo(patch, revisions.getOrNull(index - 1)?.patch ?: empty, revisions[index].patch)
}
interface BobClient {
    val agents: StateFlow<List<Agent>>
    val conversations: StateFlow<List<Conversation>>
    val messages: StateFlow<Map<String, List<Message>>>
    val waiting: StateFlow<List<Waiting>>
    val running: StateFlow<List<Running>>
    val look: StateFlow<LookHistory>
    fun open(id: String)
    suspend fun newConversation(agent: String, project: String = ""): String
    suspend fun changeChat(id: String, action: String, title: String = ""): Boolean
    suspend fun changeQueue(id: String, request: String, action: String, text: String = ""): Boolean
    val models: StateFlow<Map<String,JsonObject>>
    val projects: StateFlow<List<JsonObject>>
    suspend fun model(id: String, patch: JsonObject? = null)
    fun sentHere(agent: String, text: String): Boolean
    suspend fun send(id: String, text: String)
    suspend fun stop(id: String)
    suspend fun answer(id: String, text: String)
    suspend fun decide(id: String, approve: Boolean)
    suspend fun saveLook(patch: JsonObject, note: String)
    suspend fun undoLook(index: Int)
    suspend fun resetLook()
}

fun BobClient.directSend(action: JsonObject): Boolean =
    action.flag("send") && sentHere(action.str("agent"), action.str("text"))
