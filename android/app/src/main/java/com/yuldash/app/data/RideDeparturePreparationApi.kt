package com.yuldash.app.data

import org.json.JSONObject

internal enum class RideDeparturePreparation(val wire: String) {
    Clear("clear"),
    Required("preparation_required"),
    PassengerChoicePending("passenger_choice_pending"),
    Ready("ready"),
    Scheduled("scheduled"),
}

internal data class DeparturePreparationShortfall(
    val sides: Set<String>,
    val confirmedTravelers: Int,
    val minimumTravelers: Int,
)

internal data class PassengerDeparturePreparation(
    val id: Long?,
    val shortfalls: List<DeparturePreparationShortfall>,
    val choicePending: Boolean,
)

internal object RideDeparturePreparationApi {
    suspend fun driverState(rideId: Int, owner: Long): Result<RideDeparturePreparation?> =
        ApiClient.authorized(
            "GET", "/rides/$rideId/detour/departure-preparation", null, owner, freshRead = true,
        ).allowOlderServer(::driverPreparation)

    suspend fun prepare(rideId: Int, owner: Long): Result<RideDeparturePreparation> =
        ApiClient.authorized(
            "POST", "/rides/$rideId/detour/departure-preparation", null, owner,
            oneShot = true, retryOnNetwork = false, withoutAuthReplay = true,
        ).mapCatching(::driverPreparation)

    suspend fun passengerState(bookingId: Int, owner: Long): Result<PassengerDeparturePreparation?> =
        ApiClient.authorized(
            "GET", "/bookings/$bookingId/detour/departure-preparation", null, owner, freshRead = true,
        ).allowOlderServer(::passengerPreparation)
}

private fun <T> Result<JSONObject>.allowOlderServer(parse: (JSONObject) -> T): Result<T?> =
    fold(
        onSuccess = { runCatching { parse(it) } },
        onFailure = { failure ->
            val error = failure as? ApiException
            if (error?.status == 404 && (error.detailCode == "detour_departure_preparation_off" ||
                    error.detailCode.isEmpty())) Result.success(null)
            else Result.failure(failure)
        },
    )

internal fun driverPreparation(body: JSONObject): RideDeparturePreparation {
    val stage = RideDeparturePreparation.entries.single { it.wire == body.get("state") }
    preparationId(body)
    boundedTravelers(body, "pending_bookings")
    return stage
}

internal fun Throwable.departurePreparationNeeded(): RideDeparturePreparation? {
    val error = this as? ApiException ?: return null
    if (error.status != 409) return null
    return when (error.detailCode) {
        "detour_departure_preparation_required" -> RideDeparturePreparation.Required
        "detour_departure_passenger_choice_pending" -> RideDeparturePreparation.PassengerChoicePending
        else -> null
    }
}

internal fun passengerPreparation(body: JSONObject): PassengerDeparturePreparation {
    val id = preparationId(body)
    val choicePending = body.get("choice_pending") as Boolean
    val raw = body.getJSONArray("shortfalls")
    val shortfalls = List(raw.length()) { index ->
        val entry = raw.getJSONObject(index)
        val rawSides = entry.getJSONArray("sides")
        val sides = List(rawSides.length()) { rawSides.get(it) as String }.toSet()
        require(sides.isNotEmpty() && sides.all { it == "pickup" || it == "dropoff" })
        val confirmed = boundedTravelers(entry, "confirmed_travelers")
        val minimum = boundedTravelers(entry, "minimum_travelers")
        require(confirmed < minimum)
        DeparturePreparationShortfall(sides, confirmed, minimum)
    }
    require(!choicePending || (id != null && shortfalls.isNotEmpty()))
    return PassengerDeparturePreparation(id, shortfalls, choicePending)
}

private fun preparationId(body: JSONObject): Long? {
    val value = body.get("preparation_id")
    if (value == JSONObject.NULL) return null
    return integral(value).also { require(it > 0) }
}

private fun boundedTravelers(body: JSONObject, key: String): Int =
    integral(body.get(key)).also { require(it in 0..Int.MAX_VALUE.toLong()) }.toInt()

private fun integral(value: Any): Long = when (value) {
    is Int -> value.toLong()
    is Long -> value
    else -> throw IllegalArgumentException("Expected an integer")
}
