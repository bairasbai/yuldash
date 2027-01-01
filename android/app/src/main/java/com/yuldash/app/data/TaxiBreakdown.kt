package com.yuldash.app.data

import java.time.Instant
import org.json.JSONObject

internal const val TaxiBreakdownReason = "breakdown"

internal fun JSONObject.toTaxiBreakdownStop(): TaxiStop? {
    val lat = (opt("lat") as? Number)?.toDouble() ?: return null
    val lng = (opt("lng") as? Number)?.toDouble() ?: return null
    return if (lat in -90.0..90.0 && lng in -180.0..180.0 && (lat != 0.0 || lng != 0.0)) {
        TaxiStop(lat, lng, "")
    } else null
}

internal suspend fun ApiClient.finishTaxiBreakdown(
    order: InstantOrderDto,
    generation: Long,
    stop: TaxiArrivalFix?,
    canSubmit: () -> Boolean,
    canShareStop: () -> Boolean,
): Result<InstantOrderDto> {
    val posted = postTaxiBreakdown(order, generation, stop, canSubmit, canShareStop)
    if (posted.isSuccess || !canSubmit()) return posted
    return getInstantOrder(order.id, generation, freshRead = true)
}

private suspend fun ApiClient.postTaxiBreakdown(
    order: InstantOrderDto,
    generation: Long,
    stop: TaxiArrivalFix?,
    canSubmit: () -> Boolean,
    canShareStop: () -> Boolean,
): Result<InstantOrderDto> {
    val proof = stop?.takeIf { canShareStop() && it.isFresh() }
    if (stop != null && proof == null) {
        return Result.failure(IllegalStateException("Taxi breakdown stop unavailable"))
    }
    val body = JSONObject().put("boarding_revision", order.boardingRevision).put("reassigns", order.reassigns)
    if (proof != null) {
        body.put("stop", JSONObject()
            .put("lat", proof.lat)
            .put("lng", proof.lng)
            .put("measured_at", Instant.ofEpochMilli(proof.measuredAtMs).toString())
            .put("shared", true))
    }
    return taxiAttemptPost("/instant/orders/${order.id}/breakdown", body, generation, admitWire = {
        canSubmit() && (proof == null || (canShareStop() && proof.isFresh()))
    }).mapCatching {
        it.toInstantOrderSnapshot().also { completed ->
            require(completed.id == order.id && completed.driverId == order.driverId &&
                completed.role == "driver" && completed.status == "done" &&
                completed.earlyFinishReason == TaxiBreakdownReason && completed.reassigns == order.reassigns)
        }
    }
}
