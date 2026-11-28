package com.yuldash.app.data

import android.app.Application
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class DriverAcceptOfferApiTest {
    private lateinit var server: MockWebServer
    private val deadline = "2026-11-28T13:00:21.654321+03:00"
    private val revision = "a".repeat(64)

    @Before fun setup() = runBlocking {
        ApiClient.resetForTest()
        server = MockWebServer().apply { start() }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.init(RuntimeEnvironment.getApplication())
        server.enqueue(json("""{"access_token":"$COMMAND_TEST_TOKEN","refresh_token":"fixture-refresh"}"""))
        ApiClient.verifyCode("+70000000000", "000000", "Local").getOrThrow()
        assertEquals("/auth/verify", request().path)
        Unit
    }

    @After fun cleanup() {
        ApiClient.resetForTest()
        server.shutdown()
    }

    private fun json(body: String, code: Int = 200) = MockResponse().setBody(body).setResponseCode(code)
    private fun request() = checkNotNull(server.takeRequest(3, TimeUnit.SECONDS))

    private suspend fun displayedOffer(): InstantOrderDto {
        server.enqueue(json("""{"offer":{"id":42,"status":"offered","role":"driver",
            "offer_expires_at":"$deadline","accept_offer_revision":"$revision"}}"""))
        val offer = checkNotNull(ApiClient.getDriverOffer().getOrThrow())
        assertEquals("/instant/driver/offer", request().path)
        return offer
    }

    private fun assertExactPost() {
        val sent = request()
        assertEquals("POST", sent.method)
        assertEquals("/instant/orders/42/accept/v1", sent.path)
        val body = JSONObject(sent.body.readUtf8())
        assertEquals(deadline, body.getString("offer_expires_at"))
        assertEquals(revision, body.getString("offer_revision"))
    }

    @Test fun unauthorizedSendsNoRefreshOrSecondPost() = runBlocking {
        val offer = displayedOffer()
        server.enqueue(json("{}", 401))
        val result = ApiClient.acceptShownDriverOffer(ApiClient.queueSessionGeneration(), 7, offer)
        assertEquals(DriverAcceptResult.Unknown, result)
        assertExactPost()
        assertNull(server.takeRequest(250, TimeUnit.MILLISECONDS))
    }

    @Test fun lostReplyCanBeReadOnlyRecovered() = runBlocking {
        val offer = displayedOffer()
        val generation = ApiClient.queueSessionGeneration()
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertEquals(DriverAcceptResult.Unknown, ApiClient.acceptShownDriverOffer(generation, 7, offer))
        assertExactPost()
        server.enqueue(json("""{"state":"assigned"}"""))
        assertEquals(DriverAcceptStatus.Assigned, ApiClient.getDriverAcceptStatus(generation, 7, 42, deadline))
        val read = request()
        assertEquals("GET", read.method)
        assertEquals("/instant/driver/accept-status/v1", read.requestUrl?.encodedPath)
        assertEquals(deadline, read.requestUrl?.queryParameter("offer_expires_at"))
        assertNull(server.takeRequest(250, TimeUnit.MILLISECONDS))
    }

    @Test fun onlyTypedConflictMeansTermsChangedAndMissingRevisionDoesNotFallBack() = runBlocking {
        val offer = displayedOffer()
        val generation = ApiClient.queueSessionGeneration()
        assertEquals(DriverAcceptResult.NotSent,
            ApiClient.acceptShownDriverOffer(generation, 7, offer.copy(acceptOfferRevision = null)))
        server.enqueue(json("""{"detail":{"code":"taxi_offer_changed","ru":"Изменился","ba":"Үҙгәрҙе"}}""", 409))
        assertEquals(DriverAcceptResult.Changed, ApiClient.acceptShownDriverOffer(generation, 7, offer))
        assertExactPost()
        assertNull(server.takeRequest(250, TimeUnit.MILLISECONDS))
    }
}
