package com.yuldash.app.data

import com.yuldash.app.BookingRecoveryState
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class BookingCompositionCommandTest {
    private lateinit var server: MockWebServer
    private val route = listOf("Кусеево", "Сибай")

    @Before fun setUp() {
        ApiClient.resetForTest()
        server = MockWebServer().apply { start() }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 2000
        startBookingCommandSession(server)
    }

    @After fun tearDown() {
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    private fun request() = checkNotNull(server.takeRequest(3, TimeUnit.SECONDS))
    private fun generation() = ApiClient.queueSessionGeneration()
    private suspend fun slots() = BookingCommandApi.savedBookingCommands(generation()).getOrThrow()

    @Test fun retryPreservesTheModeSeenBeforeTheBoundary() {
        val timing = RideBookingTiming(requiresManual = false, instantEndsAtMs = 1_000L, cutoffUtc = "2030-04-10T17:00:00Z")
        assertEquals("instant", timing.mode(personalReview = false, nowMs = 999L))
        assertEquals("manual", timing.mode(personalReview = false, nowMs = 1_000L))

        for (originalMode in listOf("instant", null)) {
            val original = JSONObject().put("ride_id", 73).put("expected_booking_mode", originalMode)
            val refreshed = JSONObject().put("ride_id", 73).put("expected_booking_mode", "manual")
            val first = bookingCommandSnapshot(73, original, null)
            val replay = bookingCommandSnapshot(73, refreshed, CommandIntent.BookingTerms(null, expectedMode = originalMode))
            assertEquals(first.payloadHash, replay.payloadHash)
            assertEquals(first.wireBody, replay.wireBody)
        }
    }


    @Test fun unsupportedCompositionNeverSendsAnOrdinaryBooking() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"traveler_name":true}"""))
        val error = ApiClient.bookWithStatus(73, 2, largeBaggage = true, baggageSeats = 1)
            .exceptionOrNull() as CommandIntent.Failure
        assertEquals(BOOKING_COMPOSITION_UNAVAILABLE, error.rejectionCode)
        assertEquals("/me", request().path)
        assertEquals("/bookings/capabilities", request().path)
        assertTrue(slots().isEmpty())
        assertEquals(2, server.requestCount)

        server.enqueue(bookingCommandResponse(73))
        assertTrue(ApiClient.bookWithStatus(73, 2, largeBaggage = true).isSuccess)
        val legacy = request()
        assertEquals("/bookings/commands/v1", legacy.path)
        val body = JSONObject(legacy.body.readUtf8())
        assertFalse(body.has("traveler_count"))
        assertFalse(body.has("baggage_seats"))
    }

    @Test fun restoredPublicCompositionReplaysItsExactBodyWithoutConsultingFlagsAgain() = runBlocking {
        val route = listOf("1-е Туркменево (Баймакский р-н)", "Сибай")
        server.enqueue(MockResponse().setBody("""{"traveler_count":true}"""))
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        val failure = ApiClient.bookWithStatus(73, 2, pickupStop = route.first(), dropoffStop = route.last(),
            expectedPrice = 510, expectedTermsVersion = 7, largeBaggage = true, baggageSeats = 1,
            publishedRoute = route, expectedBookingMode = "manual", expectedCodriverVersion = 7L)
            .exceptionOrNull() as CommandIntent.Failure
        assertEquals(CommandIntent.Problem.Unknown, failure.problem)
        assertEquals("/me", request().path)
        assertEquals("/bookings/capabilities", request().path)
        val sent = request()
        assertEquals(BOOKING_COMPOSITION_PATH, sent.path)
        val wire = sent.body.readUtf8()
        assertEquals(1, JSONObject(wire).getInt("traveler_count"))
        assertEquals(1, JSONObject(wire).getInt("baggage_seats"))
        assertEquals(7L, JSONObject(wire).getLong("expected_codriver_version"))
        assertEquals("manual", JSONObject(wire).getString("expected_booking_mode"))
        val stored = slots().single()
        assertEquals(wire, restorePublicCompositionWire(stored))
        assertNull(restorePublicCompositionWire(stored.copy(hash = "0".repeat(64))))
        assertNull(restorePublicCompositionWire(stored, stored.createdAt + 24 * 60 * 60 * 1000L))

        startBookingCommandSession(server)
        val restored = slots().single()
        assertEquals("/me", request().path)
        val state = BookingRecoveryState(generation()).apply { restore(restored) }
        val prepared = checkNotNull(state.preparedRetry)
        assertEquals(wire, prepared.wireBody)
        assertTrue(state.canSubmit)
        server.enqueue(bookingCommandResponse(73))
        assertTrue(BookingCommandApi.repeatPrepared(73, prepared.wireBody, generation(), prepared.key).isSuccess)
        val repeated = request()
        assertEquals(BOOKING_COMPOSITION_PATH, repeated.path)
        assertEquals(sent.getHeader("Idempotency-Key"), repeated.getHeader("Idempotency-Key"))
        assertEquals(wire, repeated.body.readUtf8())
        assertNull(slots().single().bookingTerms?.publicCompositionWire)
    }

    @Test fun assistedCompositionUsesItsOwnEndpointAndStoresNoPrivateBody() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"boarding_assistance":true,"traveler_count":true}"""))
        server.enqueue(MockResponse().setResponseCode(404))
        val failure = ApiClient.bookWithStatus(73, 2, boardingAssistance = true,
            minorPassenger = true, guardianName = "Контакт", guardianPhone = "+12025550132",
            pickupStop = route.first(), dropoffStop = route.last(), baggageSeats = 0,
            publishedRoute = route).exceptionOrNull() as CommandIntent.Failure
        assertEquals(CommandIntent.Problem.Unknown, failure.problem)
        assertEquals("/me", request().path)
        assertEquals("/bookings/capabilities", request().path)
        val sent = request()
        assertEquals(ASSISTED_BOOKING_COMPOSITION_PATH, sent.path)
        assertEquals(0, JSONObject(sent.body.readUtf8()).getInt("baggage_seats"))
        val stored = slots().single()
        assertNull(stored.bookingTerms?.publicCompositionWire)
        assertTrue(stored.bookingTerms?.hasComposition == true)
        assertTrue(stored.bookingTerms?.boardingAssistance == true)
        val state = BookingRecoveryState(generation()).apply { restore(stored) }
        assertNull(state.preparedRetry)
        assertTrue(state.needsOriginalBody)
        assertFalse(state.canSubmit)
        assertEquals(3, server.requestCount)
    }

    @Test fun storedCompositionNeedsRealRouteOrderAndExactPublicFields() {
        val public = JSONObject("""{"ride_id":73,"seats":2,"traveler_count":1,"baggage_seats":1,"large_baggage":true,"pickup_stop":"Кусеево","dropoff_stop":"Сибай"}""")
        val wire = public.toString()
        assertEquals(wire, keepPublicCompositionWire(73, wire, route))
        assertNull(keepPublicCompositionWire(73, wire, route.asReversed()))
        assertNull(keepPublicCompositionWire(74, wire, route))
        val address = "Полевой переулок 12"
        val addressWire = JSONObject(wire).put("pickup_stop", address).toString()
        assertNull(keepPublicCompositionWire(73, addressWire, listOf(address, route.last())))
        assertNull(keepPublicCompositionWire(73, public.put("meeting", JSONObject()).toString(), route))
        assertNull(keepPublicCompositionWire(73, JSONObject(wire).put("expected_codriver_version", "7").toString(), route))
        assertNull(keepPublicCompositionWire(73, JSONObject(wire).put("expected_codriver_version", JSONObject.NULL).toString(), route))
        assertNull(keepPublicCompositionWire(73, JSONObject(wire).put("phone", "+12025550132").toString(), route))
    }

    @Test fun ownBookingWithChildRestraintRestoresVersionAndCompositionFromPublicWire() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"child_restraint":true,"traveler_count":true}"""))
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        val failure = ApiClient.bookWithStatus(73, 2, pickupStop = route.first(), dropoffStop = route.last(),
            expectedTermsVersion = 0, baggageSeats = 0, publishedRoute = route, childRestraintMode = BookingChildRestraintMode.NotNeeded,
        ).exceptionOrNull() as CommandIntent.Failure
        assertEquals(CommandIntent.Problem.Unknown, failure.problem)
        assertEquals("/me", request().path)
        assertEquals("/bookings/capabilities", request().path)
        val first = request()
        val wire = first.body.readUtf8()
        assertEquals(BOOKING_CHILD_RESTRAINT_PATH, first.path)
        assertEquals("not_needed", JSONObject(wire).getString("child_restraint_mode"))
        assertEquals(0L, JSONObject(wire).getLong("expected_terms_version"))
        assertEquals(2 to 0, bookingCompositionCounts(JSONObject(wire), 2))

        startBookingCommandSession(server)
        val saved = slots().single()
        assertEquals("/me", request().path)
        val state = BookingRecoveryState(generation()).apply { restore(saved) }
        val original = checkNotNull(state.preparedRetry)
        assertTrue(state.canSubmit)
        assertEquals(wire, original.wireBody)
        server.enqueue(bookingCommandResponse(73))
        assertTrue(BookingCommandApi.repeatPrepared(73, original.wireBody, generation(), original.key).isSuccess)
        val repeated = request()
        assertEquals(BOOKING_CHILD_RESTRAINT_PATH, repeated.path)
        assertEquals(first.getHeader("Idempotency-Key"), repeated.getHeader("Idempotency-Key"))
        assertEquals(wire, repeated.body.readUtf8())
        assertNull(slots().single().bookingTerms?.publicCompositionWire)
    }

    @Test fun driverStockCapabilityIsRequiredBeforeAnyBookingMutation() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"child_restraint":true}"""))
        val failure = ApiClient.bookWithStatus(73, 2, expectedTermsVersion = 1,
            childRestraintMode = BookingChildRestraintMode.Driver, childRestraintRequest = ChildRestraintCount(0, 1),
        ).exceptionOrNull() as CommandIntent.Failure
        assertEquals(BOOKING_CHILD_RESTRAINT_UNAVAILABLE, failure.rejectionCode)
        assertEquals("/me", request().path)
        assertEquals("/bookings/capabilities", request().path)
        assertTrue(slots().isEmpty())
        assertEquals(2, server.requestCount)
    }

    @Test fun driverRequestReplaysIdenticalCountsVersionAndKeyAfterRestart() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"child_restraint":true,"driver_child_restraint":true,"traveler_count":true}"""))
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        val count = ChildRestraintCount(1, 1)
        val failure = ApiClient.bookWithStatus(73, 2, pickupStop = route.first(), dropoffStop = route.last(),
            expectedTermsVersion = 34, baggageSeats = 0, publishedRoute = route, childRestraintMode = BookingChildRestraintMode.Driver,
            childRestraintRequest = count,
        ).exceptionOrNull() as CommandIntent.Failure
        assertEquals(CommandIntent.Problem.Unknown, failure.problem)
        assertEquals("/me", request().path)
        assertEquals("/bookings/capabilities", request().path)
        val first = request()
        val wire = first.body.readUtf8()
        assertEquals(BOOKING_CHILD_RESTRAINT_PATH, first.path)
        assertEquals(count, readChildRestraintCount(JSONObject(wire).getJSONObject("child_restraint_request")))
        assertEquals(34L, JSONObject(wire).getLong("expected_terms_version"))

        startBookingCommandSession(server)
        val saved = slots().single()
        assertEquals("/me", request().path)
        assertEquals(wire, restorePublicCompositionWire(saved))
        val changed = JSONObject(wire).put("child_restraint_request", ChildRestraintCount(2, 0).toJson())
        assertNull(restorePublicCompositionWire(saved.copy(bookingTerms = saved.bookingTerms?.copy(publicCompositionWire = changed.toString()))))
        val beforeRetry = server.requestCount
        assertTrue(BookingCommandApi.repeatPrepared(73, changed.toString(), generation(), saved.key).isFailure)
        assertEquals(beforeRetry, server.requestCount)
        server.enqueue(bookingCommandResponse(73))
        assertTrue(BookingCommandApi.repeatPrepared(73, wire, generation(), saved.key).isSuccess)
        val repeated = request()
        assertEquals(first.path, repeated.path)
        assertEquals(first.getHeader("Idempotency-Key"), repeated.getHeader("Idempotency-Key"))
        assertEquals(wire, repeated.body.readUtf8())
    }

    @Test fun driverRequestCountsAreAllowedOnlyWithinTheDeclaredTravelers() {
        val body = JSONObject("""{"ride_id":73,"seats":3,"child_restraint_mode":"driver","expected_terms_version":1}""")
        val mode = BookingChildRestraintMode.Driver
        assertFalse(validChildRestraintRequest(body, mode))
        body.put("child_restraint_request", ChildRestraintCount(1, 1).toJson())
        assertFalse(validChildRestraintRequest(body, mode))
        body.put("traveler_count", 2).put("baggage_seats", 1)
        assertTrue(validChildRestraintRequest(body, mode))
        assertFalse(validChildRestraintRequest(body, BookingChildRestraintMode.Own))
        assertFalse(validChildRestraintRequest(body.put("traveler_name", "Айгөл"), mode))
        body.remove("traveler_count")
        body.remove("baggage_seats")
        body.put("child_restraint_request", ChildRestraintCount(0, 1).toJson())
        assertTrue(validChildRestraintRequest(body, mode))
        body.put("child_restraint_request", JSONObject("""{"seats":0,"boosters":1,"note":"personal"}"""))
        assertFalse(validChildRestraintRequest(body, mode))
    }

    @Test fun driverEquipmentIsPrivateAndOnlyTheDriverReceivesThePendingTermsVersion() {
        val stock = ChildRestraintCount(1, 2)
        val published = JSONObject().put("child_restraint_stock", stock.toJson())
        assertEquals(stock, published.toRideDto().childRestraintStock)
        val request = ChildRestraintCount(0, 1)
        val payload = JSONObject("""{"status":"pending","role":"passenger","child_restraint_mode":"driver",
            "child_restraint_confirmed":false,"child_restraint_terms_version":8}""")
            .put("child_restraint_request", request.toJson())
        assertEquals(DriverChildRestraint(request, false, null), parseBookingDetailsDto(payload).driverChildRestraint)
        assertEquals(DriverChildRestraint(request, false, 8), parseDriverBookingDto(payload).driverChildRestraint)
        assertNull(parseBookingDetailsDto(payload.put("role", "viewer")).driverChildRestraint)
        payload.put("status", "confirmed").put("child_restraint_confirmed", true).put("role", "passenger")
        assertEquals(DriverChildRestraint(request, true, null), parseBookingDetailsDto(payload).driverChildRestraint)
        assertNull(parseBookingDetailsDto(payload.put("status", "cancelled")).driverChildRestraint)
    }

    @Test fun childRestraintWithoutCompositionKeepsOnlyAllowlistedPublicWire() {
        val body = JSONObject("""{"ride_id":73,"seats":2,"child_restraint_mode":"own","expected_terms_version":0}""")
            .put("pickup_stop", route.first()).put("dropoff_stop", route.last())
        val wire = body.toString()
        assertEquals(wire, keepPublicCompositionWire(73, wire, route))
        assertNull(keepPublicCompositionWire(73, JSONObject(wire).put("traveler_name", "Айгөл").toString(), route))
        assertNull(keepPublicCompositionWire(73, JSONObject(wire).put("meeting", JSONObject()).toString(), route))
        assertNull(keepPublicCompositionWire(73, JSONObject(wire).put("expected_terms_version", JSONObject.NULL).toString(), route))
    }

    @Test fun understandsOnlyActiveParticipantChildRestraintDeclarations() {
        val payload = JSONObject("""{"status":"confirmed","role":"passenger","child_restraint_mode":"own"}""")
        assertEquals(BookingChildRestraintMode.Own, parseBookingDetailsDto(payload).childRestraintMode)
        assertEquals(BookingChildRestraintMode.Own, parseDriverBookingDto(payload).childRestraintMode)
        assertNull(parseBookingDetailsDto(payload.put("role", "viewer")).childRestraintMode)
        assertNull(parseBookingDetailsDto(payload.put("role", "driver").put("child_restraint_mode", "unknown")).childRestraintMode)
        payload.put("status", "cancelled").put("child_restraint_mode", "own")
        assertNull(parseBookingDetailsDto(payload).childRestraintMode)
        assertNull(parseDriverBookingDto(payload).childRestraintMode)
    }

    @Test fun participantReadAcceptsOnlyConsistentIntegersAndLegacyStaysUnknown() {
        val json = JSONObject("""{"seats":2}""")
        assertNull(parseBookingDetailsDto(json).travelerCount)
        assertNull(parseBookingDetailsDto(json).baggageSeats)
        json.put("traveler_count", 1).put("baggage_seats", 1)
        assertEquals(1, parseBookingDetailsDto(json).travelerCount)
        assertEquals(1, parseBookingDetailsDto(json).baggageSeats)
        assertNull(parseBookingDetailsDto(json.put("traveler_count", "1")).travelerCount)
        assertNull(parseBookingDetailsDto(json.put("traveler_count", 2)).baggageSeats)
    }
}
