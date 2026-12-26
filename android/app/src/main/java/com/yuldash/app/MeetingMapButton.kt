package com.yuldash.app

import android.content.Intent
import android.net.Uri
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Map
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.parseBookingDetailsDto
import kotlinx.coroutines.launch

@Composable
internal fun MeetingMapButton(
    bookingId: Int,
    role: String,
    version: Int,
    kind: String,
    lat: Double,
    lng: Double,
    label: String,
    title: String,
    proposalId: String? = null,
    isCurrent: () -> Boolean = { true },
    onChanged: () -> Unit = {},
) {
    key(bookingId, role, version, kind, lat, lng, proposalId) {
        val scope = rememberCoroutineScope()
        val context = LocalContext.current
        val lifecycle = LocalLifecycleOwner.current.lifecycle
        val current by rememberUpdatedState(isCurrent)
        val changed by rememberUpdatedState(onChanged)
        val owner = remember { ApiClient.queueSessionGeneration() }
        var loading by remember { mutableStateOf(false) }
        var failed by remember { mutableStateOf(false) }
        fun canOpen() = lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED) &&
            ApiClient.isCurrentSession(owner) && current()
        AppButton(label, style = AppButtonStyle.Secondary, icon = Icons.Default.Map, loading = loading, onClick = {
            if (loading || !canOpen()) return@AppButton
            loading = true
            failed = false
            scope.launch {
                try {
                    val passportOwner = OfflineTripSnapshots.currentOwner()
                    val fresh = ApiClient.authorized(
                        "GET", "/bookings/$bookingId/details", null, owner, freshRead = true,
                    ).mapCatching { parseBookingDetailsDto(it) }.getOrNull()
                        ?.takeIf { it.bookingId == bookingId && it.role == role }
                    val observedPause = fresh?.pausedMeetingPoints.orEmpty().isNotEmpty()
                    var refresh = false
                    try {
                        if (!canOpen()) return@launch
                        val proposal = fresh?.meetingProposal
                        val samePoint = when {
                            proposalId != null -> proposal != null && proposal.proposalId == proposalId && proposal.kind == kind &&
                                !proposal.branchPaused && !proposal.clear && proposal.lat == lat && proposal.lng == lng
                            fresh == null || kind in fresh.pausedMeetingPoints -> false
                            kind == "pickup" -> fresh.meetLat == lat && fresh.meetLng == lng
                            else -> fresh.alightLat == lat && fresh.alightLng == lng
                        }
                        val visible = if (role == "driver") fresh?.status in setOf("confirmed", "onboard")
                            else fresh?.status in setOf("pending", "confirmed", "onboard")
                        if (fresh != null && visible && fresh.meetingVersion == version && samePoint) {
                            val uri = Uri.parse("geo:$lat,$lng?q=$lat,$lng(${Uri.encode(title)})")
                            runCatching { context.startActivity(Intent.createChooser(Intent(Intent.ACTION_VIEW, uri), null)) }
                        } else failed = true
                        refresh = fresh != null && (failed || observedPause)
                    } finally {
                        // A map read can confirm a pause even if the app went to the background.
                        try {
                            if (observedPause && passportOwner != null && ApiClient.isCurrentSession(owner)) {
                                OfflineTripSnapshots.privateChanged(passportOwner, bookingId, invalidateLiveReads = true)
                            }
                        } finally {
                            // Revocation can unmount this button before the durable write returns.
                            if (refresh && ApiClient.isCurrentSession(owner)) changed()
                        }
                    }
                } finally {
                    loading = false
                }
            }
        })
        if (failed) Text(
            appText("Не получилось проверить место встречи. Повтори попытку.", "Осрашыу урынын тикшереп булманы. Ҡабатлап ҡара."),
            style = CanonCaption, color = CanonRed,
        )
    }
}
