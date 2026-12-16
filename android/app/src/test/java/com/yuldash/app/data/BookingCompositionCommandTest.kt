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
