package com.yuldash.app.data

import com.yuldash.app.parseIsoUtcMillis
import org.json.JSONObject

internal fun parseRideSeriesReview(body: JSONObject, driverId: Int): List<RideDto> {
    val dates = parseDriverRides(body)
    require(dates.distinctBy { it.id }.size == dates.size)
    require(dates.all {
        it.id > 0 && it.driverId == driverId && it.seriesManaged && it.hasBookings != null &&
            it.status == "active" && !it.hasDeparted && parseIsoUtcMillis(it.departAt) != null
    })
    return dates
}

internal suspend fun ApiClient.getRideSeriesReview(rideId: Int, owner: Long): Result<List<RideDto>> {
    val driverId = myUserId()?.takeIf { isCurrentSession(owner) } ?: return refusedSession(owner)
    return authorized(
        "GET", "/driver/rides/$rideId/series", null, owner, arrayResponse = true, freshRead = true,
    ).mapCatching { parseRideSeriesReview(it, driverId) }
}
