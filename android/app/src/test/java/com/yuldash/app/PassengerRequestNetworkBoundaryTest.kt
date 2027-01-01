package com.yuldash.app

import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.RequestWheelchairType
import com.yuldash.app.data.parseRequestDto
import com.yuldash.app.data.parseRequestFeedDto
import com.yuldash.app.data.parseResponseDto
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

/** Real request creation API: malformed success must never become a phantom request with ID zero. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class PassengerRequestNetworkBoundaryTest {
    private lateinit var server: MockWebServer

    @Before fun prepare() {
        ApiClient.resetForTest()
        server = MockWebServer().apply { start() }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 1000
    }

    @After fun cleanup() {
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    private fun create(
        maxPrice: Int? = 350, desiredAt: String? = "2030-01-02T10:00:00+05:00",
        wheelchairType: RequestWheelchairType? = null,
    ) = runBlocking {
        ApiClient.createRequest(
            fromCity = "Ургаза", toCity = "Бурибай", seats = 1, category = "regular",
            withKids = false, comment = "У остановки", maxPrice = maxPrice,
            desiredAt = desiredAt,
            wheelchairType = wheelchairType,
        )
    }

    private fun rejectMalformed(body: String) {
        server.enqueue(MockResponse().setHeader("Content-Type", "application/json").setBody(body))
        val result = create()
        val request = server.takeRequest(2, TimeUnit.SECONDS)
        assertEquals("POST", request?.method)
        assertEquals("/requests", request?.path)
        assertEquals("Exactly one creation attempt", 1, server.requestCount)
        assertTrue("Malformed success must stay a failure; body=$body, result=$result", result.isFailure)
    }

    @Test fun emptySuccessfulBodyDoesNotCreateARequest() = rejectMalformed("")
    @Test fun emptySuccessfulObjectDoesNotCreateARequest() = rejectMalformed("{}")
    @Test fun missingIdDoesNotCreateARequest() = rejectMalformed("""{"status":"active"}""")
    @Test fun zeroIdDoesNotCreateARequest() = rejectMalformed("""{"id":0}""")
    @Test fun negativeIdDoesNotCreateARequest() = rejectMalformed("""{"id":-1}""")
    @Test fun nullIdDoesNotCreateARequest() = rejectMalformed("""{"id":null}""")
    @Test fun booleanIdDoesNotCreateARequest() = rejectMalformed("""{"id":true}""")
    @Test fun nonNumericStringIdDoesNotCreateARequest() = rejectMalformed("""{"id":"missing"}""")
    @Test fun numericStringIdDoesNotCreateARequest() = rejectMalformed("""{"id":"42"}""")
    @Test fun fractionalIdDoesNotCreateARequest() = rejectMalformed("""{"id":42.5}""")
    @Test fun objectIdDoesNotCreateARequest() = rejectMalformed("""{"id":{"value":42}}""")
    @Test fun arrayIdDoesNotCreateARequest() = rejectMalformed("""{"id":[42]}""")

    private fun positiveId(code: Int) {
        server.enqueue(MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json")
            .setBody("""{"id":42}"""))
        assertEquals(42, create().getOrThrow())
        val request = server.takeRequest(2, TimeUnit.SECONDS)!!
        assertEquals("POST", request.method)
        assertEquals("/requests", request.path)
        val body = JSONObject(request.body.readUtf8())
        assertEquals("Ургаза", body.getString("from_city"))
        assertEquals("Бурибай", body.getString("to_city"))
        assertEquals("У остановки", body.getString("comment"))
        assertEquals("2030-01-02T10:00:00+05:00", body.getString("desired_at"))
        assertEquals(350, body.getInt("max_price"))
        assertFalse(body.getBoolean("assisted"))
        assertFalse(body.getBoolean("wheelchair"))
        assertFalse(body.has("wheelchair_type"))
        assertEquals(1, server.requestCount)
    }

    @Test fun positiveIntegerIdWith200IsPreserved() = positiveId(200)
    @Test fun positiveIntegerIdWith201IsPreserved() = positiveId(201)

    @Test fun omittedBudgetAndTimeStayAbsent() {
        server.enqueue(MockResponse().setResponseCode(201).setBody("""{"id":42}"""))
        assertEquals(42, create(maxPrice = null, desiredAt = null).getOrThrow())
        val body = JSONObject(server.takeRequest(2, TimeUnit.SECONDS)!!.body.readUtf8())
        assertFalse(body.has("max_price"))
        assertFalse(body.has("desired_at"))
        assertFalse(body.getBoolean("assisted"))
    }

    @Test fun explicitZeroBudgetIsPreserved() {
        server.enqueue(MockResponse().setResponseCode(201).setBody("""{"id":42}"""))
        assertEquals(42, create(maxPrice = 0, desiredAt = null).getOrThrow())
        val body = JSONObject(server.takeRequest(2, TimeUnit.SECONDS)!!.body.readUtf8())
        assertEquals(0, body.getInt("max_price"))
        assertFalse(body.has("desired_at"))
    }

    @Test fun serverRefusalRemainsAnErrorAndManualRetryUsesTheSameData() {
        server.enqueue(MockResponse().setResponseCode(503).setBody("""{"detail":"Попробуй позже"}"""))
        val failed = create()
        assertTrue(failed.exceptionOrNull() is ApiException)
        assertEquals(503, (failed.exceptionOrNull() as ApiException).status)
        server.enqueue(MockResponse().setResponseCode(201).setBody("""{"id":42}"""))
        assertEquals(42, create().getOrThrow())
        val first = server.takeRequest(2, TimeUnit.SECONDS)!!
        val retry = server.takeRequest(2, TimeUnit.SECONDS)!!
        assertEquals(first.path, retry.path)
        assertEquals(first.body.readUtf8(), retry.body.readUtf8())
        assertEquals(2, server.requestCount)
    }

    @Test fun bothWheelchairTypesSurviveCreationAndManualRetry() {
        mapOf(RequestWheelchairType.Folded to "folded", RequestWheelchairType.Seated to "seated").forEach { (type, wire) ->
            server.enqueue(MockResponse().setResponseCode(503).setBody("""{"detail":"Попробуй позже"}"""))
            assertTrue(create(wheelchairType = type).isFailure)
            server.enqueue(MockResponse().setResponseCode(201).setBody("""{"id":42}"""))
            assertEquals(42, create(wheelchairType = type).getOrThrow())
            val first = server.takeRequest(2, TimeUnit.SECONDS)!!
            val retry = server.takeRequest(2, TimeUnit.SECONDS)!!
            assertEquals("/requests", retry.path)
            val firstBody = first.body.readUtf8()
            assertEquals(firstBody, retry.body.readUtf8())
            val body = JSONObject(firstBody)
            assertTrue(body.getBoolean("wheelchair"))
            assertEquals(wire, body.getString("wheelchair_type"))
        }
    }

    @Test fun typedAndLegacyWheelchairRequestsKeepTheirMeaning() {
        val typed = parseRequestDto(JSONObject("""{"wheelchair_type":"seated","category":"regular"}"""))
        assertEquals(RequestWheelchairType.Seated, typed.wheelchairType)
        assertTrue(typed.wheelchairVehicleUnconfirmed)
        val legacy = parseRequestDto(JSONObject("""{"wheelchair":true,"wheelchair_type":null,"category":"regular"}"""))
        assertNull(legacy.wheelchairType)
        assertTrue(legacy.wheelchairVehicleUnconfirmed)

        val feed = parseRequestFeedDto(JSONObject("""{"wheelchair_type":"folded","wheelchair_vehicle_unconfirmed":true}"""))
        assertEquals(RequestWheelchairType.Folded, feed.wheelchairType)
        assertFalse(requestOfferReady(feed, null))
        val legacyFeed = parseRequestFeedDto(JSONObject("""{"prefs":["wheelchair"]}"""))
        assertNull(legacyFeed.wheelchairType)
        assertFalse(requestOfferReady(legacyFeed, null))
        val cargo = parseRequestFeedDto(JSONObject("""{"category":"cargo","prefs":["wheelchair"]}"""))
        assertTrue(requestOfferReady(cargo, null))
    }

    @Test fun blockedOfferLosesMutationActionsButAcceptedBookingRemainsAvailable() {
        val payload = JSONObject("""{"status":"offered","wheelchair_vehicle_unconfirmed":true,
            "can_accept":true,"can_counter":true,"can_confirm_traveler":true,"accepted_booking_id":31}""")
        listOf("offered", "countered").forEach { status ->
            val pending = parseResponseDto(payload.put("status", status))
            assertTrue(pending.wheelchairVehicleUnconfirmed)
            assertFalse(pending.canAccept)
            assertFalse(pending.canCounter)
            assertFalse(pending.canConfirmTraveler)
            assertNull(pending.acceptedBookingId)
        }
        val accepted = parseResponseDto(payload.put("status", "accepted"))
        assertFalse(accepted.wheelchairVehicleUnconfirmed)
        assertEquals(31, accepted.acceptedBookingId)
    }
}
