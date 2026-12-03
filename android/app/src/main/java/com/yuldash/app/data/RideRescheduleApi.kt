package com.yuldash.app.data

import org.json.JSONArray
import org.json.JSONObject

data class BookingScheduleOfferDto(
    val version: Long,
    val agreedDepartAt: String,
    val newDepartAt: String,
    val newPickupAt: String,
    val replyUntil: String,
    val holdsSeat: Boolean,
)

internal fun JSONObject.toBookingScheduleOffer(): BookingScheduleOfferDto? {
    val version = optLong("version")
    val agreedAt = optString("agreed_depart_at")
    val departure = optString("new_depart_at")
    val pickup = optString("new_pickup_at")
    if (version <= 0 || listOf(agreedAt, departure, pickup).any(String::isBlank)) return null
    return BookingScheduleOfferDto(version, agreedAt, departure, pickup, optString("reply_until", pickup),
        optBoolean("holds_seat", true))
}

internal suspend fun rescheduleRide(
    rideId: Int, departure: String, termsVersion: Long, offsets: List<Int>?, generation: Long,
): Result<Unit> {
    val body = JSONObject().put("depart_at", departure).put("expected_terms_version", termsVersion)
    if (!offsets.isNullOrEmpty()) body.put("stop_boarding_minutes", JSONArray(offsets))
    return ApiClient.authorized("POST", "/rides/$rideId/reschedule", body, generation, oneShot = true).map { }
}

internal suspend fun answerBookingSchedule(
    bookingId: Int, version: Long, accept: Boolean, generation: Long,
): Result<Unit> = ApiClient.authorized(
    "POST", "/bookings/$bookingId/reschedule-answer",
    JSONObject().put("version", version).put("accept", accept), generation, oneShot = true,
).map { }
