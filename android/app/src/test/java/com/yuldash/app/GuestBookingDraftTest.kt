package com.yuldash.app

import com.yuldash.app.data.BookingChildRestraintMode
import com.yuldash.app.data.ChildRestraintCount
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class GuestBookingDraftTest {
    private val ride = Ride(
        id = "1", from = "Уфа", to = "Мелеуз", time = "", driver = "", car = "",
        price = 400, seats = 3, rating = 5.0, verified = true, boosted = false,
        waypoints = listOf("Стерлитамак", "Салават"), frontSeatAvailable = true,
        termsVersion = 3,
    )
    private val draft = GuestBookingDraft(
        1, 3, routePlaces(ride), "Стерлитамак", "Салават", 2, front = true, minor = true,
    )

    @Test fun keepsPublicChoicesWhenRideIsUnchanged() {
        val restored = draft.restore(ride)
        assertEquals("Стерлитамак", restored.pickup)
        assertEquals("Салават", restored.dropoff)
        assertEquals(2, restored.seats)
        assertTrue(restored.front)
        assertTrue(restored.minor)
        assertNull(restored.review)
    }

    @Test fun warnsBeforeUsingChangedRouteEvenIfBothSelectedStopsRemain() {
        val fresh = ride.copy(waypoints = listOf("Стерлитамак", "Ишимбай", "Салават"))
        val restored = draft.restore(fresh)
        assertEquals("Стерлитамак", restored.pickup)
        assertEquals("Салават", restored.dropoff)
        assertTrue(restored.review?.routeChanged == true)
    }

    @Test fun restoresTravelerChoiceForTheLoginReturn() {
        assertTrue(draft.copy(forAnother = true).restore(ride).forAnother)
        assertFalse(draft.restore(ride).forAnother)
    }

    @Test fun keepsBoardingAssistanceSelectedIfAvailabilityChangesDuringLogin() {
        val restored = draft.copy(boardingAssistance = true).restore(ride.copy(boardingAssistanceAvailable = false))
        assertTrue(restored.boardingAssistance)
    }

    @Test fun keepsChildRestraintChoiceForAnotherWhenTermsChange() {
        val restored = draft.copy(forAnother = true, childRestraintMode = BookingChildRestraintMode.Own)
            .restore(ride.copy(termsVersion = 4))
        assertTrue(restored.forAnother)
        assertEquals(BookingChildRestraintMode.Own, restored.childRestraintMode)
        assertTrue(restored.review?.termsChanged == true)
        assertNull(draft.restore(ride).childRestraintMode)
    }

    @Test fun requiresAnExplicitChoiceAndNeverDropsItWhenCapabilityDisappears() {
        assertFalse(childRestraintReady(null, null))
        assertFalse(childRestraintReady(true, null))
        assertTrue(childRestraintReady(false, null))
        for (mode in listOf(BookingChildRestraintMode.NotNeeded, BookingChildRestraintMode.Own)) {
            assertTrue(childRestraintReady(true, mode))
            assertFalse(childRestraintReady(false, mode))
            assertFalse(childRestraintReady(null, mode))
        }
    }

    @Test fun keepsRequestedDevicesAcrossLoginAndUsesCurrentStockAndTravelerLimits() {
        val devices = ChildRestraintCount(1, 1)
        val fresh = ride.copy(termsVersion = 4, childRestraintStock = devices, travelerCountAvailable = true)
        val restored = draft.copy(childRestraintMode = BookingChildRestraintMode.Driver, childRestraintRequest = devices).restore(fresh)
        assertEquals(devices, restored.childRestraintRequest)
        assertEquals(BookingChildRestraintMode.Driver, restored.childRestraintMode)
        assertTrue(restored.review?.termsChanged == true)
        val mode = restored.childRestraintMode
        val request = restored.childRestraintRequest
        assertTrue(childRestraintReady(true, mode, request, fresh.childRestraintStock, restraintTravelerLimit(fresh, 2, 0, false)))
        assertFalse(childRestraintReady(true, mode, request, ChildRestraintCount(2, 0), 2))
        assertFalse(childRestraintReady(true, mode, request, null, 2))
        assertFalse(childRestraintReady(false, mode, request, devices, 2))
        assertFalse(childRestraintReady(true, mode, request, devices, restraintTravelerLimit(fresh, 2, 0, true)))
        assertFalse(childRestraintReady(true, mode, request, devices, restraintTravelerLimit(fresh, 2, 1, false)))
        assertEquals(1, restraintTravelerLimit(fresh.copy(travelerCountAvailable = false), 2, 0, false))
    }

    @Test fun asksForReviewOfRemovedStopsAndNewRestrictions() {
        val fresh = ride.copy(waypoints = emptyList(), frontSeatAvailable = false, noMinors = true, termsVersion = 4)
        val restored = draft.restore(fresh)
        assertEquals("Уфа", restored.pickup)
        assertEquals("Мелеуз", restored.dropoff)
        assertFalse(restored.front)
        assertFalse(restored.minor)
        assertEquals(GuestBookingReview(true, true, true, true), restored.review)
    }

    @Test fun recognizesFrontSeatOccupiedAndKeepsSeatCountForExplicitReduction() {
        val restored = draft.restore(ride.copy(frontSeatTaken = true, seats = 1))
        assertFalse(restored.front)
        assertEquals(2, restored.seats)
        assertNotNull(restored.review)
        assertTrue(restored.review?.frontUnavailable == true)
    }

    @Test fun separateBookingCommandsDoNotDropRequestedRestraints() {
        val selection = ChildRestraintSelection(
            mode = null, count = ChildRestraintCount(0, 0), mixed = true,
            available = true, checkFailed = false, stock = ChildRestraintCount(1, 1),
            select = {}, selectMixed = {}, changeCount = {}, checkAgain = {},
        )
        assertFalse(selection.ready(travelers = 2))
        assertFalse(selection.canBookWithoutRestraint)
        val own = selection.copy(mode = BookingChildRestraintMode.Own, mixed = false)
        assertTrue(own.ready(travelers = 2))
        assertFalse(own.ready(travelers = 2, baggageFare = true))
        assertFalse(own.canBookWithoutRestraint)
        val driver = own.copy(mode = BookingChildRestraintMode.Driver, count = ChildRestraintCount(1, 0))
        assertTrue(driver.ready(travelers = 2))
        assertFalse(driver.canBookWithoutRestraint)
        assertFalse(own.copy(mode = null).canBookWithoutRestraint)
        val noRestraint = own.copy(mode = BookingChildRestraintMode.NotNeeded)
        assertTrue(noRestraint.ready(travelers = 2, baggageFare = true))
        assertTrue(noRestraint.canBookWithoutRestraint)
        assertFalse(noRestraint.copy(available = null).canBookWithoutRestraint)
        assertTrue(noRestraint.copy(available = false, mode = null).canBookWithoutRestraint)
    }

}
