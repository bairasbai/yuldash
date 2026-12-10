package com.yuldash.app.data

import android.os.SystemClock
import java.time.Instant
import org.json.JSONObject

data class RideBookingTiming(
    val requiresManual: Boolean,
    val instantEndsAtMs: Long?,
    val cutoffUtc: String?,
    val valid: Boolean = true,
) {
    internal fun mode(personalReview: Boolean, nowMs: Long = SystemClock.elapsedRealtime()): String =
        if (requiresManual || personalReview || instantEndsAtMs?.let { nowMs >= it } == true) "manual" else "instant"
}

internal fun JSONObject.rideBookingTiming(): RideBookingTiming? {
    val manual = opt("requires_manual_confirmation") as? Boolean ?: return null
    val cutoffUtc = opt("instant_booking_ends_at") as? String
    val cutoff = cutoffUtc?.let { runCatching { Instant.parse(it).toEpochMilli() }.getOrNull() }
    val serverNow = runCatching { Instant.parse(getString("booking_server_at")).toEpochMilli() }.getOrNull()
    val valid = manual || (serverNow != null && (isNull("instant_booking_ends_at") || cutoff != null))
    val end = if (cutoff != null && serverNow != null) {
        SystemClock.elapsedRealtime() + (cutoff - serverNow).coerceAtLeast(0)
    } else null
    return RideBookingTiming(manual, end, cutoffUtc, valid)
}
