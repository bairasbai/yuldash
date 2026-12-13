package com.yuldash.app.data

import android.app.Application
import java.net.InetAddress
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class RideDeparturePreparationApiTest {
    private lateinit var server: MockWebServer

    @Before
    fun setup() {
        ApiClient.resetForTest()
        server = MockWebServer().apply { start(InetAddress.getByName("127.0.0.1"), 0) }
        val base = "http://127.0.0.1:${server.port}"
        ApiClient.testBaseUrl = base
        assertEquals(base, ApiClient.apiBase())
        ApiClient.init(RuntimeEnvironment.getApplication())
        ApiClient.saveToken(COMMAND_TEST_TOKEN)
    }

    @After
    fun cleanup() {
        ApiClient.resetForTest()
        if (::server.isInitialized) server.shutdown()
    }

    @Test
    fun freshDriverReadNeverWritesAndPreparationIsOneEmptyPost() = runBlocking {
        val owner = ApiClient.queueSessionGeneration()
        enqueue(driverBody("preparation_required"))
        assertEquals(RideDeparturePreparation.Required, RideDeparturePreparationApi.driverState(12, owner).getOrThrow())
        val read = request()
        assertEquals("GET", read.method)
        assertEquals("/rides/12/detour/departure-preparation", read.path)
        assertEquals("no-cache, no-store", read.getHeader("Cache-Control"))
        assertEquals(1, server.requestCount)

        enqueue(driverBody("passenger_choice_pending").put("preparation_id", 6).put("pending_bookings", 1))
        assertEquals(RideDeparturePreparation.PassengerChoicePending, RideDeparturePreparationApi.prepare(12, owner).getOrThrow())
        val write = request()
        assertEquals("POST", write.method)
        assertEquals(read.path, write.path)
        assertEquals(0L, write.bodySize)
        assertEquals(2, server.requestCount)

        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(RideDeparturePreparationApi.prepare(12, owner).isFailure)
        assertEquals(read.path, request().path)
        assertEquals(3, server.requestCount)
    }

    @Test
    fun offAndOldEndpointFallBackButRealErrorsDoNot() = runBlocking {
        val owner = ApiClient.queueSessionGeneration()
        enqueue(JSONObject().put("detail", "Not Found"), 404)
        assertNull(RideDeparturePreparationApi.driverState(12, owner).getOrThrow())
        enqueue(error("detour_departure_preparation_off"), 404)
        assertNull(RideDeparturePreparationApi.passengerState(23, owner).getOrThrow())
        enqueue(error("ride_not_found"), 404)
        assertTrue(RideDeparturePreparationApi.driverState(12, owner).isFailure)
        enqueue(error("forbidden"), 403)
        assertTrue(RideDeparturePreparationApi.passengerState(23, owner).isFailure)
        assertEquals(4, server.requestCount)
    }

    @Test
    fun passengerReadDecodesOwnChoiceAndPreviousSessionCannotReadOrPost() = runBlocking {
        val owner = ApiClient.queueSessionGeneration()
        enqueue(JSONObject()
            .put("preparation_id", 6)
            .put("choice_pending", true)
            .put("shortfalls", JSONArray().put(JSONObject()
                .put("sides", JSONArray().put("pickup"))
                .put("confirmed_travelers", 1)
                .put("minimum_travelers", 2))))
        val choice = RideDeparturePreparationApi.passengerState(23, owner).getOrThrow()
        assertEquals(PassengerDeparturePreparation(6, listOf(DeparturePreparationShortfall(setOf("pickup"), 1, 2)), true), choice)
        val read = request()
        assertEquals("GET", read.method)
        assertEquals("/bookings/23/detour/departure-preparation", read.path)

        ApiClient.saveToken("test.eyJzdWIiOiI4In0.signature")
        assertTrue(RideDeparturePreparationApi.passengerState(23, owner).isFailure)
        assertTrue(RideDeparturePreparationApi.prepare(12, owner).isFailure)
        assertTrue(ApiClient.recordRideDeparture(12, owner).isFailure)
        assertEquals(1, server.requestCount)
    }

    @Test
    fun checksTypedDepartureConflictsAndRejectsUnknownState() {
        val required = ApiException(409, "", "detour_departure_preparation_required")
        val pending = ApiException(409, "", "detour_departure_passenger_choice_pending")
        assertEquals(RideDeparturePreparation.Required, required.departurePreparationNeeded())
        assertEquals(RideDeparturePreparation.PassengerChoicePending, pending.departurePreparationNeeded())
        assertNull(ApiException(403, "", required.detailCode).departurePreparationNeeded())
        assertNull(ApiException(409, "", "ride_closed").departurePreparationNeeded())
        assertTrue(runCatching { driverPreparation(driverBody("new_unknown_state")) }.isFailure)
    }

    private fun request() = checkNotNull(server.takeRequest(3, TimeUnit.SECONDS))

    private fun enqueue(body: JSONObject, status: Int = 200) {
        server.enqueue(MockResponse().setResponseCode(status).setBody(body.toString()))
    }

    private fun driverBody(state: String) =
        JSONObject().put("state", state).put("preparation_id", JSONObject.NULL).put("pending_bookings", 0)

    private fun error(code: String) = JSONObject().put("detail", JSONObject().put("code", code))
}
