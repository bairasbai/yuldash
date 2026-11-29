package com.yuldash.app.data

import android.content.SharedPreferences
import org.json.JSONArray
import org.json.JSONObject

internal const val OWNER_BANK_PENDING_COMMANDS = "pending_commands"

internal class OwnerBankPendingStore(
    private val prefs: SharedPreferences,
    private val generation: Long,
    private val scope: String,
) {
    private val api = ApiClient.apiBase()
    private val user = ApiClient.myUserId()
    private val sid = ApiClient.currentToken()?.let(::parseJwtAuthSessionId)
    private val key = JSONArray().put(api).put(user).put(sid).put(scope).toString()

    fun active(): Boolean = user != null && sid != null && ApiClient.isCurrentSession(generation) &&
        ApiClient.apiBase() == api && ApiClient.myUserId() == user &&
        ApiClient.currentToken()?.let(::parseJwtAuthSessionId) == sid

    private fun records(): JSONObject = JSONObject(prefs.getString(OWNER_BANK_PENDING_COMMANDS, "{}") ?: "{}")

    fun read(): OwnerBankCommand? {
        check(active())
        return records().optJSONObject(key)?.let(::parseStoredOwnerBankCommand)
    }

    fun keep(command: OwnerBankCommand): Boolean {
        var kept = false
        ApiClient.runIfCurrentSession(generation) {
            check(active())
            val current = records()
            if (!current.has(key)) {
                val record = JSONObject().put("checkout_id", command.checkoutId).put("kind", command.kind.wire)
                    .put("body", command.json())
                check(prefs.edit().putString(OWNER_BANK_PENDING_COMMANDS, current.put(key, record).toString()).commit())
                kept = true
            }
        }
        return kept
    }

    fun clear(command: OwnerBankCommand) {
        ApiClient.runIfCurrentSession(generation) {
            if (active() && read() == command) {
                val remaining = records().apply { remove(key) }
                val update = prefs.edit()
                if (remaining.length() == 0) update.remove(OWNER_BANK_PENDING_COMMANDS)
                else update.putString(OWNER_BANK_PENDING_COMMANDS, remaining.toString())
                check(update.commit())
            }
        }
    }
}
