package com.yuldash.app

import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import com.yuldash.app.data.BookingDetailsDto
import com.yuldash.app.data.JointCapActor
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.ShortfallJunctionTerms

internal class ActiveTripDetourUi(
    val passengerCard: (@Composable () -> Unit)?,
    val driverCard: @Composable () -> Unit,
)

@Composable
internal fun ActiveTripDriverDetourNotices(details: BookingDetailsDto?) {
    val driver = details?.takeIf { it.role == "driver" } ?: return
    driver.pausedMeetingPoints.forEach { SeasonalDetourNotice(it) }
    driver.meetingProposal?.takeIf { it.branchPaused && it.kind !in driver.pausedMeetingPoints }
        ?.let { SeasonalDetourNotice(it.kind) }
}

/** Keep both role-bound actions attached to the trip screen instead of the lazy row. */
@Composable
internal fun rememberActiveTripDetourUi(
    bookingId: Int?,
    owner: Long,
    currentDetails: () -> BookingDetailsDto?,
    isCurrentParent: () -> Boolean,
    onOpenIncident: ((Int) -> Unit)?,
    onShortfallCancel: (() -> Unit)?,
    onShortfallJunction: ((ShortfallJunctionTerms) -> Unit)?,
    rideHasDeparted: Boolean,
    onChanged: () -> Unit,
): ActiveTripDetourUi? {
    if (bookingId == null) return null
    val passenger = rememberPassengerDetourUi(bookingId, owner, currentDetails, isCurrentParent,
        onOpenIncident, onShortfallCancel, onShortfallJunction, showFixedContributions = !rideHasDeparted,
        onChanged = onChanged)
    val revision by OfflineTripSnapshots.version.collectAsState()
    fun currentDriverDetails() = currentDetails()?.takeIf {
        isCurrentParent() && it.role == "driver" && it.status in CONTACT_STATUSES
    }
    val driver = revision.let { currentDriverDetails() }
    val driverCard = rememberJointDetourCapCard(
        bookingId, owner, JointCapActor.Driver, authorized = driver != null,
        revision = driver?.meetingVersion,
        showFixedContributions = !rideHasDeparted && driver?.status == "confirmed" && driver.boardingUndo.onboardAt == null,
        isCurrent = { currentDriverDetails() != null },
    )
    return ActiveTripDetourUi(passenger?.card, driverCard)
}
