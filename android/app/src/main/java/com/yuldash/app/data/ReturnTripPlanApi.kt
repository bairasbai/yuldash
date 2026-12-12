package com.yuldash.app.data

import org.json.JSONArray
import org.json.JSONObject
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.OffsetDateTime
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.util.Locale

private val wireClock = DateTimeFormatter.ofPattern("HH:mm", Locale.ROOT)

internal data class ReturnTripPlanRequest(
    val fromCity: String,
    val toCity: String,
    val day: LocalDate,
    val earliest: LocalTime,
    val deadline: LocalTime,
    val extraPickup: String,
    val extraDropoff: String,
    val seats: Int,
    val verifiedOnly: Boolean,
    val conditions: Set<String>,
) {
    fun toWire(): JSONObject = JSONObject()
        .put("from_city", fromCity)
        .put("to_city", toCity)
        .put("date", day.toString())
        .put("earliest_time", earliest.format(wireClock))
        .put("deadline", deadline.format(wireClock))
        .put("pickup_stops", extraStops(extraPickup))
        .put("dropoff_stops", extraStops(extraDropoff))
        .put("seats", seats)
        .put("verified_only", verifiedOnly)
        .put("conditions", JSONArray(conditions.sorted()))

    private fun extraStops(place: String): JSONArray =
        JSONArray().apply { place.trim().takeIf(String::isNotEmpty)?.let(::put) }
}

internal enum class ReturnTripStatus(val wire: String) {
    Confirmed("confirmed"), Pending("pending"), Available("available"),
    NoOffer("no_offer"), Incomplete("incomplete"),
}

internal enum class ReturnTripTiming(val wire: String) {
    Fits("fits"), Late("late"), OutsideWindow("outside_window"), Unknown("unknown"),
}

internal data class ReturnTripPlan(
    val status: ReturnTripStatus,
    val partial: Boolean,
    val trip: ReturnTripOption?,
)

internal data class ReturnTripOption(
    val rideId: Int,
    val bookingId: Int?,
    val pickupStop: String,
    val dropoffStop: String,
    val pickupFromStart: Boolean,
    val dropoffAtEnd: Boolean,
    val pickupAt: Instant?,
    val dropoffAt: Instant?,
    val timing: ReturnTripTiming,
)

/** Both signed-in passengers and guests can check the reverse direction. */
internal suspend fun ApiClient.getReturnTripPlan(request: ReturnTripPlanRequest, owner: Long): Result<ReturnTripPlan> {
    val signedIn = isCurrentSession(owner)
    return authorized("POST", "/rides/return-plan", request.toWire(), owner, retryOnNetwork = false)
        .mapCatching { readReturnTripPlan(it, signedIn) }
}

internal fun readReturnTripPlan(json: JSONObject, signedIn: Boolean): ReturnTripPlan {
    val status = ReturnTripStatus.entries.single { it.wire == json.getString("status") }
    val partial = json.get("partial") as Boolean
    val trip = json.get("trip").let { if (it === JSONObject.NULL) null else (it as JSONObject).readOption() }
    when (status) {
        ReturnTripStatus.Confirmed, ReturnTripStatus.Pending -> require(signedIn && trip?.bookingId != null)
        ReturnTripStatus.Available -> require(trip != null && trip.bookingId == null && trip.timing == ReturnTripTiming.Fits)
        ReturnTripStatus.NoOffer -> require(trip == null && !partial)
        ReturnTripStatus.Incomplete -> require(trip?.bookingId == null && partial)
    }
    return ReturnTripPlan(status, partial, trip)
}

private fun JSONObject.readOption(): ReturnTripOption {
    val timing = ReturnTripTiming.entries.single { it.wire == getString("timing") }
    val pickup = nullableTime("pickup_at")
    val dropoff = nullableTime("scheduled_dropoff_at")
    if (timing == ReturnTripTiming.Fits) require(pickup != null && dropoff != null && pickup <= dropoff)
    return ReturnTripOption(
        rideId = positiveId("ride_id"),
        bookingId = get("booking_id").let { if (it === JSONObject.NULL) null else positiveId("booking_id") },
        pickupStop = (get("pickup_stop") as String).also { require(it.isNotBlank()) },
        dropoffStop = (get("dropoff_stop") as String).also { require(it.isNotBlank()) },
        pickupFromStart = get("pickup_from_start") as Boolean,
        dropoffAtEnd = get("dropoff_at_end") as Boolean,
        pickupAt = pickup,
        dropoffAt = dropoff,
        timing = timing,
    )
}

private fun JSONObject.positiveId(key: String): Int {
    val raw = get(key) as Number
    return raw.toInt().also { require(it > 0 && raw.toDouble() == it.toDouble()) }
}

private fun JSONObject.nullableTime(key: String): Instant? = get(key).let { value ->
    if (value === JSONObject.NULL) null else requireNotNull(returnTripInstant(value as String))
}

internal fun returnTripInstant(value: String): Instant? =
    runCatching { OffsetDateTime.parse(value).toInstant() }
        .getOrElse { runCatching { LocalDateTime.parse(value).toInstant(ZoneOffset.UTC) }.getOrNull() }
