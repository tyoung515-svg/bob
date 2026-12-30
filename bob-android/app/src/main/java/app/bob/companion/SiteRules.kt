package app.bob.companion

import java.net.Inet4Address
import java.net.Inet6Address
import java.net.InetAddress

/** A web address in its parts. Only http and https are web addresses here. */
internal class WebPlace(val scheme: String, val host: String, val port: Int, val given: Boolean) {
    val secure get() = scheme == "https"
}
private val web = Regex("""(https?)://([^/?#\\@\s]+?)(?::(\d{1,5}))?([/?#].*)?""",RegexOption.IGNORE_CASE)
internal fun webPlace(url: String): WebPlace? {
    val found = web.matchEntire(url) ?: return null
    val (scheme,host,port) = found.destructured
    val number = port.toIntOrNull() ?: if (scheme.equals("https",true)) 443 else 80
    return WebPlace(scheme.lowercase(),host.lowercase().removeSuffix("."),number,port.isNotEmpty())
}

/** What a person typed as a complete web address, or null. The server has the same rule. */
internal fun webAddress(text: String): String? {
    val typed = text.trim()
    val whole = typed.startsWith("http://",true) || typed.startsWith("https://",true)
    val url = if (whole) typed else "https://$typed"
    val place = webPlace(url) ?: return null
    val labels = if (place.host.startsWith("[")) listOf("ip") else place.host.split('.')
    val odd = labels.any { it.isEmpty() || it.any { c -> c.code < 128 && !c.isLetterOrDigit() && c !in "-_" } }
    return url.takeUnless { odd || !whole && labels.size < 2 || url.length > 2000 || place.port !in 1..65535 ||
        url.any { it.isWhitespace() || it.isISOControl() } || url.endsWith("…") || url.endsWith("...") }
}

/** The name in the header: the real one, with its port when it is an unusual one. */
internal fun siteName(url: String): String {
    val place = webPlace(url) ?: return url
    return place.host.removePrefix("www.") + if (place.given && place.port != if (place.secure) 443 else 80) ":${place.port}" else ""
}

/** docs.example.com and www.example.com are one website. example.co.uk needs three parts, example.com two. */
internal fun sameSite(a: String, b: String): Boolean {
    fun base(url: String): String {
        val host = webPlace(url)?.host ?: return url
        val parts = host.split('.')
        if (host.startsWith("[") || parts.last().all(Char::isDigit)) return host
        val short = parts.size > 2 && parts.last().length == 2 && parts[parts.size-2].length <= 3
        return parts.takeLast(if (short) 3 else 2).joinToString(".")
    }
    return base(a) == base(b)
}

/** Google and OpenAI often refuse their sign-in inside another app. */
private val refusing = Regex("""accounts\.google\.(com?\.)?[a-z]{2,3}|auth0?\.openai\.com|login\.openai\.com""")
internal fun refusesSignIn(url: String) = refusing.matches(siteName(url))

/** A new window for signing in stays with its website. */
internal fun signInPage(url: String): Boolean {
    val place = webPlace(url) ?: return url == "about:blank"
    val path = url.substringAfter("://").substringBefore('?').substringBefore('#').substringAfter('/',"")
    val words = "${place.host}/$path".lowercase().replace("sign-in","signin").replace("authori","auth").replace("author","")
    return listOf("auth","login","signin").any { it in words } || words.split(Regex("[^a-z0-9]")).any { it == "sso" }
}

private val homeEnds = listOf(".localhost",".local",".lan",".home",".internal",".home.arpa",".ts.net")
/** This phone, the home network, or a name only they know. A gate looks up all other names, see [SiteGate]. */
internal fun nearHost(host: String): Boolean {
    val name = host.lowercase().removeSuffix(".")
    val parts = name.split('.')
    if (parts.size == 4 && parts.all { it.isNotEmpty() && it.length <= 3 && it.all(Char::isDigit) })
        return parts.any { it.toInt() > 255 } || near(InetAddress.getByAddress(parts.map { it.toInt().toByte() }.toByteArray()))
    return name.startsWith("[") || '.' !in name || homeEnds.any(name::endsWith)
}

private fun near4(b: List<Int>) = b[0] in listOf(0,10,127) || b[0] >= 224 || b[0] == 100 && b[1] in 64..127 ||
    b[0] == 169 && b[1] == 254 || b[0] == 172 && b[1] in 16..31 || b[0] == 192 && (b[1] == 168 || b[1] == 0 && b[2] == 0) ||
    b[0] == 198 && b[1] in 18..19
/** An address that is not out on the internet. */
internal fun near(address: InetAddress): Boolean {
    val b = address.address.map { it.toInt() and 255 }
    if (address is Inet4Address) return near4(b)
    if (address !is Inet6Address) return true
    val zeros = b.takeWhile { it == 0 }.size
    return when {
        zeros >= 10 && b[10] == 255 && b[11] == 255 -> near4(b.drop(12))
        zeros >= 8 -> true
        // Ways to write an address of the older kind inside a newer one.
        b.take(12) == listOf(0,100,255,155,0,0,0,0,0,0,0,0) -> near4(b.drop(12))
        b[0] == 0x20 && b[1] == 0x02 -> near4(b.subList(2,6))
        else -> b[0] and 0xe0 != 0x20 // Only 2000::/3 is given out on the internet.
    }
}
/** The same network as one of this phone's own addresses: at home the newer kind of address is a public one. */
internal fun beside(address: InetAddress, own: InetAddress, prefix: Int): Boolean {
    val a = address.address
    val b = own.address
    if (a.size != b.size) return false
    val bits = prefix.coerceIn(8,a.size*8)
    return (0 until bits).all { i -> (a[i/8].toInt() xor b[i/8].toInt()) and (128 shr (i%8)) == 0 }
}

/** Installing something is not the business of a website in Bob. */
internal fun isProgram(file: String, mime: String) = mime.startsWith("application/vnd.android.package-archive") ||
    file.substringAfterLast('.').lowercase() in listOf("apk","apks","apkm","xapk","aab")
