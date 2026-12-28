package app.bob.companion

internal const val TEXT_LIMIT = 1024*1024
internal const val MEDIA_LIMIT = 50*1024*1024
internal const val NOTES_LIMIT = 200*1024

internal fun textRows(bytes: ByteArray, more: Boolean): List<String>? {
    val input = java.nio.ByteBuffer.wrap(bytes)
    val output = java.nio.CharBuffer.allocate(bytes.size)
    val result = Charsets.UTF_8.newDecoder().decode(input,output,!more)
    if (result.isError) return null
    val text = output.flip().toString()
    if ('\u0000' in text) return null
    return buildList {
        for (line in text.lineSequence()) {
            var offset = 0
            while (offset+2000 < line.length) {
                val next = offset + if (line[offset+1999].isHighSurrogate()) 1999 else 2000
                add(line.substring(offset,next))
                offset = next
            }
            add(line.substring(offset))
        }
    }
}
