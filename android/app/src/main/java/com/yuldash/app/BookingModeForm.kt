package com.yuldash.app

import android.os.SystemClock
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.RideBookingTiming

internal enum class BookingTimingStatus { Loading, Ready, Error }

internal data class BookingTimingForm(
    val timing: RideBookingTiming?,
    val status: BookingTimingStatus,
    val refresh: () -> Unit,
)

@Composable
internal fun rememberBookingTiming(
    ride: Ride?,
    exactRetry: Boolean,
    isCurrent: () -> Boolean,
    verifyRoster: Boolean = false,
    onRosterChanged: () -> Unit = {},
): BookingTimingForm {
    val rideId = ride?.id?.toIntOrNull()
    val initial = ride?.bookingTiming
    val session = ApiClient.queueSessionGeneration()
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val expected = rideId != null && (initial != null || verifyRoster) && !exactRetry
    val current by rememberUpdatedState(isCurrent)
    val active = isCurrent()
    val rosterChanged by rememberUpdatedState(onRosterChanged)
    val visibleRoster = ride?.codriver to ride?.codriverCrewVersion
    var timing by remember(rideId, initial, session) { mutableStateOf(initial) }
    var status by remember(rideId, visibleRoster, expected, session) {
        mutableStateOf(if (expected) BookingTimingStatus.Loading else BookingTimingStatus.Ready)
    }
    var request by remember(rideId, session) { mutableIntStateOf(0) }
    LaunchedEffect(rideId, initial, visibleRoster, session, lifecycle, expected, active, request) {
        if (!expected || !active || rideId == null) return@LaunchedEffect
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            if (!current()) return@repeatOnLifecycle
            status = BookingTimingStatus.Loading
            val started = SystemClock.elapsedRealtime()
            val fresh = ApiClient.getRide(rideId, expectedGeneration = session).getOrNull()
            val roundTripMs = SystemClock.elapsedRealtime() - started
            ApiClient.runIfUnchangedSession(session) {
                if (!current()) return@runIfUnchangedSession
                val next = fresh?.bookingTiming
                if (fresh == null || (fresh.directBookingPolicyV52 && next?.valid != true) ||
                    (fresh.codriver == null) != (fresh.codriverCrewVersion == null)
                ) {
                    status = BookingTimingStatus.Error
                } else if (visibleRoster != (fresh.codriver to fresh.codriverCrewVersion)) {
                    rosterChanged()
                } else {
                    val previous = timing
                    timing = next?.copy(instantEndsAtMs = next.instantEndsAtMs?.let { end ->
                        val earlier = previous?.takeIf { it.cutoffUtc == next.cutoffUtc }?.instantEndsAtMs
                        minOf(end - roundTripMs, earlier ?: Long.MAX_VALUE)
                    })
                    status = BookingTimingStatus.Ready
                }
            }
        }
    }
    return BookingTimingForm(timing, status, refresh = { request++ })
}
