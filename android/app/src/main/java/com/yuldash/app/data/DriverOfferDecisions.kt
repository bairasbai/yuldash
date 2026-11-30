package com.yuldash.app.data

import android.net.Uri
import java.util.UUID
import kotlinx.coroutines.CancellationException
import org.json.JSONObject

private val exactOfferDigest = Regex("[0-9a-f]{64}")
private val feedbackPattern = Regex("[1-9][0-9]{0,11}\\.[0-9a-f]{64}\\.[0-9a-f]{64}")

internal data class ShownDriverOffer(val orderId: Int, val deadline: String, val revision: String) {
    fun wireBody() = JSONObject().put("offer_expires_at", deadline).put("offer_revision", revision)

    companion object {
        fun from(order: InstantOrderDto): ShownDriverOffer? {
            val deadline = order.offerExpiresAt ?: return null
            val revision = order.acceptOfferRevision ?: return null
            if (order.id <= 0 || deadline.length !in 1..40 || !exactOfferDigest.matches(revision)) return null
            return ShownDriverOffer(order.id, deadline, revision)
        }
    }
}

internal enum class DriverOfferEvidence { None, Pending, Applied, Retired, Obsolete, Unavailable, SessionChanged }
internal sealed interface DriverOfferTap {
    data class Applied(val order: InstantOrderDto) : DriverOfferTap
    data object Changed : DriverOfferTap
    data object Pending : DriverOfferTap
    data object Unavailable : DriverOfferTap
    data object SessionChanged : DriverOfferTap
}
internal data class DriverSkipReceipt(val orderId: Int, val receipt: String)
internal sealed interface DriverSkipTap {
    data class Released(val feedback: DriverSkipReceipt?) : DriverSkipTap
    data object Changed : DriverSkipTap
    data object Pending : DriverSkipTap
    data object Unavailable : DriverSkipTap
    data object SessionChanged : DriverSkipTap
}

/** The only mutation paths are exact, one-shot and bound to the captured signed-in session. */
internal class DriverOfferDecisions(
    private val driverId: Int,
    private val sameOwner: () -> Boolean,
    private val storage: DriverAcceptAttemptStorage,
    private val request: suspend (String, String, JSONObject?, () -> Boolean) -> Result<JSONObject>,
    private val parseOrder: (JSONObject) -> InstantOrderDto,
) {
    suspend fun accept(order: InstantOrderDto): DriverOfferTap {
        if (!sameOwner()) return DriverOfferTap.SessionChanged
        val shown = ShownDriverOffer.from(order) ?: return DriverOfferTap.Unavailable
        val proof = order.acceptOfferProof?.takeIf(exactOfferDigest::matches) ?: return DriverOfferTap.Unavailable
        val item = DriverAcceptPending(UUID.randomUUID().toString(), shown.orderId, shown.deadline, shown.revision, proof)
        val reserved = safe { storage.reserve(item) } ?: return if (sameOwner()) {
            DriverOfferTap.Unavailable
        } else DriverOfferTap.SessionChanged
        if (!sameOwner()) return DriverOfferTap.SessionChanged
        if (!reserved) return DriverOfferTap.Pending
        val response = request("POST", "/instant/orders/${item.orderId}/accept/v3", shown.wireBody(),
            { sameOwner() && storage.ownsOnWire(item) })
        if (!sameOwner()) return DriverOfferTap.SessionChanged
        val payload = response.getOrNull()?.let { safe { parseOrder(it) } }
        if (payload != null && payload.id == item.orderId && payload.driverId == driverId &&
            payload.role == "driver" && payload.status == "accepted"
        ) {
            safe { storage.release(item.attempt) }
            return if (sameOwner()) DriverOfferTap.Applied(payload) else DriverOfferTap.SessionChanged
        }
        return if (response.exceptionOrNull().isChanged()) DriverOfferTap.Changed else DriverOfferTap.Pending
    }

    suspend fun resolve(explicit: Boolean): DriverOfferEvidence {
        if (!sameOwner()) return DriverOfferEvidence.SessionChanged
        // A failed read is not evidence that the reservation is empty.
        val saved = safe { PendingRead(storage.pending()) } ?: return unavailable()
        if (!sameOwner()) return DriverOfferEvidence.SessionChanged
        val item = saved.item ?: return DriverOfferEvidence.None
        val query = "order_id=${item.orderId}&offer_expires_at=${Uri.encode(item.deadline)}&offer_revision=${item.offerRevision}"
        val read = request("GET", "/instant/driver/accept-status/v2?$query", null, sameOwner)
        if (!sameOwner()) return DriverOfferEvidence.SessionChanged
        val state = read.getOrNull()?.optString("state") ?: return unavailable()
        val resolved = if (state == "unknown" && explicit && item.offerProof != null) {
            if (safe { storage.pending() } != item) return unavailable()
            val body = ShownDriverOffer(item.orderId, item.deadline, item.offerRevision)
                .wireBody().put("offer_proof", item.offerProof)
            request("POST", "/instant/orders/${item.orderId}/accept-retirement/v3", body,
                { sameOwner() && storage.ownsOnWire(item) })
                .getOrNull()?.optString("state") ?: return unavailable()
        } else state
        if (!sameOwner()) return DriverOfferEvidence.SessionChanged
        val result = when (resolved) {
            "committed" -> DriverOfferEvidence.Applied
            "retired" -> DriverOfferEvidence.Retired
            "obsolete" -> if (explicit && state == "unknown" && item.offerProof != null) {
                DriverOfferEvidence.Obsolete
            } else return unavailable()
            "unknown" -> return DriverOfferEvidence.Pending
            else -> return unavailable()
        }
        if (safe { storage.release(item.attempt) } != true) return unavailable()
        return if (sameOwner()) result else DriverOfferEvidence.SessionChanged
    }

    suspend fun skip(order: InstantOrderDto): DriverSkipTap {
        if (!sameOwner()) return DriverSkipTap.SessionChanged
        val shown = ShownDriverOffer.from(order) ?: return DriverSkipTap.Unavailable
        val pending = safe { PendingRead(storage.pending()) } ?: return DriverSkipTap.Unavailable
        if (!sameOwner()) return DriverSkipTap.SessionChanged
        if (pending.item?.let { ShownDriverOffer(it.orderId, it.deadline, it.offerRevision) } == shown) {
            return DriverSkipTap.Pending
        }
        val response = request("POST", "/instant/orders/${shown.orderId}/decline/v3", shown.wireBody(), sameOwner)
        if (!sameOwner()) return DriverSkipTap.SessionChanged
        val result = response.getOrNull()
        if (result != null && result.opt("order_id") == shown.orderId && result.opt("released") == true) {
            val receipt = (result.opt("feedback_receipt") as? String)?.takeIf(feedbackPattern::matches)
            return DriverSkipTap.Released(receipt?.let { DriverSkipReceipt(shown.orderId, it) })
        }
        return if (response.exceptionOrNull().isChanged()) DriverSkipTap.Changed else DriverSkipTap.Unavailable
    }

    suspend fun feedback(receipt: DriverSkipReceipt, reason: String) {
        if (!sameOwner() || receipt.orderId <= 0 || !feedbackPattern.matches(receipt.receipt)) return
        if (reason !in setOf("far", "cheap", "direction", "busy", "break", "other")) return
        val body = JSONObject().put("receipt", receipt.receipt).put("reason", reason)
        request("POST", "/instant/orders/${receipt.orderId}/decline-feedback/v1", body, sameOwner)
    }

    private fun Throwable?.isChanged(): Boolean =
        this is ApiException && status == 409 && detailCode == "taxi_offer_changed"

    private data class PendingRead(val item: DriverAcceptPending?)
    private fun unavailable() = if (sameOwner()) DriverOfferEvidence.Unavailable else DriverOfferEvidence.SessionChanged

    private suspend fun <T> safe(action: suspend () -> T): T? = try {
        action()
    } catch (error: CancellationException) {
        throw error
    } catch (_: Exception) {
        null
    }
}
