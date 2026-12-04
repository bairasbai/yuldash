package com.yuldash.app.data

import org.json.JSONArray
import org.json.JSONObject

internal fun driverRidesPath(status: String?): String =
    if (status.isNullOrBlank()) "/driver/rides" else "/driver/rides?status=$status"

internal fun parseDriverRides(body: JSONObject): List<RideDto> {
    val rides = body.getJSONArray("items")
    return List(rides.length()) { rides.getJSONObject(it).toRideDto() }
}

internal suspend fun ApiClient.getDriverRideForStopEdit(rideId: Int, generation: Long): Result<RideDto> =
    authorized("GET", driverRidesPath("all"), null, generation, freshRead = true).mapCatching { body ->
        val rides = body.getJSONArray("items")
        (0 until rides.length()).asSequence().map { rides.getJSONObject(it) }
            .first { it.optInt("id") == rideId }.toStopEditRideDto()
    }

internal suspend fun ApiClient.editRideStops(
    rideId: Int,
    stops: List<String>,
    stopPrices: List<Int>,
    stopBoardingMinutes: List<Int>,
    termsVersion: Long,
    openOffersVersion: String?,
    generation: Long,
): Result<RideDto> {
    val body = JSONObject()
        .put("waypoints", stops.joinToString(" | "))
        .put("stop_prices", JSONArray(stopPrices))
        .put("stop_boarding_minutes", JSONArray(stopBoardingMinutes))
        .put("expected_terms_version", termsVersion)
    if (openOffersVersion != null) {
        body.put("drop_offers", true)
        body.put("open_offers_version", openOffersVersion)
    }
    return authorized(
        "POST", "/rides/$rideId/edit", body, generation, retryOnNetwork = false, withoutAuthReplay = true,
    ).mapCatching { it.toStopEditRideDto() }
}
