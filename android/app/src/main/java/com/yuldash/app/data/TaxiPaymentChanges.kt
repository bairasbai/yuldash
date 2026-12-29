package com.yuldash.app.data

import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONObject

internal data class TaxiPaymentOrder(val owner: Long, val id: Int)

internal enum class TaxiPaymentPhase {
    READY, LOADING, SENDING, REJECTED, UNKNOWN, CHECKING, READ_FAILED,
}

internal data class TaxiPaymentState(
    val confirmed: String? = null,
    val requested: String? = null,
    val phase: TaxiPaymentPhase = TaxiPaymentPhase.READY,
    val confirmedFor: Any? = null,
)

internal class TaxiPaymentChanges(
    private val isCurrent: (Long) -> Boolean,
    private val request: suspend (TaxiPaymentOrder, String?) -> Result<JSONObject>,
) {
    private val lock = Any()
    private val mutableStates = MutableStateFlow<Map<TaxiPaymentOrder, TaxiPaymentState>>(emptyMap())
    val states = mutableStates.asStateFlow()

    private data class Attempt(val previous: TaxiPaymentState?, val state: TaxiPaymentState)
    private data class Snapshot(val method: String, val closed: Boolean)

    suspend fun refresh(order: TaxiPaymentOrder, publication: Any) {
        val attempt = begin(order, TaxiPaymentPhase.LOADING, allowed = ::isIdle) ?: return
        try {
            val snapshot = read(order)
            val state = if (snapshot != null) TaxiPaymentState(confirmed = snapshot.method, confirmedFor = publication)
                else attempt.state.copy(phase = TaxiPaymentPhase.READ_FAILED)
            complete(order, attempt.state, state)
        } finally {
            complete(order, attempt.state, attempt.previous)
        }
    }

    suspend fun choose(order: TaxiPaymentOrder, publication: Any, method: String, canSend: () -> Boolean): String? {
        if (!isMethod(method) || !canSend()) return null
        val attempt = begin(order, TaxiPaymentPhase.SENDING, method, ::isIdle) ?: return null
        var observed = attempt.state
        var mayHaveSent = false
        try {
            val snapshot = read(order)
            if (!canSend() || !isCurrent(order.owner)) return null
            if (snapshot == null) {
                complete(order, attempt.state, observed.copy(requested = null, phase = TaxiPaymentPhase.READ_FAILED))
                return null
            }
            observed = observed.copy(confirmed = snapshot.method, confirmedFor = publication)
            if (snapshot.closed) {
                complete(order, attempt.state, observed.copy(requested = null, phase = TaxiPaymentPhase.REJECTED))
                return null
            }
            if (snapshot.method == method) {
                return method.takeIf { complete(order, attempt.state, TaxiPaymentState(confirmed = method, confirmedFor = publication)) }
            }
            currentCoroutineContext().ensureActive()
            if (!canSend() || !isCurrent(order.owner)) return null
            mayHaveSent = true
            val result = request(order, method)
            val reply = result.getOrNull()
            if (reply != null && reply.opt("payment_method") == method && reply.opt("changed") is Boolean) {
                return method.takeIf { complete(order, attempt.state, TaxiPaymentState(confirmed = method, confirmedFor = publication)) }
            }
            val error = result.exceptionOrNull()
            val rejected = error is ApiException && error.status in setOf(400, 401, 403, 404, 409, 422)
            val state = if (rejected) observed.copy(requested = null, phase = TaxiPaymentPhase.REJECTED)
                else observed.copy(phase = TaxiPaymentPhase.UNKNOWN)
            complete(order, attempt.state, state)
            return null
        } finally {
            // Cancellation after handing the command to the transport does not prove rejection.
            val fallback = if (mayHaveSent) observed.copy(phase = TaxiPaymentPhase.UNKNOWN) else attempt.previous
            complete(order, attempt.state, fallback)
        }
    }

    suspend fun verify(order: TaxiPaymentOrder, publication: Any, canVerify: () -> Boolean): String? {
        if (!canVerify()) return null
        val attempt = begin(order, TaxiPaymentPhase.CHECKING, allowed = { it?.phase == TaxiPaymentPhase.UNKNOWN })
            ?: return null
        try {
            val observed = read(order)?.method ?: return null
            if (observed != attempt.state.requested || !canVerify()) return null
            return observed.takeIf { complete(order, attempt.state, TaxiPaymentState(confirmed = observed, confirmedFor = publication)) }
        } finally {
            complete(order, attempt.state, attempt.previous)
        }
    }

    private suspend fun read(order: TaxiPaymentOrder): Snapshot? {
        val reply = request(order, null).getOrNull() ?: return null
        val id = reply.opt("id") as? Number ?: return null
        if (id.toDouble() != order.id.toDouble() || reply.opt("role") != "passenger") return null
        val method = reply.opt("payment_method") as? String ?: return null
        val closed = when (reply.opt("status")) {
            "scheduled", "created", "searching", "offered", "accepted", "arriving", "onboard" -> false
            "done", "cancelled", "expired" -> true
            else -> return null
        }
        return method.takeIf(::isMethod)?.let { Snapshot(it, closed) }
    }

    private fun begin(
        order: TaxiPaymentOrder,
        phase: TaxiPaymentPhase,
        method: String? = null,
        allowed: (TaxiPaymentState?) -> Boolean,
    ): Attempt? = synchronized(lock) {
        if (!isCurrent(order.owner) || order.id <= 0) return@synchronized null
        val owned = mutableStates.value.filterKeys { it.owner == order.owner }
        val previous = owned[order]
        if (!allowed(previous)) return@synchronized null
        val current = (previous ?: TaxiPaymentState()).copy(
            requested = method ?: previous?.requested,
            phase = phase,
        )
        mutableStates.value = owned + (order to current)
        Attempt(previous, current)
    }

    private fun complete(order: TaxiPaymentOrder, expected: TaxiPaymentState, state: TaxiPaymentState?): Boolean =
        synchronized(lock) {
            if (!isCurrent(order.owner) || mutableStates.value[order] !== expected) return@synchronized false
            mutableStates.value = if (state == null) mutableStates.value - order else mutableStates.value + (order to state)
            true
        }

    private fun isIdle(state: TaxiPaymentState?): Boolean = when (state?.phase) {
        null, TaxiPaymentPhase.READY, TaxiPaymentPhase.REJECTED, TaxiPaymentPhase.READ_FAILED -> true
        else -> false
    }

    private fun isMethod(method: String): Boolean = method == "cash" || method == "sbp" || method == "negotiate"

    companion object {
        val live = TaxiPaymentChanges(ApiClient::isCurrentSession) { order, method ->
            val path = "/instant/orders/${order.id}"
            if (method == null) {
                ApiClient.authorized("GET", path, null, order.owner, freshRead = true)
            } else {
                ApiClient.authorized("POST", "$path/payment", JSONObject().put("method", method), order.owner,
                    oneShot = true, retryOnNetwork = false, withoutAuthReplay = true)
            }
        }
    }
}
