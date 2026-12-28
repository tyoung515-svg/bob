package app.bob.companion

const val RECOMMENDED = "app.look.RECOMMENDED"

data class Recovery(val safe: Boolean = false, val failedRevision: Long? = null) {
    fun launch(action: String?) = if (action == RECOMMENDED) copy(safe = true) else this

    fun crash(milliseconds: Long, revision: Long) = when {
        safe -> this
        milliseconds >= 10_000 -> Recovery()
        else -> Recovery(failedRevision == revision, revision)
    }
}
