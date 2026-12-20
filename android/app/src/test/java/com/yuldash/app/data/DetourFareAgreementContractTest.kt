package com.yuldash.app.data

import android.app.Application
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.fareAmount
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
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
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class DetourFareAgreementContractTest {
    private lateinit var server: MockWebServer

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Application>())
        ApiClient.saveToken("synthetic-fare-contract-a")
        server = MockWebServer().apply { start() }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
    }

    @After fun cleanup() {
        ApiClient.resetForTest()
        server.shutdown()
    }

    private fun breakdown() = JSONObject()
        .put("version", "fare-v1")
        .put("unit_rubles", 250)
        .put("paid_seats", 2)
        .put("traveler_count", JSONObject.NULL)
        .put("baggage_seats", JSONObject.NULL)
        .put("section_rubles", 500)
        .put("detour_rubles", 32)
        .put("total_rubles", 532)
        .put("pay_method", JSONObject.NULL)

    private fun receipt() = breakdown()
        .put("agreed_at", "2030-01-02T10:00:00")
        .put("current", false)

    @Test fun readPreservesWholeRublesAndNullableCounts() = runBlocking<Unit> {
        val quote = breakdown().put("passenger_accepted", true)
            .put("driver_accepted", false).put("can_accept", true)
        server.enqueue(MockResponse().setBody(JSONObject().put("quote", quote).put("receipt", JSONObject.NULL).toString()))

        val result = ApiClient.getDetourFareAgreement(42, ApiClient.queueSessionGeneration()).getOrThrow()

        val request = requireNotNull(server.takeRequest(1, TimeUnit.SECONDS))
        assertEquals("GET", request.method)
        assertEquals("/bookings/42/detour-fare", request.path)
        assertEquals("Bearer synthetic-fare-contract-a", request.getHeader("Authorization"))
        assertEquals("no-cache, no-store", request.getHeader("Cache-Control"))
        val actual = requireNotNull(result.quote)
        assertTrue(actual.passengerAccepted)
        assertFalse(actual.driverAccepted)
        assertNull(actual.fare.travelerCount)
        assertNull(actual.fare.baggageSeats)
        assertNull(actual.fare.payMethod)
        assertEquals("532 ₽", fareAmount(actual.fare.totalRubles))
        assertNull(result.receipt)
    }

    @Test fun acceptSendsOnlyVersionAndReadsHistoricalReceiptOnExactRepeat() = runBlocking<Unit> {
        val payload = JSONObject().put("quote", JSONObject.NULL).put("receipt", receipt())
        server.enqueue(MockResponse().setBody(payload.toString()))

        val result = ApiClient.acceptDetourFareAgreement(42, "fare-v1", ApiClient.queueSessionGeneration()).getOrThrow()

        val request = requireNotNull(server.takeRequest(1, TimeUnit.SECONDS))
        assertEquals("POST", request.method)
        assertEquals("/bookings/42/detour-fare", request.path)
        val body = JSONObject(request.body.readUtf8())
        assertEquals(1, body.length())
        assertEquals("fare-v1", body.getString("version"))
        val saved = requireNotNull(result.receipt)
        assertFalse(saved.current)
        assertEquals("fare-v1", saved.fare.version)
        assertEquals(532L, saved.fare.totalRubles)
    }

    @Test fun oldAccountCannotSendReadOrAcceptance() = runBlocking<Unit> {
        val old = ApiClient.queueSessionGeneration()
        ApiClient.saveToken("synthetic-fare-contract-b")

        assertTrue(ApiClient.getDetourFareAgreement(42, old).isFailure)
        assertTrue(ApiClient.acceptDetourFareAgreement(42, "fare-v1", old).isFailure)
        assertEquals(0, server.requestCount)
    }

    @Test fun ordinaryTripReceiptRemainsUsableWithOptionalOrInvalidAgreement() {
        val body = JSONObject().put("amount", 500).put("pay_method", "cash").put("paid", false)
        assertNull(parseTripReceiptDto(body).detourFareAgreement)
        body.put("detour_fare_agreement", receipt().put("total_rubles", 532.5))
        assertNull(parseTripReceiptDto(body).detourFareAgreement)
        body.put("detour_fare_agreement", receipt())

        val trip = parseTripReceiptDto(body)

        assertEquals(500, trip.amount)
        assertEquals("cash", trip.payMethod)
        assertFalse(trip.paid)
        val fare = requireNotNull(trip.detourFareAgreement)
        assertFalse(fare.current)
        assertEquals(532L, fare.fare.totalRubles)
    }
}
