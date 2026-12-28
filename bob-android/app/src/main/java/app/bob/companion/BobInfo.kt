package app.bob.companion

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import okhttp3.OkHttpClient

/** Static facts about the app, kept free of Android types so they are unit-testable. */
object BobInfo {
    const val TITLE = "Bob"

    val json = Json { ignoreUnknownKeys = true }

    /** Shared HTTP client for future network features. */
    fun newHttpClient(): OkHttpClient = OkHttpClient.Builder().build()
}

@Serializable
data class AppInfo(val name: String, val applicationId: String)
