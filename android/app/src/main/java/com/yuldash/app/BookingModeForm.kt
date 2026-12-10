package com.yuldash.app

import android.os.SystemClock
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.RideBookingTiming

@Composable
internal fun rememberBookingTiming(ride: Ride?): RideBookingTiming? {
    val rideId = ride?.id?.toIntOrNull()
    val initial = ride?.bookingTiming
    val session = ApiClient.queueSessionGeneration()
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var timing by remember(rideId, initial, session) { mutableStateOf(initial) }
    LaunchedEffect(rideId, initial, session, lifecycle) {
        if (rideId != null && initial != null) lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            val started = SystemClock.elapsedRealtime()
            ApiClient.getRide(rideId, expectedGeneration = session).onSuccess { fresh ->
                val roundTripMs = SystemClock.elapsedRealtime() - started
                ApiClient.runIfUnchangedSession(session) {
                    val previous = timing
                    val next = fresh.bookingTiming
                    timing = next?.copy(instantEndsAtMs = next.instantEndsAtMs?.let { end ->
                        val earlier = previous?.takeIf { it.cutoffUtc == next.cutoffUtc }?.instantEndsAtMs
                        minOf(end - roundTripMs, earlier ?: Long.MAX_VALUE)
                    })
                }
            }
        }
    }
    return timing
}
