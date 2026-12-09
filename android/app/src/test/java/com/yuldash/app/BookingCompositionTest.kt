package com.yuldash.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class BookingCompositionTest {
    private val ride = Ride(
        id = "73", from = "Кусеево", to = "Сибай", time = "", driver = "", car = "",
        price = 510, seats = 3, rating = 0.0, verified = true, boosted = false,
        travelerCountAvailable = true,
    )
    private val draft = GuestBookingDraft(
        73, ride.termsVersion, routePlaces(ride), ride.from, ride.to, 2,
        front = false, minor = false, largeBaggage = true, baggageSeats = 1,
    )

    @Test fun guestKeepsBaggageChoiceWhenItCannotYetBeSubmitted() {
        val restored = draft.restore(ride.copy(travelerCountAvailable = false))
        assertEquals(2, restored.seats)
        assertEquals(1, restored.baggageSeats)
        assertTrue(restored.largeBaggage)
    }

    @Test fun guestDropsUnusedChoiceFromLegacyAndForAnotherFlows() {
        assertEquals(0, draft.copy(baggageSeats = 0).restore(ride).baggageSeats)
        assertEquals(0, draft.copy(forAnother = true).restore(ride).baggageSeats)
        assertEquals(0, draft.copy(largeBaggage = false).restore(ride).baggageSeats)
        assertFalse(ride.copy(travelerCountAvailable = false).travelerCountAvailable)
        assertEquals(0, boundedBaggageSeats(1, 1))
        assertEquals(2, boundedBaggageSeats(3, 8))
    }
}
