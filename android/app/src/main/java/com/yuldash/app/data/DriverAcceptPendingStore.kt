package com.yuldash.app.data

import android.content.SharedPreferences
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject

internal const val DRIVER_ACCEPT_PENDING_KEY = "taxi_driver_accept_pending"
private val attemptPattern = Regex("[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
private val revisionPattern = Regex("[0-9a-f]{64}")

internal data class DriverAcceptPending(
    val attempt: String,
    val orderId: Int,
    val deadline: String,
    val offerRevision: String,
    val offerProof: String? = null,
) {
    internal fun valid(): Boolean = attemptPattern.matches(attempt) && orderId > 0 &&
        deadline.length in 1..40 && revisionPattern.matches(offerRevision) &&
        (offerProof == null || revisionPattern.matches(offerProof))
}

internal interface DriverAcceptAttemptStorage {
    suspend fun pending(): DriverAcceptPending?
    suspend fun reserve(item: DriverAcceptPending): Boolean
    suspend fun release(attempt: String): Boolean
    fun ownsOnWire(item: DriverAcceptPending): Boolean
}

/** Signed-in scope + encrypted preferences. The disk commit must precede the network write. */
internal class DriverAcceptPendingStore(private val generation: Long, private val driverId: Int) : DriverAcceptAttemptStorage {
    override suspend fun pending(): DriverAcceptPending? = access { Read(it.pending()) }.item
    override suspend fun reserve(item: DriverAcceptPending): Boolean = access { it.reserve(item) }
    override suspend fun release(attempt: String): Boolean = access { it.release(attempt) }

    override fun ownsOnWire(item: DriverAcceptPending): Boolean =
        runCatching {
            ApiClient.driverAcceptPendingStorage(generation, driverId) { prefs, scope ->
                DriverAcceptPendingRecord(prefs, scope).pending() == item
            } == true
        }.getOrDefault(false)

    private data class Read(val item: DriverAcceptPending?)
    private suspend fun <T : Any> access(action: (DriverAcceptPendingRecord) -> T): T =
        withContext(Dispatchers.IO) {
            checkNotNull(ApiClient.driverAcceptPendingStorage(generation, driverId) { prefs, scope ->
                action(DriverAcceptPendingRecord(prefs, scope))
            })
        }
}

// Called under the auth lock; separate from login and the dispatcher for fault-model tests.
internal class DriverAcceptPendingRecord(private val prefs: SharedPreferences, private val scope: String) {
    fun pending(): DriverAcceptPending? {
        val raw = prefs.getString(DRIVER_ACCEPT_PENDING_KEY, null) ?: return null
        val value = JSONObject(raw)
        check(value.getString("scope") == scope)
        return DriverAcceptPending(
            value.getString("attempt"), value.getInt("order_id"), value.getString("deadline"),
            value.getString("offer_revision"),
            if (value.has("offer_proof")) value.getString("offer_proof") else null,
        ).also { check(it.valid()) }
    }

    fun reserve(item: DriverAcceptPending): Boolean {
        require(item.valid())
        if (pending() != null) return false
        val value = JSONObject().put("scope", scope).put("attempt", item.attempt)
            .put("order_id", item.orderId).put("deadline", item.deadline).put("offer_revision", item.offerRevision)
        item.offerProof?.let { value.put("offer_proof", it) }
        check(prefs.edit().putString(DRIVER_ACCEPT_PENDING_KEY, value.toString()).commit())
        return true
    }

    /** Only after a decisive result for this attempt, never on a timer or an unknown reply. */
    fun release(attempt: String): Boolean {
        if (pending()?.attempt != attempt) return false
        check(prefs.edit().remove(DRIVER_ACCEPT_PENDING_KEY).commit())
        return true
    }
}
