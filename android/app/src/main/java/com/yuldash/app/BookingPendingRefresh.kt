package com.yuldash.app

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberUpdatedState
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.BookingDetailsDto
import com.yuldash.app.data.OfflineTripSnapshotHooks
import kotlinx.coroutines.delay

internal fun BookingDetailsDto?.hasMeetingToRefresh(): Boolean {
    val details = this ?: return false
    return details.status in CONTACT_STATUSES &&
        (details.routeDetour || details.meetingVersion > 0 || details.meetLat != null || details.alightLat != null ||
            details.meetLandmarkId != null || details.alightLandmarkId != null ||
            details.meetingProposal != null || details.pausedMeetingPoints.isNotEmpty())
}

/** Pending status and agreed points stay fresh while the booking is visible. */
@Composable
internal fun BookingPendingRefresh(
    bookingId: Int?, enabled: Boolean, pending: Boolean, details: BookingDetailsDto?, session: Long,
    onDetails: suspend (BookingDetailsDto) -> Unit, onChanged: () -> Unit,
) {
    val lifecycleOwner = LocalLifecycleOwner.current
    val latestDetailsValue by rememberUpdatedState(details)
    val latestChanged by rememberUpdatedState(onChanged)
    val latestDetails by rememberUpdatedState(onDetails)
    LaunchedEffect(bookingId, enabled, pending, lifecycleOwner, session) {
        val id = bookingId?.takeIf { enabled } ?: return@LaunchedEffect
        lifecycleOwner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (session == ApiClient.queueSessionGeneration()) {
                delay(PENDING_BOOKING_REFRESH_MS)
                if (session != ApiClient.queueSessionGeneration()) return@repeatOnLifecycle
                val previous = latestDetailsValue
                // Unchanged polling results must not revoke a valid offline passport.
                val changed: (BookingDetailsDto) -> Boolean = { fresh ->
                    pending || previous == null || fresh.status != previous.status ||
                        fresh.contactUnlocked != previous.contactUnlocked || fresh.meetingVersion != previous.meetingVersion ||
                        fresh.meetingProposal != previous.meetingProposal || fresh.pausedMeetingPoints != previous.pausedMeetingPoints
                }
                val fresh = OfflineTripSnapshotHooks.details(id, session, shouldObserve = changed)
                    .getOrNull()?.takeIf(changed) ?: continue
                if (session != ApiClient.queueSessionGeneration()) return@repeatOnLifecycle
                if (fresh.status != previous?.status) latestChanged() else latestDetails(fresh)
            }
        }
    }
}
