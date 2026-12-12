package com.yuldash.app

import com.yuldash.app.data.ReturnTripPlanRequest
import com.yuldash.app.data.ReturnTripStatus
import com.yuldash.app.data.ReturnTripTiming
import com.yuldash.app.data.readReturnTripPlan
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.Instant
import java.time.LocalDate
import java.time.LocalTime

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ReturnTripPlanTest {
    private val day = LocalDate.parse("2030-05-01")

    @Test fun wireContainsTheChosenWindowAndOnlyExplicitAdditionalStops() {
        val body = ReturnTripPlanRequest(
            "Баймак", "Сибай", day, LocalTime.of(18, 15), LocalTime.of(22, 0),
            " 1-е Мукасово (Баймакский р-н) ", "", 2, true, setOf("child", "baggage"),
        ).toWire()
        assertEquals("Баймак", body.getString("from_city"))
        assertEquals("Сибай", body.getString("to_city"))
        assertEquals("2030-05-01", body.getString("date"))
        assertEquals("18:15", body.getString("earliest_time"))
        assertEquals("22:00", body.getString("deadline"))
        assertEquals("1-е Мукасово (Баймакский р-н)", body.getJSONArray("pickup_stops").getString(0))
        assertEquals(0, body.getJSONArray("dropoff_stops").length())
        assertEquals(2, body.getInt("seats"))
        assertTrue(body.getBoolean("verified_only"))
        assertEquals("baggage", body.getJSONArray("conditions").getString(0))
        assertEquals("child", body.getJSONArray("conditions").getString(1))
    }

    @Test fun deadlineUsesTheUfaCalendarAndRequiresEarlierBoarding() {
        val start = LocalTime.of(0, 5)
        val deadline = LocalTime.of(0, 30)
        assertTrue(validReturnWindow(day, start, deadline, Instant.parse("2030-04-30T19:20:00Z")))
        assertFalse(validReturnWindow(day, start, deadline, Instant.parse("2030-04-30T19:30:00Z")))
        assertFalse(validReturnWindow(day, deadline, start, Instant.parse("2030-04-30T19:20:00Z")))
    }

    @Test fun possibleRideCanKeepItsStopWithoutClaimingArrival() {
        val plan = readReturnTripPlan(reply("incomplete", true, option("unknown", arrival = null)), signedIn = false)
        assertEquals(ReturnTripStatus.Incomplete, plan.status)
        assertEquals(ReturnTripTiming.Unknown, plan.trip?.timing)
        assertNull(plan.trip?.dropoffAt)
        assertEquals("Сибай", plan.trip?.dropoffStop)
    }

    @Test fun privateBookingRequiresSignedInPassengerAndKeepsItsTimingStatus() {
        val wire = reply("confirmed", false, option("late", bookingId = 91))
        assertTrue(runCatching { readReturnTripPlan(wire, signedIn = false) }.isFailure)
        val plan = readReturnTripPlan(wire, signedIn = true)
        assertEquals(ReturnTripStatus.Confirmed, plan.status)
        assertEquals(91, plan.trip?.bookingId)
        assertEquals(ReturnTripTiming.Late, plan.trip?.timing)
    }

    @Test fun invalidWireCannotTurnMissingTimesOrAnEmptyPageIntoAConfirmedOffer() {
        assertTrue(runCatching { readReturnTripPlan(reply("available", false, option("fits", arrival = null)), false) }.isFailure)
        assertTrue(runCatching { readReturnTripPlan(reply("no_offer", true, null), false) }.isFailure)
        val empty = readReturnTripPlan(reply("no_offer", false, null), signedIn = false)
        assertEquals(ReturnTripStatus.NoOffer, empty.status)
        assertNull(empty.trip)
    }

    @Test fun rideDetailsUseTheSameChosenSegmentAndRejectFullOrChangedStops() {
        val plan = readReturnTripPlan(reply("available", false, option("fits")), signedIn = false)
        val trip = requireNotNull(plan.trip)
        val ride = Ride(
            id = "41", from = "Баймак", to = "Сибай", time = "", driver = "", car = "",
            price = 400, seats = 0, rating = 0.0, verified = false, boosted = false,
            waypoints = listOf("Ургаза"), seatsByLeg = listOf(0, 2),
            departAtIso = "2030-05-01T13:00:00Z", stopBoardingMinutes = listOf(60),
        )
        val selected = requireNotNull(matchReturnOption(ride, trip, 2))
        assertEquals("Ургаза", initialPickupStop(selected))
        assertEquals("Сибай", initialDropoffStop(selected))
        assertNull(matchReturnOption(ride, trip, 3))
        assertNull(matchReturnOption(ride.copy(waypoints = emptyList()), trip, 1))
        assertNull(matchReturnOption(ride.copy(boardingClosed = true), trip, 1))
        assertNull(matchReturnOption(ride.copy(departAtIso = "2030-05-01T15:00:00Z"), trip, 1))
    }

    private fun reply(status: String, partial: Boolean, trip: JSONObject?) = JSONObject()
        .put("status", status).put("partial", partial).put("trip", trip ?: JSONObject.NULL)

    private fun option(timing: String, bookingId: Int? = null, arrival: String? = "2030-05-01T15:30:00Z"): JSONObject =
        JSONObject()
            .put("ride_id", 41).put("booking_id", bookingId ?: JSONObject.NULL)
            .put("pickup_stop", "Ургаза").put("dropoff_stop", "Сибай")
            .put("pickup_from_start", false).put("dropoff_at_end", true)
            .put("pickup_at", "2030-05-01T14:00:00Z")
            .put("scheduled_dropoff_at", arrival ?: JSONObject.NULL).put("timing", timing)
}
