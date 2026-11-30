package com.yuldash.app

import com.yuldash.app.data.DriverOfferStateDto
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.ShownDriverOffer

/** Foreground snapshots belong to one session; a failed poll does not erase a visible card. */
internal data class DriverOfferForeground(
    val shown: InstantOrderDto? = null,
    val blocked: String? = null,
    val suppressed: ShownDriverOffer? = null,
) {
    fun observed(result: Result<DriverOfferStateDto>, nowMillis: Long): DriverOfferForeground {
        val observed = result.getOrNull() ?: return this
        val fresh = observed.offer?.takeIf { order ->
            val identity = ShownDriverOffer.from(order)
            identity != null && identity != suppressed && order.status == "offered" &&
                instantOfferRemainingMillis(order.offerExpiresAt, nowMillis) > 0L
        }
        return copy(shown = fresh, blocked = observed.blocked)
    }

    fun closeExact(expected: ShownDriverOffer): DriverOfferForeground =
        if (shown?.let { ShownDriverOffer.from(it) } == expected) copy(shown = null, suppressed = expected) else this

    fun canAct(expected: ShownDriverOffer, nowMillis: Long): Boolean =
        shown?.let { ShownDriverOffer.from(it) } == expected &&
            instantOfferRemainingMillis(expected.deadline, nowMillis) > 0L
}
