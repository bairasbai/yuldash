package com.yuldash.app.data

import java.util.concurrent.TimeUnit
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class PassengerTripStatusApiTest {
    private lateinit var server: MockWebServer

    @Before fun setup() {
        ApiClient.resetForTest()
        server = MockWebServer()
        server.start()
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 2_000
        startBookingCommandSession(server)
    }

    @After fun cleanup() {
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    private fun request() = checkNotNull(server.takeRequest(3, TimeUnit.SECONDS))
    private fun generation() = ApiClient.queueSessionGeneration()
    private suspend fun saved() = requireNotNull(PassengerTripStatusApi.saved(42, generation()).getOrThrow())
    private fun receipt(state: String, resultCode: String) = MockResponse().setBody(
        """{"state":"$state","scope":"booking.trip_status","ref_kind":null,"ref_id":null,"current":null,"result_code":"$resultCode"}""",
    )

    @Test fun relaunchKeepsTheSameKeyAndBodyAfterLoss() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        val result = PassengerTripStatusApi.submit(42, PassengerTripStage.Arrived, generation())
        assertEquals(CommandIntent.Problem.Unknown, (result.exceptionOrNull() as CommandIntent.Failure).problem)
        assertEquals("/me", request().path)
        val first = request()
        val intent = saved()
        val body = first.body.readUtf8()
        assertEquals("/bookings/42/commands/v1/trip-status", first.path)
        assertEquals(intent.key, first.getHeader("Idempotency-Key"))
        assertEquals("arrived", JSONObject(body).getString("status"))

        startBookingCommandSession(server)
        assertEquals(intent, saved())
        assertEquals("/me", request().path)
        server.enqueue(bookingCommandResponse(73, "onboard"))
        assertEquals("onboard", PassengerTripStatusApi.repeat(intent, generation()).getOrThrow().bookingStatus)
        val replay = request()
        assertEquals(first.path, replay.path)
        assertEquals(intent.key, replay.getHeader("Idempotency-Key"))
        assertEquals(body, replay.body.readUtf8())
        assertEquals(CommandIntent.State.Applied, saved().state)
        assertEquals(4, server.requestCount)
    }

    @Test fun cancelledReceiptKeepsTheCommandPendingUntilPassengerStateConfirmsCancellation() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(PassengerTripStatusApi.submit(42, PassengerTripStage.Arrived, generation()).isFailure)
        assertEquals("/me", request().path)
        assertEquals("/bookings/42/commands/v1/trip-status", request().path)
        val intent = saved()
        val appliedReceipt = """{"state":"applied","scope":"booking.trip_status","ref_kind":"booking","ref_id":42,"current":{"id":42,"ride_id":73,"passenger_id":7,"status":"cancelled"},"result_code":null}"""

        server.enqueue(MockResponse().setBody(appliedReceipt))
        server.enqueue(MockResponse().setResponseCode(503))
        val unavailable = PassengerTripStatusApi.check(intent, generation(), close = false)
        assertEquals(CommandIntent.Problem.Unknown, (unavailable.exceptionOrNull() as? CommandIntent.Failure)?.problem)
        assertEquals("/command-intents/${intent.key}", request().path)
        assertEquals("/bookings/42/role", request().path)
        assertEquals(intent, saved())
        assertNull(OfflineTripSnapshots.terminal(42))

        server.enqueue(MockResponse().setBody(appliedReceipt))
        server.enqueue(MockResponse().setBody("""{"role":"passenger","status":"cancelled","cancelled_in_transit":true}"""))
        assertEquals("cancelled", PassengerTripStatusApi.check(intent, generation(), close = false).getOrThrow().bookingStatus)
        assertEquals("/command-intents/${intent.key}", request().path)
        assertEquals("/bookings/42/role", request().path)
        assertTrue(OfflineTripSnapshots.terminal(42)?.inTransit == true)
        assertEquals(CommandIntent.State.Applied, saved().state)
        assertEquals(6, server.requestCount)
    }

    @Test fun unmatchedPassengerResponseNeverSettlesOrFallsBack() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"id":42,"ride_id":73,"passenger_id":9,"status":"onboard"}"""))
        assertTrue(PassengerTripStatusApi.submit(42, PassengerTripStage.Arrived, generation()).isFailure)
        assertEquals("/me", request().path)
        assertEquals("/bookings/42/commands/v1/trip-status", request().path)
        assertEquals(CommandIntent.State.Unknown, saved().state)
        assertEquals(2, server.requestCount)
    }

    @Test fun rejectedStatusNeedsReceiptAndNextTryUsesNewKey() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(409))
        server.enqueue(receipt("rejected", "boarding_undo_open"))
        val refused = PassengerTripStatusApi.submit(42, PassengerTripStage.Arrived, generation()).getOrThrow()
        assertEquals(CommandIntent.State.Rejected, refused.state)
        assertEquals(409, refused.refusal?.status)
        assertEquals("/me", request().path)
        val first = request()
        val original = saved()
        assertEquals("/command-intents/${original.key}", request().path)
        assertEquals(original.key, first.getHeader("Idempotency-Key"))

        server.enqueue(bookingCommandResponse(73, "onboard"))
        assertEquals("onboard", PassengerTripStatusApi.submit(42, PassengerTripStage.Arrived, generation()).getOrThrow().bookingStatus)
        assertTrue(original.key != request().getHeader("Idempotency-Key"))
        assertEquals(CommandIntent.State.Applied, saved().state)
    }

    @Test fun anotherAccountCannotReadAndCloseUsesOriginalFingerprint() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(404))
        assertTrue(PassengerTripStatusApi.submit(42, PassengerTripStage.Done, generation()).isFailure)
        assertEquals("/me", request().path)
        val first = request()
        val original = saved()
        assertEquals(original.key, first.getHeader("Idempotency-Key"))
        val oldGeneration = generation()
        ApiClient.saveToken("test.eyJzdWIiOiI5In0.signature")
        server.enqueue(MockResponse().setBody("""{"id":9,"created_at":"2026-01-01T00:00:00Z"}"""))
        assertNull(PassengerTripStatusApi.saved(42, generation()).getOrThrow())
        assertTrue(PassengerTripStatusApi.check(original, oldGeneration, true).isFailure)
        assertTrue(PassengerTripStatusApi.check(original, generation(), true).isFailure)
        assertEquals("/me", request().path)
        assertEquals(3, server.requestCount)

        startBookingCommandSession(server)
        assertEquals(original, saved())
        assertEquals("/me", request().path)
        server.enqueue(receipt("closed_no_effect", "idempotency_closed_no_effect"))
        assertEquals(CommandIntent.State.Closed, PassengerTripStatusApi.check(original, generation(), true).getOrThrow().state)
        val close = request()
        assertEquals("/command-intents/${original.key}/close", close.path)
        assertEquals(original.hash, JSONObject(close.body.readUtf8()).getString("payload_hash"))
        assertTrue(PassengerTripStatusApi.repeat(original, generation()).isFailure)
        assertEquals(5, server.requestCount)
    }
}
