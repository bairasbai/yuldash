package com.yuldash.app.data

import android.content.SharedPreferences
import java.time.Duration
import java.time.Instant
import org.json.JSONArray
import org.json.JSONObject

internal enum class JointCapActor { Passenger, Driver }

internal enum class JointCapAction(val actor: JointCapActor) {
    Quote(JointCapActor.Passenger), Accept(JointCapActor.Passenger), Confirm(JointCapActor.Driver),
}

internal data class JointCapCommand(
    val action: JointCapAction,
    val scope: JointDetourCapScope,
    val consent: JointDetourCapConsent? = null,
) {
    init { require((action == JointCapAction.Quote) == (consent == null)) }

    fun json(): JSONObject = (consent?.body(scope) ?: scope.body()).put("action", action.name)
}

internal data class JointCapPending(val command: JointCapCommand, val createdAt: Instant) {
    fun isCurrentAt(now: Instant): Boolean = !now.isBefore(createdAt) && now.isBefore(createdAt.plus(RETENTION))

    fun json(): JSONObject = command.json().put("created_at", createdAt.toString())

    companion object {
        private val RETENTION = Duration.ofHours(24)

        fun parse(record: JSONObject): JointCapPending {
            val action = JointCapAction.valueOf(record.getString("action"))
            fun side(kind: String) = DetourCapScope(
                record.get("${kind}_proposal_id") as String, record.get("${kind}_proposal_version") as Int,
            )
            val scope = JointDetourCapScope(side("pickup"), side("dropoff"))
            val consent = if (action == JointCapAction.Quote) null else
                JointDetourCapConsent(record.capOfferId(), record.capRubles())
            return JointCapPending(JointCapCommand(action, scope, consent), Instant.parse(record.getString("created_at")))
        }
    }
}

/** One encrypted record per booking and role, bound to the account and server session. */
internal class JointDetourCapPendingStore(
    private val generation: Long,
    private val bookingId: Int,
    private val actor: JointCapActor,
) {
    fun read(): JointCapPending? = update { _, _, existing -> existing }

    fun keep(pending: JointCapPending): Boolean = update { records, key, existing ->
        require(pending.command.action.actor == actor)
        if (existing == null) records.put(key, pending.json())
        existing == null
    }

    fun clear(pending: JointCapPending) = update { records, key, existing ->
        if (existing == pending) records.remove(key)
    }

    private fun <T> update(change: (JSONObject, String, JointCapPending?) -> T): T = access { prefs ->
        val userId = checkNotNull(ApiClient.myUserId())
        val sid = checkNotNull(ApiClient.currentToken()?.let(::parseJwtAuthSessionId))
        val key = JSONArray().put(ApiClient.apiBase()).put(userId).put(sid).put(bookingId).put(actor.name).toString()
        val records = JSONObject(prefs.getString(PREF_KEY, "{}") ?: "{}")
        val before = records.toString()
        val now = Instant.now()
        records.keys().asSequence().toList().forEach { id ->
            val pending = JointCapPending.parse(records.getJSONObject(id))
            if (!pending.isCurrentAt(now)) records.remove(id)
        }
        val existing = records.optJSONObject(key)?.let(JointCapPending::parse)
        check(existing == null || existing.command.action.actor == actor)
        val result = change(records, key, existing)
        if (records.toString() != before) {
            val editor = prefs.edit()
            if (records.length() == 0) editor.remove(PREF_KEY) else editor.putString(PREF_KEY, records.toString())
            check(editor.commit())
        }
        result
    }

    private fun <T> access(action: (SharedPreferences) -> T): T {
        // Wrap the nullable read so that loss of storage/ownership remains distinguishable from an empty record.
        return checkNotNull(ApiClient.encryptedAccountPreferences(generation) { Box(action(it)) }).value
    }

    private data class Box<T>(val value: T)

    companion object {
        const val PREF_KEY = "joint_detour_cap_pending"
        fun clear(editor: SharedPreferences.Editor) { editor.remove(PREF_KEY) }
    }
}
