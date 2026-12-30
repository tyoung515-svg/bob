package app.bob.companion.link

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties.*
import android.util.AtomicFile
import kotlinx.serialization.json.*
import java.io.File
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

class Vault(context: Context) {
    private val dir = context.noBackupFilesDir
    private val key by lazy {
        val name = "bob-link-v1"
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(name, null) as? SecretKey) ?: KeyGenerator.getInstance("AES", "AndroidKeyStore").run {
            init(KeyGenParameterSpec.Builder(name, PURPOSE_ENCRYPT or PURPOSE_DECRYPT)
                .setBlockModes(BLOCK_MODE_GCM).setEncryptionPaddings(ENCRYPTION_PADDING_NONE).build())
            generateKey()
        }
    }
    private fun file(name: String) = AtomicFile(File(dir, name))
    fun hasLink() = file("link").baseFile.exists()
    @Synchronized
    fun savePaired(name: String, data: JsonElement) { if (hasLink()) write(name,data) }

    @Synchronized
    fun saveSnapshot(data: JsonElement) {
        if (hasLink()) write("snapshot",data)
    }

    @Synchronized
    fun clear(keep: String = "") {
        for (kind in listOf("picture:","typed:","page:")) names(kind).forEach(::delete)
        listOf("workDrafts","calendarCopy","link","work","workPages","workStep","reminders","outbox","snapshot","pair","answered","seen","titles","chatFlags","answers","pendingDecisions","awaited").filter { it != keep }.forEach { file(it).delete() }
    }

    @Synchronized fun savePicture(sha: String, data: JsonObject) {
        if (!hasLink() || !sha.matches(Regex("[a-fA-F0-9]{64}")) || file("picture:$sha").baseFile.exists()) return
        write("picture:$sha",data)
        dir.listFiles()?.filter { it.name.startsWith("picture:") }?.sortedByDescending { it.lastModified() }?.drop(60)?.forEach { it.delete() }
    }

    fun delete(name: String) = file(name).delete()
    // A name ends in .new while it is being written.
    fun names(prefix: String) = dir.list().orEmpty().filter { it.startsWith(prefix) }.map { it.removeSuffix(".new").removeSuffix(".bak") }.distinct()

    @Synchronized
    fun read(name: String): JsonElement? {
        val bytes = try { file(name).readFully() } catch (_: java.io.FileNotFoundException) { return null }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, bytes, 0, 12))
        cipher.updateAAD(name.encodeToByteArray())
        return Json.parseToJsonElement(cipher.doFinal(bytes,12,bytes.size - 12).decodeToString())
    }

    @Synchronized
    fun write(name: String, data: JsonElement) {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key)
        cipher.updateAAD(name.encodeToByteArray())
        val bytes = cipher.doFinal(data.toString().encodeToByteArray())
        val file = file(name)
        val out = file.startWrite()
        try {
            out.write(cipher.iv)
            out.write(bytes)
            file.finishWrite(out)
        } catch (e: Exception) {
            file.failWrite(out)
            throw e
        }
    }
}
