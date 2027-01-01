package com.yuldash.app.data

import android.content.SharedPreferences
import java.util.UUID
import org.json.JSONObject

/** Access only through the encrypted store, serialized by the session monitor. */
internal class RidePublicationDraftStore(
    private val read: (String) -> String?,
    private val write: (String, String?) -> Boolean,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    data class Owner(val base: String, val userId: Int, val loginScope: String) {
        init {
            require(base.isNotBlank() && userId > 0 && loginScope.isNotBlank())
        }

        internal fun stamp(): String = JSONObject()
            .put("base", base).put("id", userId).put("login", loginScope).toString()
    }

    data class Editor(val form: String, val prefill: String?, val id: String = UUID.randomUUID().toString())

    private data class Entry(val created: Long, val changed: Long, val data: JSONObject)

    fun editor(owner: Owner): Editor? = current(EDITOR_KEY, owner, clock())?.data?.let {
        Editor(it.getString("form"), (it.opt("prefill") as? String), it.getString("id"))
    }

    fun saveEditor(owner: Owner, editor: Editor) {
        validateBody(editor.form)
        require((editor.prefill?.toByteArray(Charsets.UTF_8)?.size ?: 0) <= MAX_BODY_BYTES)
        val now = clock()
        val existing = current(EDITOR_KEY, owner, now)
        val data = JSONObject().put("form", editor.form).put("prefill", editor.prefill ?: JSONObject.NULL).put("id", editor.id)
        val created = existing?.takeIf { it.data.opt("id") == editor.id }?.created ?: now
        save(EDITOR_KEY, owner, Entry(created, now, data))
    }

    fun clearEditor(owner: Owner, expected: Editor? = null): Boolean {
        val current = editor(owner)
        if (expected != null && current != null && current.id != expected.id) return false
        erase(EDITOR_KEY)
        return true
    }

    fun saveAttempt(owner: Owner, slot: RidePublicationIntent.Slot, wireBody: String) {
        validateBody(wireBody)
        val now = clock()
        require(now >= slot.createdAt && now - slot.createdAt < MAX_AGE_MS)
        val fingerprint = CommandFingerprint.create(RidePublicationOutcome.SCOPE, null, JSONObject(wireBody))
        require(fingerprint.payloadHash == slot.hash && fingerprint.wireBody == wireBody)
        val data = JSONObject().put("key", slot.key).put("hash", slot.hash).put("body", wireBody)
        save(ATTEMPT_KEY, owner, Entry(slot.createdAt, now, data))
    }

    fun attempt(owner: Owner, slot: RidePublicationIntent.Slot): String? {
        val entry = current(ATTEMPT_KEY, owner, clock()) ?: return null
        val data = entry.data
        if (entry.created != slot.createdAt || data.opt("key") != slot.key || data.opt("hash") != slot.hash) return null
        val body = data.getString("body")
        val checked = CommandFingerprint.create(RidePublicationOutcome.SCOPE, null, JSONObject(body))
        check(checked.payloadHash == slot.hash && checked.wireBody == body)
        return body
    }

    fun clearAttempt(owner: Owner, key: String) {
        val attempt = current(ATTEMPT_KEY, owner, clock())
        if (attempt == null || attempt.data.opt("key") == key) erase(ATTEMPT_KEY)
    }

    fun discard() = SESSION_KEYS.forEach(::erase)

    fun discardEditor() {
        erase(EDITOR_KEY)
        erase(ATTEMPT_KEY)
    }

    fun series(owner: Owner, account: String): RideSeriesBody? =
        current(SERIES_KEY, owner, clock())?.takeIf { it.data.opt("account") == account }?.let {
            RideSeriesBody(it.data.getString("body"), it.created)
        }

    fun saveSeries(owner: Owner, account: String, body: String, created: Long) {
        validateBody(body)
        val now = clock()
        require(created in 0..now && now - created < MAX_AGE_MS)
        save(SERIES_KEY, owner, Entry(created, now, JSONObject().put("account", account).put("body", body)))
    }

    fun importLegacySeries(owner: Owner, account: String, body: String, created: Long) {
        if (current(SERIES_KEY, owner, clock()) == null) saveSeries(owner, account, body, created)
    }

    fun clearSeries() = erase(SERIES_KEY)

    fun prune(owner: Owner) {
        val now = clock()
        listOf(EDITOR_KEY, ATTEMPT_KEY, SERIES_KEY).forEach { current(it, owner, now) }
    }

    private fun current(key: String, owner: Owner, now: Long): Entry? {
        val value = read(key) ?: return null
        if (value.startsWith(ERASED_PREFIX)) return null
        val entry = runCatching {
            val record = JSONObject(value)
            require(record.opt("version") == VERSION && record.opt("owner") == owner.stamp())
            val created = record.getLong("created")
            val changed = record.getLong("changed")
            require(created >= 0 && changed in created..now && now - created < MAX_AGE_MS)
            Entry(created, changed, record.getJSONObject("data"))
        }.getOrNull()
        if (entry == null) erase(key)
        return entry
    }

    private fun save(key: String, owner: Owner, entry: Entry) {
        require(entry.created in 0..entry.changed)
        val row = JSONObject().put("version", VERSION).put("owner", owner.stamp())
            .put("created", entry.created).put("changed", entry.changed).put("data", entry.data)
        check(write(key, row.toString()))
    }

    private fun erase(key: String) {
        // A failed preferences commit can update memory before hitting disk. A fresh marker
        // forces the next attempt to replace the old encrypted body on disk as well.
        check(write(key, ERASED_PREFIX + UUID.randomUUID()))
    }

    private fun validateBody(body: String) {
        require(body.toByteArray(Charsets.UTF_8).size <= MAX_BODY_BYTES)
        JSONObject(body)
    }

    companion object {
        const val EDITOR_KEY = "ride_publication_editor"
        const val ATTEMPT_KEY = "ride_publication_prepared"
        private const val SERIES_KEY = "ride_publication_series"
        val SESSION_KEYS = listOf(EDITOR_KEY, ATTEMPT_KEY, SERIES_KEY)
        internal const val ERASED_PREFIX = "cleared:"
        private const val VERSION = 1
        private const val MAX_BODY_BYTES = 64 * 1024
        private const val MAX_AGE_MS = 24 * 60 * 60 * 1000L

        fun clear(editor: SharedPreferences.Editor) {
            SESSION_KEYS.forEach(editor::remove)
        }
    }
}
