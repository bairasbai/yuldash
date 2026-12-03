package com.yuldash.app.data

import java.time.Instant

internal enum class ReplacementRideState { Unavailable, UnknownPickup, Ready }

internal data class ReplacementRideCandidate(
    val rideId: Int,
    val fromCity: String,
    val toCity: String,
    val pickupAt: Instant,
    val pickupStop: String,
    val dropoffStop: String,
)

internal data class ReplacementRides(
    val state: ReplacementRideState,
    val seats: Int,
    val items: List<ReplacementRideCandidate>,
)

internal suspend fun getReplacementRides(bookingId: Int, generation: Long): Result<ReplacementRides> =
    ApiClient.authorized("GET", "/bookings/$bookingId/replacement-rides", null, generation).mapCatching { payload ->
        val state = when (payload.getString("state")) {
            "unavailable" -> ReplacementRideState.Unavailable
            "unknown_pickup" -> ReplacementRideState.UnknownPickup
            "ready" -> ReplacementRideState.Ready
            else -> error("Unknown replacement ride state")
        }
        if (state != ReplacementRideState.Ready) return@mapCatching ReplacementRides(state, 0, emptyList())

        val seats = payload.getInt("seats")
        require(seats > 0)
        val items = payload.getJSONArray("items")
        val candidates = List(items.length()) { index ->
            val item = items.getJSONObject(index)
            val rideId = item.getInt("ride_id")
            require(rideId > 0)
            ReplacementRideCandidate(
                rideId = rideId,
                fromCity = item.getString("from_city"),
                toCity = item.getString("to_city"),
                pickupAt = Instant.parse(item.getString("pickup_at")),
                pickupStop = item.getString("pickup_stop"),
                dropoffStop = item.getString("dropoff_stop"),
            )
        }
        ReplacementRides(state, seats, candidates)
    }
