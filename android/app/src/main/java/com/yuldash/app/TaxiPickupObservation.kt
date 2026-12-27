package com.yuldash.app

import android.os.SystemClock
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import kotlinx.coroutines.delay

// UI age cap only: it says nothing about the lifetime of the fare or a driver's heartbeat.
private const val PICKUP_HINT_MAX_AGE_MS = 30_000L

internal fun taxiPriceLockRemainingMs(
    startedAtMs: Long,
    priceLockedSec: Int,
    nowMs: Long = SystemClock.elapsedRealtime(),
): Long {
    if (priceLockedSec <= 0) return Long.MAX_VALUE
    val age = nowMs - startedAtMs
    if (age < 0L) return 0L
    return (priceLockedSec * 1_000L - age).coerceAtLeast(0L)
}

@Composable
internal fun pickupObservationIsRecent(startedAtMs: Long?, resumed: Boolean): Boolean {
    var expired by remember(startedAtMs) { mutableStateOf(false) }
    val age = startedAtMs?.let { SystemClock.elapsedRealtime() - it }
    val fresh = resumed && !expired && age != null && age in 0L until PICKUP_HINT_MAX_AGE_MS
    LaunchedEffect(startedAtMs, fresh) {
        if (fresh && age != null) {
            delay(PICKUP_HINT_MAX_AGE_MS - age)
            expired = true
        }
    }
    return fresh
}
