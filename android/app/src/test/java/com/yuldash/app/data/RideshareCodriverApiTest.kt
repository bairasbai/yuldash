package com.yuldash.app.data

import android.content.Context
import java.util.UUID
import java.util.concurrent.TimeUnit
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
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class RideshareCodriverApiTest {
    private lateinit var server: MockWebServer
    private val id = UUID.fromString("59d9381d-bad1-4ae4-8e55-fdefb12d2eee")
    private val inbox = "/rideshare/codriver/invitations"

    @Before fun setUp() {
        ApiClient.resetForTest()
        server = MockWebServer().apply { start() }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 2_000
        ApiClient.init(RuntimeEnvironment.getApplication())
        ApiClient.saveToken(COMMAND_TEST_TOKEN)
    }

    @After fun tearDown() {
        ApiClient.testTrace = null
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    private fun request() = checkNotNull(server.takeRequest(3, TimeUnit.SECONDS))
    private fun generation() = ApiClient.queueSessionGeneration()

    private fun inboxResponse(version: String): MockResponse = MockResponse().setBody("""
        [{"invitation_id":"${id.toString().replace("-", "")}","status":"pending","ride_id":73,
          "driver_name":"Илдар","from_city":"Сибай","to_city":"Кусеево","depart_at":"2030-04-10T17:00:00",
          "expires_at":"2030-04-10T17:00:00","terms_version":$version}]
    """.trimIndent())

    @Test fun answerSendsTheDisplayedVersionAndLeavesAStaleDecisionToTheUser() = runBlocking {
        server.enqueue(inboxResponse("5000000000"))
        val offered = RideshareCodriverApi.inbox(generation()).getOrThrow().single()
        assertEquals(id, offered.id)
        assertEquals(5_000_000_000L, offered.termsVersion)
        assertEquals(inbox, request().path)

        server.enqueue(MockResponse().setResponseCode(409).setBody("""{"detail":{"code":"ride_terms_changed"}}"""))
        val stale = RideshareCodriverApi.answer(offered, true, generation()).exceptionOrNull() as ApiException
        assertEquals(409, stale.status)
        assertEquals("ride_terms_changed", stale.detailCode)
        val answer = request()
        assertEquals("$inbox/$id/answer", answer.path)
        val body = JSONObject(answer.body.readUtf8())
        assertEquals(setOf("accept", "expected_terms_version"), body.keys().asSequence().toSet())
        assertTrue(body.getBoolean("accept"))
        assertEquals(offered.termsVersion, body.getLong("expected_terms_version"))
        assertEquals(2, server.requestCount)

        server.enqueue(inboxResponse("5000000001"))
        val refreshed = RideshareCodriverApi.inbox(generation()).getOrThrow().single()
        assertEquals("GET", request().method)
        server.enqueue(MockResponse().setBody("""{"invitation_id":"$id","status":"accepted"}"""))
        RideshareCodriverApi.answer(refreshed, true, generation()).getOrThrow()
        assertEquals(5_000_000_001L, JSONObject(request().body.readUtf8()).getLong("expected_terms_version"))
    }

    @Test fun invalidInvitationVersionsCannotBecomeConsent() = runBlocking {
        for (value in listOf("null", "\"7\"", "7.5", "true", "-1")) {
            server.enqueue(inboxResponse(value))
            assertTrue(RideshareCodriverApi.inbox(generation()).isFailure)
            assertEquals("GET", request().method)
        }
        assertEquals(5, server.requestCount)
    }

    @Test fun invitationPhoneOnlyTravelsInTheExplicitRequest() = runBlocking {
        val phone = "+12025550132"
        val trace = mutableListOf<String>()
        ApiClient.testTrace = { trace.add(it) }
        server.enqueue(MockResponse().setResponseCode(202).setBody("""{"invitation_id":"$id"}"""))
        RideshareCodriverApi.invite(73, id, phone, generation()).getOrThrow()
        val invitation = request()
        assertEquals("/rides/73/codriver/invitations", invitation.path)
        val body = JSONObject(invitation.body.readUtf8())
        assertEquals(setOf("invitation_id", "phone"), body.keys().asSequence().toSet())
        assertEquals(phone, body.getString("phone"))
        assertFalse(trace.any { phone in it })
        val disk = RuntimeEnvironment.getApplication()
            .getSharedPreferences("yuldash_booking_commands", Context.MODE_PRIVATE).all
        assertTrue(disk.keys.none { it.startsWith(CommandIntent.PREF_KEY) })

        server.enqueue(MockResponse().setResponseCode(204))
        RideshareCodriverApi.revoke(73, id, generation()).getOrThrow()
        val revoke = request()
        assertEquals("/rides/73/codriver/invitations/$id", revoke.path)
        assertEquals("DELETE", revoke.method)
        assertEquals(0L, revoke.bodySize)
    }

    @Test fun rideAndBookingDetailsReadOnlyThePublicDriverAndStrictVersion() {
        val crew = JSONObject("""{"codriver":{"name":"Илдар","verified":true},"codriver_crew_version":5000000000}""")
        val ride = crew.toRideDto()
        val details = parseBookingDetailsDto(crew)
        assertEquals(RideshareCodriverDto("Илдар", true), ride.codriver)
        assertEquals(5_000_000_000L, ride.codriverCrewVersion)
        assertEquals(ride.codriver, details.codriver)
        assertEquals(ride.codriverCrewVersion, details.codriverCrewVersion)
        assertNull(JSONObject().toRideDto().codriver)
        assertNull(parseBookingDetailsDto(JSONObject()).codriverCrewVersion)
        crew.put("codriver_crew_version", "5000000000")
        assertNull(crew.toRideDto().codriverCrewVersion)
        crew.getJSONObject("codriver").put("verified", "true")
        assertNull(parseBookingDetailsDto(crew).codriver)
    }
}
