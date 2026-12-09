package com.yuldash.app

import com.yuldash.app.data.BoardingUndoTerms
import com.yuldash.app.data.BookingDetailsDto
import com.yuldash.app.data.MeetingProposalDto
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotSame
import org.junit.Assert.assertNull
import org.junit.Test

class PassengerDetourPickerScopeTest {
    private val confirmed = BookingDetailsDto(
        bookingId = 42, rideId = 8, role = "passenger", status = "confirmed", contactUnlocked = true,
        fromCity = "Кусеево", toCity = "Сибай", departAt = "2026-12-09T10:00:00Z", seats = 1, price = 300,
        driverName = "", driverVerified = false, driverPhone = "", driverCar = "", pickup = "",
        pickupLat = null, pickupLng = null, fromLat = null, fromLng = null, toLat = null, toLng = null,
        pickupStop = "Школа", meetingVersion = 5, routeDetour = true,
    )
    private val proposal = MeetingProposalDto("proposal-a", "pickup", "", null, null, "", 7, false, "Школа")

    @Test fun repeatedDetailsKeepsTheOpenEditorScope() {
        val polled = confirmed.copy(driverCar = "Синтетическая машина", driverVerified = true)
        assertNotSame(confirmed, polled)
        assertEquals(confirmed.detourEditorScope(2), polled.detourEditorScope(2))
    }

    @Test fun changingTermsOrAuthorityResetsTheScope() {
        val initial = confirmed.detourEditorScope(2)
        assertNotEquals(initial, confirmed.detourEditorScope(3))
        listOf(
            confirmed.copy(meetingVersion = 6),
            confirmed.copy(status = "onboard", boardingUndo = BoardingUndoTerms(onboardAt = "2026-12-09T10:00:00Z")),
            confirmed.copy(pickupStop = "Почта"),
            confirmed.copy(meetingProposal = proposal),
            confirmed.copy(contactUnlocked = false),
        ).forEach { assertNotEquals(initial, it.detourEditorScope(2)) }
        val pending = confirmed.copy(meetingProposal = proposal).detourEditorScope(2)
        assertNotEquals(pending, confirmed.copy(meetingProposal = proposal.copy(proposalId = "proposal-b")).detourEditorScope(2))
        assertNotEquals(pending, confirmed.copy(meetingProposal = proposal.copy(detourFallback = "Почта")).detourEditorScope(2))
    }

    @Test fun passengerConsentAndLiveStatusAreRequired() {
        listOf(
            confirmed.copy(role = "driver"),
            confirmed.copy(status = "cancelled"),
            confirmed.copy(routeDetour = false),
        ).forEach { assertNull(it.detourEditorScope(2)) }
    }
}
