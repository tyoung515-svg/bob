package app.bob.companion

import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.net.*

class SiteTest {
    private fun ip(text: String): InetAddress = InetAddress.getByName(text)

    @Test fun aWebAddressIsWhatTheServerTakes() {
        assertEquals("https://example.com",webAddress(" example.com "))
        assertEquals("http://example.com/a?b=c#d",webAddress("http://example.com/a?b=c#d"))
        assertEquals("https://nas:5000",webAddress("https://nas:5000"))
        assertEquals("https://[2606:4700::1]/",webAddress("https://[2606:4700::1]/"))
        for (bad in listOf("","notes","ftp://example.com","https://user@example.com","javascript:alert(1)","https://exa mple.com",
            "https://example.com/long…","https://example..com","https://example.com:99999","https://example.com\\@other.org"))
            assertNull(bad,webAddress(bad))
    }

    @Test fun theHeaderNamesTheRealSite() {
        assertEquals("en.wikipedia.org",siteName("https://en.wikipedia.org/wiki/Tea?x=https://bank.example"))
        assertEquals("example.com",siteName("https://www.example.com:443/"))
        assertEquals("example.com:8443",siteName("https://example.com:8443/a"))
        assertEquals("http://bank.example@other.org/",siteName("http://bank.example@other.org/"))
    }

    @Test fun oneSiteHasManyNames() {
        assertTrue(sameSite("https://docs.example.com/a","https://www.example.com"))
        assertTrue(sameSite("https://shop.example.co.uk","https://example.co.uk"))
        assertFalse(sameSite("https://one.co.uk","https://two.co.uk"))
        assertFalse(sameSite("https://1.2.3.4","https://9.9.3.4"))
        assertFalse(sameSite("https://example.com.evil.org","https://example.com"))
    }

    @Test fun signingInIsKnown() {
        for (url in listOf("https://accounts.google.com/v3/signin","https://accounts.google.co.th/x","https://auth.openai.com/log-in","https://auth0.openai.com/u"))
            assertTrue(url,refusesSignIn(url))
        for (url in listOf("https://accounts.google.com.evil.org/","https://google.com","https://openai.com"))
            assertFalse(url,refusesSignIn(url))
        for (url in listOf("https://appleid.apple.com/auth/authorize","https://github.com/login/oauth","https://x.org/sso?a=1","about:blank"))
            assertTrue(url,signInPage(url))
        for (url in listOf("https://x.org/authors","https://x.org/lesson","https://x.org/?next=/login","market://login"))
            assertFalse(url,signInPage(url))
    }

    @Test fun homeIsNotTheInternet() {
        for (host in listOf("localhost","nas","printer.local","box.lan","a.home.arpa","pc.tail1.ts.net","127.0.0.1","10.0.2.2","192.168.1.1",
            "172.20.0.1","100.64.0.1","169.254.1.1","0.0.0.0","[::1]","[fd7a::1]","999.1.1.1","LOCALHOST."))
            assertTrue(host,nearHost(host))
        for (host in listOf("example.com","8.8.8.8","172.32.0.1","100.128.0.1","local.example.com")) assertFalse(host,nearHost(host))
        for (a in listOf("::1","::","fe80::1","fd00::1","ff02::1","::ffff:192.168.1.1","64:ff9b::10.0.0.1","2002:c0a8:0101::1","224.0.0.1","255.255.255.255"))
            assertTrue(a,near(ip(a)))
        for (a in listOf("2606:4700::1111","64:ff9b::808:808","1.1.1.1")) assertFalse(a,near(ip(a)))
        // At home the newer kind of address is a public one, only its first half is the same.
        assertTrue(beside(ip("2001:db8:1:2::9"),ip("2001:db8:1:2:a::1"),64))
        assertFalse(beside(ip("2001:db8:1:3::9"),ip("2001:db8:1:2:a::1"),64))
        assertFalse(beside(ip("1.1.1.1"),ip("2001:db8::1"),64))
    }

    private fun ask(gate: SiteGate, request: String): String = Socket("127.0.0.1",gate.port).use { s ->
        s.soTimeout = 5000
        s.getOutputStream().write((request + "\r\n\r\n").toByteArray())
        s.getInputStream().bufferedReader().readLine().orEmpty()
    }

    @Test fun theGateLooksWhereANameLeads() {
        val names = mapOf("trick.example" to "192.168.1.1","self.example" to "203.0.113.7","bob.example" to "198.51.100.4",
            "beside.example" to "2001:db8:1:2::9","six.example" to "::ffff:127.0.0.1")
        SiteGate(false,null,setOf(ip("198.51.100.4") to 443),{ listOf(ip("203.0.113.7") to 32,ip("2001:db8:1:2::1") to 64) }) { host ->
            listOf(ip(names[host] ?: throw UnknownHostException(host)))
        }.use { gate ->
            for (host in names.keys + listOf("127.0.0.1","10.0.2.2","localhost","[::1]","router.lan")) {
                assertTrue(host,ask(gate,"CONNECT $host:443 HTTP/1.1").contains(" 403 "))
                assertEquals(host,"home",gate.refused[plainName(host)])
                assertFalse(host,gate.allows("https://$host/file"))
            }
            assertTrue(ask(gate,"CONNECT gone.example:443 HTTP/1.1").contains(" 502 "))
            assertEquals("name",gate.refused["gone.example"])
            // Not encrypted, and the app was saved with https.
            assertTrue(ask(gate,"GET http://plain.example/ HTTP/1.1").contains(" 403 "))
            assertEquals("plain",gate.refused["plain.example"])
            assertTrue(ask(gate,"nonsense").contains(" 400 "))
        }
    }

    @Test fun aWebsiteAtHomeReachesOnlyItself() {
        val here = NetworkInterface.getNetworkInterfaces().toList().flatMap { it.inetAddresses.toList() }
            .firstOrNull { it is Inet4Address && !it.isLoopbackAddress && it.isSiteLocalAddress }
        assumeTrue(here != null)
        ServerSocket(0,5,here).use { site ->
            val got = StringBuilder()
            Thread {
                runCatching {
                    while (true) site.accept().use { s ->
                        val r = s.getInputStream().bufferedReader()
                        while (true) { val line = r.readLine() ?: break; if (line.isEmpty()) break; got.append(line).append('\n') }
                        s.getOutputStream().write("HTTP/1.1 204 Fine\r\n\r\n".toByteArray())
                    }
                }
            }.apply { isDaemon = true }.start()
            val port = site.localPort
            SiteGate(true,"nas.lan" to port,emptySet(),{ emptyList() }) { listOf(here!!) }.use { gate ->
                assertEquals("HTTP/1.1 204 Fine",ask(gate,"GET http://nas.lan:$port/list?a=1 HTTP/1.1\r\nHost: nas.lan\r\nProxy-Connection: keep-alive"))
                assertTrue(got.toString(),got.startsWith("GET /list?a=1 HTTP/1.1\nHost: nas.lan\nConnection: close"))
                assertTrue(ask(gate,"GET http://nas.lan:${port+1}/ HTTP/1.1").contains(" 403 "))
                assertTrue(ask(gate,"GET http://other.lan:$port/ HTTP/1.1").contains(" 403 "))
                assertTrue(gate.allows("http://nas.lan:$port/x"))
            }
            // The same machine may also be Bob's server. Only where Bob waits for this phone stays closed.
            for ((bob,answer) in listOf(4 to "HTTP/1.1 204 Fine",port to "HTTP/1.1 403 Closed"))
                SiteGate(true,"nas.lan" to port,setOf(here!! to bob),{ emptyList() }) { listOf(here) }.use { gate ->
                    assertEquals(answer,ask(gate,"GET http://nas.lan:$port/ HTTP/1.1"))
                }
            // The phone itself stays closed, also when the record says so.
            SiteGate(true,"nas.lan" to port,emptySet(),{ listOf(here!! to 24) }) { listOf(here!!) }.use { gate ->
                assertTrue(ask(gate,"GET http://nas.lan:$port/ HTTP/1.1").contains(" 403 "))
            }
        }
    }

    @Test fun programsAreLeftToTheBrowser() {
        assertTrue(isProgram("game.APK",""))
        assertTrue(isProgram("file.bin","application/vnd.android.package-archive"))
        assertFalse(isProgram("paper.pdf","application/pdf"))
    }
}
