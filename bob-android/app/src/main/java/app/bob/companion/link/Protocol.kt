package app.bob.companion.link

import app.bob.companion.look.*
import app.bob.companion.BobInfo
import app.bob.companion.Letter
import app.bob.companion.Turns
import kotlinx.serialization.json.*
import java.net.URI
import java.net.URLDecoder
import java.nio.ByteBuffer
import java.security.MessageDigest
import java.util.Base64

const val MAX_FRAME = 8 * 1024 * 1024

fun frame(value: JsonObject): ByteArray {
    val bytes = value.toString().encodeToByteArray()
    require(bytes.size <= MAX_FRAME)
    return ByteBuffer.allocate(4 + bytes.size).putInt(bytes.size).put(bytes).array()
}

suspend fun receive(readExact: suspend (Int) -> ByteArray): JsonObject {
    val size = ByteBuffer.wrap(readExact(4)).int
    require(size in 1..MAX_FRAME)
    val bytes = readExact(size)
    require(bytes.size == size)
    return Json.parseToJsonElement(bytes.decodeToString(throwOnInvalidSequence = true)).jsonObject
}

fun digits(secret: ByteArray, server: ByteArray, phone: ByteArray): String {
    require(secret.size == 16 && server.size == 32 && phone.size == 32)
    val hash = MessageDigest.getInstance("SHA-256")
        .digest("bob-pair-v1".encodeToByteArray() + secret + server + phone)
    return (ByteBuffer.wrap(hash).int.toUInt() % 10000u).toString().padStart(4, '0')
}

class Invitation(link: String) {
    private val uri = URI(link.trim())
    private val parts = uri.rawQuery.split('&').associate {
        it.substringBefore('=') to URLDecoder.decode(it.substringAfter('='), "UTF-8")
    }
    val server = parts.getValue("k")
    val relay = parts.getValue("r")
    val secret = parts.getValue("s")
    val bytes = Base64.getUrlDecoder().decode(secret)
    init {
        require(uri.scheme == "bob" && uri.rawAuthority == "pair" && parts["v"] == "1")
        require(bytes.size == 16 && Base64.getUrlEncoder().withoutPadding().encodeToString(bytes) == secret)
    }
}

enum class Status(val label: String) {
    Connected("Connected"), Connecting("Connecting…"), Offline("No internet on this device"),
    ServerOff("Bob’s server is off"), Unreachable("Can’t find a way to Bob right now")
}

fun retryMillis(attempt: Int) = listOf(1, 2, 5, 10, 30)[attempt.coerceIn(0, 4)] * 1000L

fun removedByOwner(reason: String): Boolean =
    Regex("""(?i)\bcode\s*[:=]?\s*(403|0x193)\b""").containsMatchIn(reason) &&
        Regex("""(?i)\bphone (?:was |is )?(?:removed|not allowed)\b""").containsMatchIn(reason)

// v0.2 stored an array of wire messages plus a local timestamp.
class Outbox(saved: JsonArray, persist: (JsonArray) -> Unit) : Turns(
    BobInfo.json.decodeFromJsonElement<List<Letter>>(saved),
    { persist(Json.encodeToJsonElement(it).jsonArray) }
) {
    fun next(blocked: Set<String> = emptySet()): JsonObject? = take(blocked)?.let { row ->
        buildJsonObject {
            put("type","message")
            put("conversation_id",row.chat)
            put("content",row.text)
            put("request_id",row.request)
            if (follows) put("when_busy","queue")
        }
    }
}
