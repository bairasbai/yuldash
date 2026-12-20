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
