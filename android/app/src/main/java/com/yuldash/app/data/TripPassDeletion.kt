package com.yuldash.app.data

import android.content.SharedPreferences
import org.json.JSONArray
import java.util.WeakHashMap

/** IDs only. Keep deletion barriers until the store's coordinated logout reset. */
internal object TripPassDeletion {
    const val KEY = "trip_pass_deletions_v1"
    const val REVOCATIONS = "trip_pass_revocations_v1"
    private val uncommitted = WeakHashMap<SharedPreferences, Set<Int>>()
    private val uncommittedRevocations = WeakHashMap<SharedPreferences, Set<Int>>()

    private fun storedIds(plain: SharedPreferences, key: String): Set<Int> =
        if (plain.contains(key)) {
            val array = JSONArray(requireNotNull(plain.getString(key, null)))
            (0 until array.length()).map { index ->
                val value = array.get(index)
                require(value is Int && value > 0)
                value
            }.toSet()
        } else emptySet()
    private fun ids(plain: SharedPreferences): Set<Int> = storedIds(plain, KEY) + uncommitted[plain].orEmpty()
    private fun revocations(plain: SharedPreferences): Set<Int> =
        storedIds(plain, REVOCATIONS) + uncommittedRevocations[plain].orEmpty()

    @Synchronized fun blocks(plain: SharedPreferences, bookingId: Int): Boolean =
        runCatching { bookingId in ids(plain) }.getOrDefault(true)

    @Synchronized fun confirmedIds(plain: SharedPreferences): Set<Int> =
        if (uncommitted.containsKey(plain)) emptySet() else runCatching { ids(plain) }.getOrDefault(emptySet())

    private fun commit(plain: SharedPreferences, values: Set<Int>): Boolean {
        uncommitted[plain] = values
        val saved = runCatching {
            plain.edit().putString(KEY, JSONArray(values.sorted()).toString()).commit()
        }.getOrDefault(false)
        if (saved) uncommitted.remove(plain)
        return saved
    }

    @Synchronized fun request(plain: SharedPreferences, bookingId: Int): Boolean = runCatching {
        require(bookingId > 0)
        // Recommit even if present in memory: an earlier false may not have reached disk.
        commit(plain, ids(plain) + bookingId)
    }.getOrDefault(false)

    /** An access denial retires this copy. A later authorized save may create a new one. */
    @Synchronized fun requestRevocation(plain: SharedPreferences, bookingId: Int): Boolean = runCatching {
        require(bookingId > 0)
        val pending = revocations(plain) + bookingId
        uncommittedRevocations[plain] = pending
        if (!saveRevocations(plain, pending)) return@runCatching false
        uncommittedRevocations.remove(plain)
        true
    }.getOrDefault(false)

    @Synchronized fun revocationPending(plain: SharedPreferences, bookingId: Int): Boolean =
        runCatching { bookingId in revocations(plain) }.getOrDefault(true)

    @Synchronized fun reconcileRevocations(
        plain: SharedPreferences,
        secure: SharedPreferences?,
        migrationFinished: Boolean,
        bookingId: Int? = null,
    ): Boolean = runCatching {
        val pending = revocations(plain)
        val remove = if (bookingId == null) pending else pending.intersect(setOf(bookingId))
        if (remove.isEmpty()) return@runCatching true
        if (!migrationFinished || secure == null) return@runCatching false
        // Retry the marker, but still erase the old data if both stores can delete it now.
        if (uncommittedRevocations.containsKey(plain)) saveRevocations(plain, pending)
        if (!erase(plain, secure, remove)) return@runCatching false
        // A failed commit can mutate memory. Keep the old queue until the durable update succeeds.
        uncommittedRevocations[plain] = pending
        if (!saveRevocations(plain, pending - remove)) return@runCatching false
        uncommittedRevocations.remove(plain)
        true
    }.getOrDefault(false)

    private fun saveRevocations(plain: SharedPreferences, pending: Set<Int>): Boolean =
        plain.edit().apply {
            if (pending.isEmpty()) remove(REVOCATIONS)
            else putString(REVOCATIONS, JSONArray(pending.sorted()).toString())
        }.commit()

    @Synchronized fun reconcile(
        plain: SharedPreferences,
        secure: SharedPreferences?,
        migrationFinished: Boolean,
    ): Boolean = runCatching {
        val deleted = ids(plain)
        if (uncommitted.containsKey(plain) && !commit(plain, deleted)) return@runCatching false
        // A pending migration still holds a snapshot of the old data. Retire it first.
        if (!migrationFinished) return@runCatching false
        if (deleted.isEmpty()) return@runCatching true
        erase(plain, secure, deleted)
    }.getOrDefault(false)

    private fun erase(plain: SharedPreferences, secure: SharedPreferences?, deleted: Set<Int>): Boolean {
        val keys = deleted.map { "pass_$it" }.toSet()
        val secureCleared = secure?.edit()?.apply { keys.forEach { remove(it) } }?.commit() == true
        val plainCleared = plain.edit().apply { keys.forEach { remove(it) } }.commit()
        if (secureCleared && plainCleared) discardOfflineWriteRecovery(plain, keys)
        return secureCleared && plainCleared
    }

    /** Only after plain.clear + secure_clear_pending has reached disk. */
    @Synchronized fun resetCommitted(plain: SharedPreferences) {
        uncommitted.remove(plain)
        uncommittedRevocations.remove(plain)
    }
}
