package app.bob.companion

import java.io.Closeable
import java.io.IOException
import java.io.InputStream
import java.net.*
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors

/**
 * The only way to the internet for a website in Bob. Android tells an app about most requests of a web page, but not about
 * web sockets or where an address leads on. So the whole traffic goes through this gate on the phone itself. It looks up
 * every name on its own, connects only to what it has checked, and cannot read what is encrypted.
 */
internal class SiteGate(
    private val plain: Boolean, // The app's own address is http.
    private val own: Pair<String,Int>? = null, // The website itself is at home: this host and port, nothing beside it.
    private val closed: Set<Pair<InetAddress,Int>> = emptySet(), // Bob's server, and where it waits for this phone.
    private val mine: () -> List<Pair<InetAddress,Int>> = ::ownAddresses,
    private val find: (String) -> List<InetAddress> = { InetAddress.getAllByName(it).toList() },
) : Closeable {
    private val server = ServerSocket(0,64,InetAddress.getByAddress(byteArrayOf(127,0,0,1)))
    private val open = ConcurrentHashMap.newKeySet<Socket>()
    private val workers = Executors.newCachedThreadPool { Thread(it,"site-gate").apply { isDaemon = true } }
    @Volatile private var slowSix = false
    /** Why a host was not reached, for the sentence on the screen. */
    val refused = ConcurrentHashMap<String,String>()
    val port: Int get() = server.localPort

    init {
        workers.execute {
            while (!server.isClosed) {
                val client = try { server.accept() } catch (_: IOException) { break }
                open += client
                if (server.isClosed) drop(client) else workers.execute { serve(client) }
            }
        }
    }
    override fun close() {
        server.close()
        open.forEach(::drop)
        workers.shutdown()
    }
    private fun drop(socket: Socket) {
        open -= socket
        try { socket.close() } catch (_: IOException) { }
    }

    private class No(val code: Int, val why: String) : IOException()
    private fun check(host: String, port: Int): List<InetAddress> {
        val name = plainName(host)
        val home = own != null && plainName(own.first) == name && own.second == port
        if (!home && nearHost(host)) throw No(403,"home")
        val found = try { find(name) } catch (_: UnknownHostException) { throw No(502,"name") }
        val here = mine()
        return found.filterNot { a ->
            a.isLoopbackAddress || a.isAnyLocalAddress || here.any { it.first == a } || (a to port) in closed ||
                !home && (near(a) || closed.any { it.first == a } || here.any { beside(a,it.first,it.second) })
        }.ifEmpty { throw No(403,"home") }
    }
    /** For a download, which Android itself fetches. */
    fun allows(url: String): Boolean {
        val place = webPlace(url)?.takeIf { it.secure || plain } ?: return false
        return try { check(place.host,place.port).isNotEmpty() } catch (_: IOException) { false }
    }
    private fun reach(host: String, port: Int): Socket {
        val free = check(host,port)
        for (address in if (slowSix) free.sortedBy { it is Inet6Address } else free) {
            val socket = Socket()
            open += socket
            try {
                socket.tcpNoDelay = true
                socket.connect(InetSocketAddress(address,port),if (address is Inet6Address) 4000 else 10000)
                return socket
            } catch (_: IOException) {
                drop(socket)
                if (address is Inet6Address) slowSix = true
            }
        }
        throw No(504,"silent")
    }

    private fun serve(client: Socket) {
        var server: Socket? = null
        var host = ""
        try {
            client.tcpNoDelay = true
            client.soTimeout = 60000
            val from = client.getInputStream().buffered()
            val head = head(from) ?: return
            client.soTimeout = 0
            val (method,target) = head.first().split(' ').also { if (it.size != 3) throw No(400,"") }
            if (method == "CONNECT") {
                host = target.substringBeforeLast(':')
                server = reach(host,target.substringAfterLast(':').toIntOrNull() ?: throw No(400,""))
                refused -= plainName(host)
                client.getOutputStream().write("HTTP/1.1 200 OK\r\n\r\n".toByteArray())
            } else {
                val place = webPlace(target)?.takeIf { !it.secure } ?: throw No(400,"")
                host = place.host
                if (!plain) throw No(403,"plain")
                server = reach(host,place.port)
                refused -= plainName(host)
                val rest = target.substringAfter("://").let { it.drop(it.indexOfAny(charArrayOf('/','?')).takeIf { i -> i >= 0 } ?: it.length) }
                val lines = head.drop(1).filterNot { it.substringBefore(':').lowercase() in hop }
                val request = listOf("$method ${if (rest.startsWith("/")) rest else "/$rest"} HTTP/1.1") + lines + "Connection: close"
                server.getOutputStream().write((request.joinToString("\r\n") + "\r\n\r\n").toByteArray(Charsets.ISO_8859_1))
            }
            val there = server
            workers.execute { pass(from,there) }
            pass(there.getInputStream(),client)
        } catch (e: IOException) {
            val no = e as? No ?: return
            if (host.isNotEmpty() && no.why.isNotEmpty()) refused[plainName(host)] = no.why
            runCatching { client.getOutputStream().write("HTTP/1.1 ${no.code} Closed\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".toByteArray()) }
        } catch (_: RuntimeException) { // Closed while a new connection was being handed over, or no more threads.
        } finally {
            drop(client)
            server?.let(::drop)
        }
    }
    private fun pass(from: InputStream, to: Socket) {
        try {
            from.copyTo(to.getOutputStream(),32768)
            to.shutdownOutput()
        } catch (_: IOException) { drop(to) }
    }
    private fun head(from: InputStream): List<String>? {
        val out = StringBuilder()
        while (!out.endsWith("\r\n\r\n")) {
            val b = from.read()
            if (b < 0) return null
            if (out.length > 65536) throw No(431,"")
            out.append(b.toChar())
        }
        return out.toString().trimEnd().split("\r\n")
    }
}
internal fun plainName(host: String) = host.lowercase().removePrefix("[").removeSuffix("]").removeSuffix(".")
private val hop = setOf("connection","proxy-connection","keep-alive","proxy-authorization","te","trailer")

internal fun ownAddresses(): List<Pair<InetAddress,Int>> = runCatching {
    NetworkInterface.getNetworkInterfaces().toList().flatMap { it.interfaceAddresses }
        .mapNotNull { a -> a.address?.let { it to a.networkPrefixLength.toInt() } }
}.getOrDefault(emptyList())
