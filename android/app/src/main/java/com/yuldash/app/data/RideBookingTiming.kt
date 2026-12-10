package com.yuldash.app.data

import android.os.SystemClock
import java.time.Instant
import org.json.JSONObject

data class RideBookingTiming(
    val requiresManual: Boolean,
    val instantEndsAtMs: Long?,
    val cutoffUtc: String?,
) {
    internal fun mode(personalReview: Boolean, nowMs: Long = SystemClock.elapsedRealtime()): String =
        if (requiresManual || personalReview || instantEndsAtMs?.let { nowMs >= it } == true) "manual" else "instant"
}

internal fun JSONObject.rideBookingTiming(): RideBookingTiming? {
    val manual = opt("requires_manual_confirmation") as? Boolean ?: return null
    val cutoffUtc = opt("instant_booking_ends_at") as? String
    val remainingMs = cutoffUtc?.let { boundary -> runCatching {
        val cutoff = Instant.parse(boundary).toEpochMilli()
        val serverNow = Instant.parse(getString("booking_server_at")).toEpochMilli()
        (cutoff - serverNow).coerceAtLeast(0)
    }.getOrNull() }
    return RideBookingTiming(manual, remainingMs?.let { SystemClock.elapsedRealtime() + it }, cutoffUtc)
}
