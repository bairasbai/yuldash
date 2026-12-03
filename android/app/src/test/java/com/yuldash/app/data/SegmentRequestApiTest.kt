package com.yuldash.app.data

import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.json.JSONArray
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class SegmentRequestApiTest {
    private lateinit var server: MockWebServer
    @Before fun setup() { server = MockWebServer().apply { start() }; ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/') }
    @After fun cleanup() { ApiClient.testBaseUrl = null; server.shutdown() }

    @Test fun bothPublishedNamesAreSentForDirectAndIntermediateSegments() = runBlocking<Unit> {
        startBookingCommandSession(server)
        for ((index, stops) in listOf("Сибай" to "Акъяр", "Ургаза" to "Бурибай").withIndex()) {
            val (pickup, dropoff) = stops
            val rideId = 7 + index
            server.enqueue(bookingCommandResponse(rideId))
            ApiClient.bookWithStatus(rideId, 1, pickupStop = pickup, dropoffStop = dropoff).getOrThrow()
            if (index == 0) assertEquals("/me", server.takeRequest().path)
            val request = server.takeRequest(); assertEquals("/bookings/commands/v1", request.path)
            val body = JSONObject(request.body.readUtf8())
            assertEquals(pickup, body.getString("pickup_stop")); assertEquals(dropoff, body.getString("dropoff_stop"))
        }
    }

    @Test fun routeFeedUsesServerFilterAndKeepsRideAndSegment() = runBlocking<Unit> {
        server.enqueue(MockResponse().setBody("""{"items":[{"id":5,"matched_ride_id":7,"matched_ride_from_city":"Сибай","matched_ride_to_city":"Акъяр","matched_ride_depart_at":"2030-01-02T10:00:00Z","matched_pickup_stop":"Ургаза","matched_dropoff_stop":"Бурибай","detour_km":42}]}"""))
        val match = ApiClient.getRequestsFeed(onRoute = true).getOrThrow().single()
        assertEquals("/requests/feed?on_route=true", server.takeRequest().path)
        assertEquals(7, match.matchedRideId); assertEquals("Ургаза", match.matchedPickupStop); assertEquals("Бурибай", match.matchedDropoffStop)
        assertEquals(42, match.detourKm)
    }

    @Test fun explicitlyBoundOfferSendsRideIdButIndependentOfferDoesNot() = runBlocking<Unit> {
        for (id in listOf(7, null)) {
            server.enqueue(MockResponse().setBody("{}"))
            ApiClient.respondToRequest(5, 500, "", rideId = id).getOrThrow()
            val request = server.takeRequest(); assertEquals("/requests/5/respond", request.path)
            val body = JSONObject(request.body.readUtf8())
            if (id == null) assertFalse(body.has("ride_id")) else assertEquals(id, body.getInt("ride_id"))
        }
    }

    @Test fun boundResponseParsesCanonicalEndpointsAndConflictCannotBecomeSuccess() = runBlocking<Unit> {
        server.enqueue(MockResponse().setBody("""{"items":[{"id":9,"ride_id":7,"ride_from_city":"Сибай","ride_to_city":"Акъяр","ride_depart_at":"2030-01-02T10:00:00Z","pickup_stop":"","dropoff_stop":"","status":"offered"}]}"""))
        val r = ApiClient.getRequestResponses(5).getOrThrow().single(); server.takeRequest()
        assertEquals(7, r.rideId); assertEquals("", r.pickupStop); assertEquals("", r.dropoffStop)
        server.enqueue(MockResponse().setResponseCode(409).setBody("""{"detail":"Изменился рейс"}"""))
        val result = ApiClient.acceptResponse(9, offerVersion = "a".repeat(32)); assertTrue(result.isFailure)
        assertEquals(409, (result.exceptionOrNull() as ApiException).status)
        assertEquals("/responses/9/accept", server.takeRequest().path)
        server.enqueue(MockResponse().setBody("{}"))
        assertTrue(ApiClient.acceptResponse(9, offerVersion = "a".repeat(32)).isFailure); server.takeRequest()
    }

    @Test fun acceptRequiresAPositiveBookingIdInAndroidRange() = runBlocking<Unit> {
        val invalid = listOf("{}", "null", """{"booking_id":null}""", """{"booking_id":"42"}""",
            """{"booking_id":true}""", """{"booking_id":0}""", """{"booking_id":-1}""",
            """{"booking_id":42.5}""", """{"booking_id":2147483648}""", """{"booking_id":4294967297}""")
        for (body in invalid) {
            server.enqueue(MockResponse().setBody(body))
            assertTrue("Unexpected success for $body", ApiClient.acceptResponse(9, offerVersion = "a".repeat(32)).isFailure)
            assertEquals("/responses/9/accept", server.takeRequest().path)
        }
        for ((wire, expected) in listOf("1" to 1, "42.0" to 42, "2147483647" to Int.MAX_VALUE)) {
            server.enqueue(MockResponse().setBody("""{"booking_id":$wire}"""))
            assertEquals(expected, ApiClient.acceptResponse(9, offerVersion = "a".repeat(32)).getOrThrow())
            assertEquals("/responses/9/accept", server.takeRequest().path)
        }
        assertEquals(invalid.size + 3, server.requestCount)
    }

    @Test fun responseListsOnlyLinkAcceptedOffersWithValidBookingIds() = runBlocking<Unit> {
        val links = listOf("null", "\"42\"", "true", "0", "-1", "42.5", "2147483648", "4294967297",
            "1", "42.0", "2147483647")
        val cases = links.map { """{"status":"accepted","accepted_booking_id":$it}""" } +
            listOf("""{"status":"accepted"}""", """{"status":"offered","accepted_booking_id":42}""")
        val expected = listOf(null, null, null, null, null, null, null, null, 1, 42, Int.MAX_VALUE, null, null)
        val response = cases.joinToString(prefix = "[", postfix = "]")
        server.enqueue(MockResponse().setBody(response))
        assertEquals(expected, ApiClient.getRequestResponses(5).getOrThrow().map { it.acceptedBookingId })
        assertEquals("/requests/5/responses", server.takeRequest().path)
        server.enqueue(MockResponse().setBody(response))
        assertEquals(expected, ApiClient.getMyResponses().getOrThrow().map { it.acceptedBookingId })
        assertEquals("/responses/mine", server.takeRequest().path)
    }

    /** Real JSON transport, including explicit JSON null (not the ordinary string "null"). */
    private val dateVariants: List<Any?> = listOf(null, JSONObject.NULL, "", "2030-01-02T10:00:00Z")
    private fun datedItem(key: String, value: Any?) = JSONObject().put("id", 5).apply {
        if (value != null) put(key, value) // Kotlin null means the key is absent in this fixture.
    }
    private fun enqueueItem(item: JSONObject) {
        server.enqueue(MockResponse().setBody(JSONObject().put("items", JSONArray().put(item)).toString()))
    }

    @Test fun feedWithoutOptionalDateNeverCreatesLiteralNullAndKeepsRealDate() = runBlocking<Unit> {
        for (value in dateVariants) {
            enqueueItem(datedItem("desired_at", value))
            val request = ApiClient.getRequestsFeed().getOrThrow().single()
            assertEquals("/requests/feed", server.takeRequest().path)
            assertEquals(if (value is String) value else "", request.desiredAt)
            assertNotEquals("null", request.desiredAt)
        }
    }

    @Test fun ownRequestWithoutOptionalDateRemainsNullableAndKeepsRealDate() = runBlocking<Unit> {
        for (value in dateVariants) {
            enqueueItem(datedItem("desired_at", value))
            val request = ApiClient.getMyRequests().getOrThrow().single()
            assertEquals("/requests/mine", server.takeRequest().path)
            assertEquals((value as? String)?.takeIf { it.isNotBlank() }, request.desiredAt)
            assertNotEquals("null", request.desiredAt)
        }
    }

    @Test fun responseWithoutOptionalRequestDateRemainsNullableAndKeepsRealDate() = runBlocking<Unit> {
        for (value in dateVariants) {
            enqueueItem(datedItem("request_desired_at", value))
            val response = ApiClient.getRequestResponses(5).getOrThrow().single()
            assertEquals("/requests/5/responses", server.takeRequest().path)
            assertEquals((value as? String)?.takeIf { it.isNotBlank() }, response.requestDesiredAt)
            assertNotEquals("null", response.requestDesiredAt)
        }
    }
}
