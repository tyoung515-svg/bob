package app.bob.companion

import app.bob.companion.look.*
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject

// Frozen work-shared/ref.py rules. Suggestions can only originate at the server.
private val cue = Regex("""(option|choose|pick one|pick a|next step|would you like|want me to|shall i|which (?:one|should)|your call|say\s+\"?\d)""",RegexOption.IGNORE_CASE)
private val optionLine = Regex("""^\s*(?:\d+[.)]|[-*+])\s+\S""")
private val risky = Regex("""\b(?:wire|trash|discard|get\s+rid\s+of|forward\s+(?:it|this|that|them|the|my)|(?:message|text|tell|call|write\s+to|reply\s+to)\s+(?:him|her|them|my|mom|dad))\b|[\w.+-]+@[\w.-]+\.\w+|(?:[$€£฿¥]|\b(?:usd|eur|gbp|thb))\s*\d|\d\s*(?:dollars?|euros?|pounds?|baht|usd|eur|gbp|thb)\b|\d\s*บาท|ส่ง|สั่ง|ทิ้ง|\b(approv\w*|allow|authori[sz]\w*|confirm\w*|pay\w*|buy\w*|purchas\w*|order(?:ed|s)?|transfer\w*|refund\w*|subscri\w*|delet\w*|eras\w*|wip(?:e|es|ing)|remov\w*|drop|uninstall\w*|overwrit\w*|reset\w*|password\w*|passcode\w*|passwd|otp|pin|secret\w*|token\w*|api keys?|credential\w*|(?:verification|security|login) codes?|publish\w*|deploy\w*|releas\w*|merg\w*|push\w*|send\w*|e-?mail\w*|post(?:ed|s|ing)?|tweet\w*|accept\w*|sign(?:ed|s|ing)?|withdraw\w*|charg\w*|book(?:ed|s|ing)?|install\w*|cancel\w*|format\w*|kill\w*|stop\w*|share\w*|rm|sudo)\b|อนุมัติ|อนุญาต|ยืนยัน|จ่าย|ชำระ|โอน|ซื้อ|สั่งซื้อ|คืนเงิน|ลบ|ล้างข้อมูล|รหัส|เผยแพร่|โพสต์|ส่งอีเมล|ส่งข้อความ|ส่งให้|ยอมรับ|เซ็น|จอง|ยกเลิก|ติดตั้ง""",RegexOption.IGNORE_CASE)
private val bare = setOf("agreed", "continue", "do it", "do that", "go", "go ahead", "go for it", "let's do it", "lets do it", "looks good", "ok", "okay", "please do", "proceed", "run it", "sounds good", "start it", "sure", "that one", "yeah", "yep", "yes", "ตกลง", "ทำเลย", "เอาเลย", "โอเค", "ใช่", "ได้", "ได้เลย")
private val filler = Regex("""yes|yeah|yep|ok|okay|sure|go|ahead|and|with|do|it|that|this|them|all|both|of|for|on|now|just|proceed|continue|(?:\d|ใช่|ได้|โอเค|ตกลง|ทำ|เอา|จัดการ|ต่อ|ทั้งหมด|เลย)+""")
private val fenced = Regex("""```options?\s*\n([\s\S]*?)```""",RegexOption.IGNORE_CASE)
private val block = Regex(""":::options\s*\n([\s\S]*?)\n:::""",RegexOption.IGNORE_CASE)
private val marker = Regex("""^\s*(?:[-*+]|\d+[.)]|\[[ xX]\])\s+""")
fun options(text: String): List<String> {
    fun tidy(line: String) = marker.replace(line,"").replace("**","").replace("`","").trim()
    fun valid(s: String) = s.codePointCount(0,s.length) in 1..600
    val group = (fenced.find(text) ?: block.find(text))?.groupValues?.get(1)
    val explicit = group?.lines().orEmpty().map(::tidy).filter(::valid)
    if (explicit.size >= 2) return explicit.take(6)
    val lines = text.lines()
    for (i in lines.indices.reversed()) {
        if (!cue.containsMatchIn(lines[i]) || optionLine.containsMatchIn(lines[i])) continue
        var j = i + 1
        while (j < lines.size && lines[j].isBlank()) j++
        if (j - i > 6) continue
        val found = mutableListOf<String>()
        while (j < lines.size && (lines[j].isBlank() || optionLine.containsMatchIn(lines[j]))) {
            tidy(lines[j++]).takeIf(::valid)?.let(found::add)
        }
        if (found.size in 2..6) return found
    }
    return emptyList()
}

fun suggestionWanted(c: JsonObject): Boolean {
    val reply = c.str("reply")
    return c.flag("show") && c.str("started_by") == "person" && c.str("app") in listOf("pc","phone") &&
        c.str("ended") == "complete" && c.flag("newest") && !c.flag("busy") && !c.flag("waiting_for_person") &&
        !c.flag("workflow") && (!c.flag("local_chat") || c.flag("same_local_model")) && reply.isNotBlank() &&
        reply.lines().none { it.startsWith("```bob-") } && options(reply).isEmpty()
}
private val markup = Regex("""[`|]|\*\*|^[#>]|^[-+*] |^\d+[.)] |\]\(|</?\w|https?:|www\.|\w\.(com|net|org|io|dev|app)\b""",RegexOption.IGNORE_CASE)
fun suggestionOk(text: String): String? {
    if (text.codePoints().anyMatch { Character.getType(it).toByte() in listOf(Character.CONTROL,Character.FORMAT,Character.LINE_SEPARATOR,Character.PARAGRAPH_SEPARATOR) }) return null
    var line = text.trim()
    if (line.length > 1 && "${line.first()}${line.last()}" in listOf("\"\"","“”","''")) line = line.drop(1).dropLast(1).trim()
    if (line.codePointCount(0,line.length) !in 2..120 || '\n' in line || line == "NONE" || line.startsWith('/') ||
        markup.containsMatchIn(line) || risky.containsMatchIn(line)) return null
    val plain = line.lowercase().replace(Regex("""[.!…,]+|ครับ|ค่ะ|คะ|นะ|\b(?:please|thanks?|then)\b""")," ")
        .trim().replace(Regex("""\s+""")," ").replace(Regex("""^(?:(?:yes|yeah|ok|okay|sure) )+"""),"")
    return line.takeUnless { plain.isBlank() || plain in bare || plain.split(' ').all(filler::matches) }
}
enum class Acceptance { Ignore, Fill, Delay }
fun acceptance(age: Long, enter: Boolean, keyboard: Boolean, canSend: Boolean, lines: Int) = when {
    enter && !keyboard -> Acceptance.Ignore
    !canSend || lines > 2 -> Acceptance.Fill
    age < 700 -> Acceptance.Ignore
    else -> Acceptance.Delay
}

/** What a suggestion card of the PC app says, in words: its title and lines. Null when it is none. */
internal fun suggested(body: String): Pair<String,List<String>>? {
    val data = runCatching { Json.parseToJsonElement(body) as? JsonObject }.getOrNull() ?: return null
    val title = data.str("title").ifBlank { return null }
    return title to when (data.str("type")) {
        "calendar" -> listOf(listOf(data.str("date"),data.str("start")).filter { it.isNotBlank() }.joinToString(" at "),
            data.str("note"),"Not in your calendar yet. Add it under Today, or open this chat on your PC and choose Add to Tasks.")
        "handoff" -> listOf("For " + data.str("agent").replaceFirstChar { it.uppercase() },data.str("brief"),
            "Not started yet. Open this chat on your PC to start it.")
        "workflow" -> listOf("Not started yet. You can look at it and start it under Needs you.")
        else -> return null
    }.filter { it.isNotBlank() }
}
