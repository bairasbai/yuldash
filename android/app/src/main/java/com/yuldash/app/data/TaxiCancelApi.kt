package com.yuldash.app.data

import org.json.JSONObject

/** Identity, not just the amount, distinguishes a fresh consent from a retired dialog's tap. */
internal class TaxiCancelPrompt(val orderId: Int, val feeKop: Int, val changed: Boolean = false)

internal sealed interface TaxiCancelResult {
    class Changed(val prompt: TaxiCancelPrompt) : TaxiCancelResult
    class Rejected(val message: String) : TaxiCancelResult
    data object Confirmed : TaxiCancelResult
    data object Unknown : TaxiCancelResult
}

internal object TaxiCancelApi {
    /** Never fall back to /cancel: an old server ignores the amount on that route. */
    suspend fun submit(prompt: TaxiCancelPrompt, reason: String, generation: Long): TaxiCancelResult {
        val result = ApiClient.authorized(
            "POST", "/instant/orders/${prompt.orderId}/cancel-confirmed",
            JSONObject().put("reason", reason).put("expected_cancel_fee_kop", prompt.feeKop),
            generation, oneShot = true, retryOnNetwork = false, withoutAuthReplay = true,
        )
        val response = result.getOrNull()
        if (response != null) {
            // A driver can cancel just before the server reassigns the same trip.
            if (response.opt("id") != prompt.orderId || response.opt("status") != "cancelled" ||
                response.opt("cancel_by") != "passenger" || response.opt("cancel_fee_kop") != prompt.feeKop
            ) return TaxiCancelResult.Unknown
            Analytics.log("instant_order_cancel")
            return TaxiCancelResult.Confirmed
        }
        val error = result.exceptionOrNull() as? ApiException ?: return TaxiCancelResult.Unknown
        if (error.status == 409 && error.detailCode == "taxi_cancel_fee_changed") {
            // optInt silently turns malformed or absent amounts into free consent.
            val fee = error.detail?.opt("cancel_fee_now_kop") as? Int
            if (fee != null && fee >= 0 && fee != prompt.feeKop) {
                return TaxiCancelResult.Changed(TaxiCancelPrompt(prompt.orderId, fee, changed = true))
            }
            return TaxiCancelResult.Unknown
        }
        return if (error.status in 400..499 && error.status != 408)
            TaxiCancelResult.Rejected(error.message.orEmpty()) else TaxiCancelResult.Unknown
    }
}
