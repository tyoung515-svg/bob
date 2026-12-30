package app.bob.companion.link

import android.content.Context
import android.content.pm.ApplicationInfo
import android.net.*
import android.os.Build
import android.os.SystemClock
import android.widget.Toast
import app.bob.companion.look.*
import computer.iroh.*
import kotlinx.coroutines.*
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.json.*
import java.io.IOException
import java.util.Base64

private class Pipe(val stream: BiStream) {
    private val send = stream.send()
    private val recv = stream.recv()
    private val lock = Mutex()
    suspend fun write(data: JsonObject, finish: Boolean = false) = lock.withLock {
        withContext(Dispatchers.IO) {
            send.writeAll(frame(data))
            if (finish) send.finish()
        }
    }
    suspend fun read() = withContext(Dispatchers.IO) { receive { recv.readExact(it.toUInt()) } }
}

class GatewayError(val status: Int, val code: String, val detail: String = "", val body: JsonObject = empty) : IOException()


class Link(private val context: Context, private val scope: CoroutineScope, val vault: Vault) {
    val status = MutableStateFlow(Status.Connecting)
    val paired = MutableStateFlow(false)
    val digits = MutableStateFlow("")
    val problem = MutableStateFlow("")
    val pairing = MutableStateFlow(false)
    val note = MutableStateFlow("")
    val replacement = MutableStateFlow("")
    var savedOutbox = JsonArray(emptyList())
        private set
    val role = MutableStateFlow("")
    var device = ""
        private set
    // Install before the first native call. Opening an existing link dials on IO,
    // so loading the transport can overlap drawing the saved day.
    private val nativeContext by lazy { IrohAndroid.installAndroidContext(context.applicationContext) }
    private fun endpointId(value: String): EndpointId {
        nativeContext
        return EndpointId.fromString(value)
    }
    private val manager = context.getSystemService(ConnectivityManager::class.java)
    private val version = context.packageManager.getPackageInfo(context.packageName,0).versionName
    private val wake = Channel<Unit>(Channel.CONFLATED)
    private val alpn = "bob/phone/1".encodeToByteArray()
    private var endpoint: Endpoint? = null
    private var connection: Connection? = null
    private var socket: Pipe? = null
    private var job: Job? = null
    private var loop: Job? = null
    private var lastReceived = 0L
    private var config = empty
    // The connection in use, while somebody tries a link to another one.
    private var aside: JsonObject? = null
    private val callback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) = changed()
        override fun onLost(network: Network) = changed()
        private fun changed() {
            scope.launch {
                if (!available() && paired.value) status.value = Status.Offline
                if (connection == null) wake.trySend(Unit)
                val ep = endpoint ?: return@launch
                val current = connection
                val since = SystemClock.elapsedRealtime()
                withContext(Dispatchers.IO) { try { ep.networkChange() } catch (_: IrohException) { } }
                if (current != null && socket != null) {
                    if (available() && status.value == Status.Offline) status.value = Status.Connected
                    delay((15000 - (SystemClock.elapsedRealtime() - since)).coerceAtLeast(0))
                    if (connection === current && lastReceived <= since) current.close(0L, byteArrayOf())
                }
            }
        }
    }

    init {
        note.value = runCatching { vault.read("note").string() }.getOrNull().orEmpty()
        try {
            // The app ended just after Bob had allowed this device: finish the change.
            runCatching { vault.read("pair")?.jsonObject }.getOrNull()?.takeIf { it.str("device").isNotBlank() }?.let(::adopt)
            if (vault.hasLink()) {
                config = vault.read("link")!!.jsonObject
                device = config.str("device")
                role.value = config.str("role")
                require(device.isNotBlank())
                savedOutbox = vault.read("outbox")?.jsonArray ?: JsonArray(emptyList())
                vault.delete("pair") // The app ended while another link was being tried.
                Outbox(savedOutbox) {} // Also validate the stored rows before starting the service.
                val prefs = context.getSharedPreferences("sample",Context.MODE_PRIVATE)
                val old = prefs.all.filterKeys { it.startsWith("draft:answer:") }
                if (old.isNotEmpty()) {
                    val answers = vault.read("answers")?.jsonObject ?: empty
                    vault.write("answers",JsonObject(old.mapKeys { it.key.removePrefix("draft:") }
                        .mapValues { JsonPrimitive(it.value as? String ?: "") } + answers))
                    prefs.edit().apply { old.keys.forEach(::remove) }.commit()
                }
                paired.value = true
            } else {
                config = vault.read("pair")?.jsonObject ?: empty
                pairing.value = config.isNotEmpty()
            }
        } catch (_: Exception) {
            clearDevice("This device couldn’t read its saved connection. Please connect again.")
        }
        manager.registerDefaultNetworkCallback(callback)
    }

    fun foreground() {
        if (connection == null) wake.trySend(Unit)
    }

    private fun available() = manager.getNetworkCapabilities(manager.activeNetwork)
        ?.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) == true

    // "pair" holds the allowed connection until "link" is written, so one of the two always exists.
    private fun adopt(next: JsonObject) {
        vault.write("pair",next)
        wipe(keep = "pair")
        vault.write("link",next)
        vault.delete("pair")
    }

    private fun wipe(keep: String = "") {
        val unsent = runCatching {
            vault.read("outbox")?.jsonArray?.let { rows ->
                Outbox(rows) {}.entries.filter { it.stage != app.bob.companion.Stage.Saved }
                    .joinToString("\n\n") { it.text }
            }
        }.getOrNull().orEmpty()
        if (unsent.isNotBlank()) {
            note.value = listOf(note.value,unsent).filter { it.isNotBlank() }.joinToString("\n\n")
            vault.write("note",JsonPrimitive(note.value))
        }
        vault.clear(keep)
        context.getSharedPreferences("sample",Context.MODE_PRIVATE).run {
            edit().apply { all.keys.filter { it.startsWith("draft:answer:") }.forEach(::remove) }.apply()
        }
        savedOutbox = JsonArray(emptyList())
    }

    private fun clearDevice(message: String) {
        wipe()
        config = empty
        device = ""
        role.value = ""
        problem.value = message
        paired.value = false
        pairing.value = false
        status.value = Status.Connecting
    }

    fun forget() {
        scope.launch {
            loop?.cancelAndJoin()
            clearDevice("")
        }
    }

    // Tries the new link. Everything of the old connection stays until Bob has allowed the new one.
    fun replace(start: () -> Unit) {
        val url = replacement.value
        replacement.value = ""
        if (!paired.value || aside != null) return
        scope.launch {
            loop?.cancelAndJoin()
            if (!paired.value) return@launch
            aside = config
            status.value = Status.Connecting
            pairing.value = true
            paired.value = false
            yield() // The open chats close first.
            try { begin(url,start) }
            catch (_: Exception) {
                restore("That link didn’t work. You are still connected as before.")
                start()
            }
        }
    }

    private fun restore(words: String) {
        config = aside ?: return
        aside = null
        savedOutbox = runCatching { vault.read("outbox")?.jsonArray }.getOrNull() ?: JsonArray(emptyList())
        if (!vault.hasLink()) runCatching { vault.write("link",config) }
        vault.delete("pair")
        problem.value = ""
        status.value = Status.Connecting
        paired.value = true
        pairing.value = false
        digits.value = ""
        if (words.isNotEmpty()) Toast.makeText(context,words,Toast.LENGTH_LONG).show()
    }

    fun cancelPair(start: () -> Unit) {
        if (paired.value) return
        if (aside == null) {
            job?.cancel()
            vault.delete("pair")
            pairing.value = false
            digits.value = ""
        } else scope.launch {
            job?.cancelAndJoin()
            restore("")
            start()
        }
    }

    fun pair(url: String, start: () -> Unit) {
        if (pairing.value || job?.isActive == true) return
        try {
            if (paired.value) {
                invitation(url)
                replacement.value = url
            } else begin(url,start)
        } catch (_: Exception) {
            problem.value = "That link didn’t work. Check the link and try again."
        }
    }

    private fun begin(url: String, start: () -> Unit) {
        val next = invitation(url)
        vault.write("pair",next)
        config = next
        problem.value = ""
        pairing.value = true
        start()
    }

    private fun invitation(url: String): JsonObject {
        val invite = Invitation(url)
        endpointId(invite.server)
        val local = context.applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0 &&
            invite.relay.matches(Regex("udp://10[.]0[.]2[.]2:[0-9]+"))
        require(local || invite.relay.startsWith("https://") || invite.relay.startsWith("http://") || invite.relay.isEmpty())
        return buildJsonObject {
            put("key",Base64.getEncoder().encodeToString(SecretKey.generate().toBytes()))
            put("server",invite.server)
            put("local",local)
            put("direct",strings(if (local) listOf(invite.relay.removePrefix("udp://")) else emptyList()))
            put("relays",strings(listOf(invite.relay).filter { it.isNotEmpty() && !local }))
            put("url",url)
            put("expires",System.currentTimeMillis() + 600_000)
        }
    }

    fun resumePair(connect: () -> Unit) {
        if (!pairing.value || job?.isActive == true) return
        job = scope.launch {
            try {
                val invite = Invitation(config.str("url"))
                val server = endpointId(invite.server)
                val key = SecretKey.fromBytes(Base64.getDecoder().decode(config.str("key")))
                digits.value = digits(invite.bytes,server.toBytes(),key.public().toBytes())
                var attempt = 0
                val reply = withTimeoutOrNull(config.id("expires").toLong() - System.currentTimeMillis()) {
                    // The clock on the wall, as the other one stands still while the device sleeps.
                    while (System.currentTimeMillis() < config.id("expires").toLong()) {
                        wake.tryReceive()
                        try {
                            if (!available()) throw IOException()
                            val c = dial()
                            val pipe = withContext(Dispatchers.IO) { Pipe(c.openBi()) }
                            pipe.write(buildJsonObject {
                                put("t","pair"); put("v",1); put("s",invite.secret)
                                put("name", if (Build.MODEL.startsWith(Build.MANUFACTURER,true)) Build.MODEL
                                    else "${Build.MANUFACTURER} ${Build.MODEL}")
                            },true)
                            var result = pipe.read()
                            while (result.str("state") == "waiting") result = pipe.read()
                            if (result.str("state") in setOf("allowed","refused")) return@withTimeoutOrNull result
                        } catch (_: Exception) { currentCoroutineContext().ensureActive() }
                        finally { disconnect() }
                        withTimeoutOrNull(retryMillis(attempt++)) { wake.receive() }
                    }
                    empty
                }
                if (reply?.str("state") != "allowed") {
                    if (aside != null) restore("This link was refused or expired. You are still connected as before.")
                    else problem.value = "This link was refused or expired. Ask for a new link on your computer."
                } else {
                    val id = reply.obj("device").id()
                    require(id.isNotBlank())
                    val next = JsonObject(config - "url" - "expires" + ("device" to JsonPrimitive(id)))
                    adopt(next)
                    aside = null
                    config = next
                    device = id
                    role.value = ""
                    paired.value = true
                }
                vault.delete("pair")
            } catch (_: Exception) {
                currentCoroutineContext().ensureActive()
                if (aside != null) restore("This link didn’t work. You are still connected as before.")
                else problem.value = "Couldn’t read this link. Please connect again."
                vault.delete("pair")
            } finally {
                // Cancelled with an old connection put aside: cancelPair goes back to it.
                if (aside == null) {
                    pairing.value = false
                    digits.value = ""
                }
            }
            if (paired.value) connect()
        }
    }

    private suspend fun dial(): Connection {
        val server = withContext(Dispatchers.IO) { endpointId(config.str("server")) }
        val relays = config.ids("relays")
        val direct = config.ids("direct")
        val local = config.flag("local")
        val ep = withContext(Dispatchers.IO) {
            EndpointBuilder().apply {
                if (local) applyMinimal() else applyN0()
                secretKey(Base64.getDecoder().decode(config.str("key")))
                if (relays.isNotEmpty()) relayMode(RelayMode.customFromUrls(relays))
            }.bind()
        }
        endpoint = ep
        val targets = buildList<String?> {
            if (direct.isNotEmpty()) add(null)
            if (!local) addAll(relays.ifEmpty { RelayMode.defaultMode().relayMap().urls() })
            if (isEmpty()) add(null)
        }
        for (relay in targets) {
            try {
                val timeout = if (relay == null && direct.isNotEmpty() && !local) 2500L else 10000L
                val c = withTimeout(timeout) { withContext(Dispatchers.IO) { ep.connect(EndpointAddr(server,relay,direct),alpn) } }
                connection = c
                return c
            } catch (_: Exception) { currentCoroutineContext().ensureActive() }
        }
        throw IOException()
    }

    private suspend fun directAddresses(c: Connection): List<String> {
        val ep = endpoint ?: return emptyList()
        return withContext(Dispatchers.IO) {
            try { ep.remoteAddr(c.remoteId())?.directAddresses().orEmpty() }
            catch (_: IrohException) { emptyList() }
        }
    }

    /** Where Bob's server is, as far as this device knows. No website may go there. */
    fun serverAddresses(): Set<Pair<java.net.InetAddress,Int>> = config.ids("direct").mapNotNull { address ->
        runCatching { java.net.InetAddress.getByName(address.substringBeforeLast(':').removePrefix("[").removeSuffix("]").substringBefore('%')) to address.substringAfterLast(':').toInt() }.getOrNull()
    }.toSet()

    // A relay can give way to a direct path some time after hello.
    private suspend fun rememberDirect(c: Connection) {
        if (config.flag("local") || c !== connection) return
        val direct = directAddresses(c)
        if (c === connection && direct.isNotEmpty() && direct != config.ids("direct")) {
            config = JsonObject(config + ("direct" to strings(direct)))
            vault.write("link",config)
        }
    }

    private fun disconnect() {
        socket = null
        connection?.close(0L, byteArrayOf())
        connection = null
        endpoint?.let { scope.launch(Dispatchers.IO) { try { it.shutdown() } catch (_: IrohException) { } } }
        endpoint = null
    }

    private suspend fun ask(c: Connection, data: JsonObject, limit: Long = 15000): JsonObject = withTimeout(limit) {
        val pipe = withContext(Dispatchers.IO) { Pipe(c.openBi()) }
        pipe.write(data,true)
        pipe.read().also { lastReceived = SystemClock.elapsedRealtime() }
    }

    suspend fun call(path: String, method: String = "GET", body: JsonObject? = null, limit: Long = 15000): JsonElement {
        val c = connection?.takeIf { status.value == Status.Connected } ?: throw IOException()
        val response = try {
            ask(c,buildJsonObject {
                put("t","call"); put("method",method); put("path",path); put("body",body ?: JsonNull)
            },limit)
        } catch (e: Exception) {
            if (currentCoroutineContext().isActive) c.close(0L,byteArrayOf())
            throw e
        }
        if (connection !== c) throw IOException()
        val code = response.obj("body").obj("error").str("code")
        if (response.num("status") !in 200..299) {
            if (response.num("status") == 0 && code == "offline_server") {
                status.value = Status.ServerOff
                c.close(0L,byteArrayOf())
            }
            throw GatewayError(response.num("status"),code,response.obj("body").obj("error").str("detail"),response.obj("body"))
        }
        if (path == "/channel/waiting") rememberDirect(c)
        return response["body"] ?: JsonNull
    }

    suspend fun send(data: JsonObject) {
        val stream = socket?.takeIf { status.value == Status.Connected } ?: throw IOException()
        try { withTimeout(15000) { stream.write(data) } }
        catch (e: Exception) {
            if (socket === stream) connection?.close(0L,byteArrayOf())
            throw e
        }
    }

    fun run(connected: suspend (() -> Unit) -> Unit, event: (JsonObject) -> Unit, lost: () -> Unit) {
        if (!paired.value || loop?.isActive == true) return
        loop = scope.launch {
            var attempt = 0
            while (isActive && paired.value) {
                wake.tryReceive()
                var removed = false
                try {
                    if (!available()) throw IOException()
                    status.value = Status.Connecting
                    val c = dial()
                    val hello = ask(c,buildJsonObject { put("t","hello"); put("v",1); put("app",version) })
                    val code = hello.obj("body").obj("error").str("code")
                    if (code == "offline_server") status.value = Status.ServerOff
                    require(hello.num("v") == 1 && hello.obj("device").id() == device)
                    role.value = hello.obj("device").str("role")
                    val direct = directAddresses(c)
                    val previous = config
                    config = buildJsonObject {
                        config.forEach { (k,v) -> put(k,v) }
                        put("relays",strings(hello.ids("relays")))
                        put("role",role.value)
                        if (direct.isNotEmpty() && !config.flag("local")) put("direct",strings(direct))
                    }
                    if (previous != config) vault.write("link",config)
                    val pipe = withContext(Dispatchers.IO) { Pipe(c.openBi()) }
                    socket = pipe
                    pipe.write(buildJsonObject { put("t","socket") })
                    status.value = Status.Connected
                    coroutineScope {
                        launch {
                            try { connected { attempt = 0 } }
                            catch (e: Exception) {
                                currentCoroutineContext().ensureActive()
                                c.close(0L,byteArrayOf())
                            }
                        }
                        while (isActive) {
                            val next = pipe.read()
                            lastReceived = SystemClock.elapsedRealtime()
                            if (next.num("status",-1) == 0) {
                                if (next.obj("body").obj("error").str("code") == "offline_server")
                                    status.value = Status.ServerOff
                                throw IOException()
                            }
                            event(next)
                        }
                    }
                } catch (e: Exception) {
                    currentCoroutineContext().ensureActive()
                    val reason = connection?.closeReason().orEmpty()
                    removed = removedByOwner(reason)
                    status.value = when {
                        !available() -> Status.Offline
                        status.value == Status.ServerOff || "Cannot check phone access" in reason -> Status.ServerOff
                        else -> Status.Unreachable
                    }
                } finally {
                    disconnect()
                    lost()
                }
                if (removed) {
                    clearDevice("This device was removed. Connect again with a new link.")
                    return@launch
                }
                withTimeoutOrNull(retryMillis(attempt++)) { wake.receive() }
            }
        }
    }
}

fun JsonObject.id(name: String = "id") = (this[name] as? JsonPrimitive)?.contentOrNull.orEmpty()
