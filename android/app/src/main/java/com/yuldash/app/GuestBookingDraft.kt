package com.yuldash.app

import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.BookingChildRestraintMode
import com.yuldash.app.data.ChildRestraintCount

/** Only public choices travel through sign-in. Contacts and exact points belong to the signed-in form. */
internal data class GuestBookingDraft(
    val rideId: Int,
    val termsVersion: Long,
    val route: List<String>,
    val pickup: String?,
    val dropoff: String?,
    val seats: Int,
    val front: Boolean,
    val minor: Boolean,
    val forAnother: Boolean = false,
    val payMethod: String = "negotiate",
    val largeBaggage: Boolean = false,
    val routeDetour: Boolean = false,
    val boardingAssistance: Boolean = false,
    val baggageSeats: Int = 0,
    val childRestraintMode: BookingChildRestraintMode? = null,
    val childRestraintRequest: ChildRestraintCount? = null,
) {
    fun restore(ride: Ride): RestoredGuestBooking {
        val validSegment = segmentReady(ride, pickup, dropoff)
        val frontUnavailable = front && (!ride.frontSeatAvailable || ride.frontSeatTaken)
        val minorsUnavailable = minor && ride.noMinors
        val payMethodUnavailable = payMethod !in passengerPayChoices(ride.driverPayMethods)
        return RestoredGuestBooking(
            pickup = if (validSegment) pickup else initialPickupStop(ride),
            dropoff = if (validSegment) dropoff else initialDropoffStop(ride),
            seats = seats,
            front = front && !frontUnavailable,
            minor = minor && !minorsUnavailable,
            forAnother = forAnother,
            payMethod = if (payMethodUnavailable) "negotiate" else payMethod,
            largeBaggage = largeBaggage,
            routeDetour = routeDetour,
            boardingAssistance = boardingAssistance,
            childRestraintMode = childRestraintMode,
            childRestraintRequest = childRestraintRequest,
            baggageSeats = if (largeBaggage && !forAnother) boundedBaggageSeats(seats, baggageSeats) else 0,
            review = GuestBookingReview(
                routeChanged = !validSegment || route != routePlaces(ride),
                frontUnavailable = frontUnavailable,
                minorsUnavailable = minorsUnavailable,
                termsChanged = termsVersion != ride.termsVersion,
                payMethodUnavailable = payMethodUnavailable,
            ).takeIf { it.required },
        )
    }
}

internal data class RestoredGuestBooking(
    val pickup: String?,
    val dropoff: String?,
    val seats: Int,
    val front: Boolean,
    val minor: Boolean,
    val review: GuestBookingReview?,
    val forAnother: Boolean = false,
    val payMethod: String = "negotiate",
    val largeBaggage: Boolean = false,
    val routeDetour: Boolean = false,
    val boardingAssistance: Boolean = false,
    val baggageSeats: Int = 0,
    val childRestraintMode: BookingChildRestraintMode? = null,
    val childRestraintRequest: ChildRestraintCount? = null,
)

internal data class GuestBookingReview(
    val routeChanged: Boolean,
    val frontUnavailable: Boolean,
    val minorsUnavailable: Boolean,
    val termsChanged: Boolean,
    val payMethodUnavailable: Boolean = false,
) {
    val required: Boolean get() = routeChanged || frontUnavailable || minorsUnavailable || termsChanged || payMethodUnavailable
}

internal data class GuestBookingLogin(val draft: GuestBookingDraft, val generation: Long, val revision: Long)
internal data class PendingGuestBooking(
    val draft: GuestBookingDraft,
    val generation: Long,
    val destination: YuldashViewModel.PendingPublicRideNavigation,
)
internal data class FailedGuestBooking(
    val draft: GuestBookingDraft,
    val generation: Long,
    val revision: Long,
    val screen: Screen,
)
internal data class OpenGuestBooking(
    val rideId: Int,
    val generation: Long,
    val revision: Long,
    val choices: RestoredGuestBooking,
)

internal fun withGuestBookingRide(
    ride: Ride?,
    generation: Long,
    isCurrent: () -> Boolean,
    action: (Ride, Int) -> Unit,
) {
    ride ?: return
    val rideId = ride.id.toIntOrNull()?.takeIf { it > 0 } ?: return
    ApiClient.runIfUnchangedSession(generation) {
        if (isCurrent() && !ApiClient.isLoggedIn()) action(ride, rideId)
    }
}

internal fun YuldashViewModel.openGuestBookingLogin(draft: GuestBookingDraft, generation: Long, beforeOpen: () -> Unit) {
    navigateLocally {
        beforeOpen()
        guestBookingLogin.value = GuestBookingLogin(draft, generation, privateNavigationRevision)
        screen.value = Screen.Login
    }
}
