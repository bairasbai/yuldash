package com.yuldash.app.data

import androidx.test.core.app.ApplicationProvider
import java.net.InetAddress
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
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class PretripApiTest {
    private val server = MockWebServer()

    @Before
    fun configure() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext())
        ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.signature")
        server.start(InetAddress.getByName("127.0.0.1"), 0)
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 2000
    }

    @After
    fun close() {
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    @Test
    fun rejectsInvalidReadbackButAcceptsPreviousConfirmationTimestamp() = runBlocking {
        val owner = ApiClient.queueSessionGeneration()
        val valid = """{"required":true,"confirmed":false,"day":"2026-12-28","confirmed_at":"2026-12-27T23:59:00","note":""}"""
        val invalid = listOf(
            "{}",
            valid.replace("\"confirmed\":false", "\"confirmed\":\"false\""),
            valid.replace("2026-12-28", "2026-02-30"),
            valid.replace("T23:59:00", "T23:59"),
            valid.replace("T23:59:00", "T23:59:00.1234567"),
            valid.replace("\"confirmed\":false", "\"confirmed\":true")
                .replace("\"2026-12-27T23:59:00\"", "null"),
        )
        for (body in invalid) {
            server.enqueue(MockResponse().setBody(body))
            assertTrue(PretripApi.read(owner).isFailure)
        }
        server.enqueue(MockResponse().setBody(valid))
        assertFalse(PretripApi.read(owner).getOrThrow().confirmed)
        repeat(invalid.size + 1) {
            val request = checkNotNull(server.takeRequest(1, TimeUnit.SECONDS))
            assertEquals("GET", request.method)
            assertEquals("/taxi/pretrip", request.path)
        }
    }

    @Test
    fun confirmationDoesNotReplayAfterUnauthorized() = runBlocking {
        server.enqueue(MockResponse().setBody(
            """{"access_token":"fixture-access","refresh_token":"fixture-refresh"}""",
        ))
        val owner = ApiClient.verifyCodeSession("+70000000000", "000000", "Стенд").getOrThrow()
        assertEquals("/auth/verify", checkNotNull(server.takeRequest(1, TimeUnit.SECONDS)).path)

        server.enqueue(MockResponse().setResponseCode(401))
        server.enqueue(MockResponse().setBody(
            """{"access_token":"fixture-next-access","refresh_token":"fixture-next-refresh"}""",
        ))
        server.enqueue(MockResponse().setBody(
            """{"required":true,"confirmed":true,"day":"2026-12-28","confirmed_at":"2026-12-28T08:01:00","note":""}""",
        ))
        assertTrue(PretripApi.confirm(owner, "Черновик").isFailure)
        assertEquals(2, server.requestCount)
        val request = checkNotNull(server.takeRequest(1, TimeUnit.SECONDS))
        assertEquals("POST", request.method)
        assertEquals("/taxi/pretrip", request.path)
        val body = JSONObject(request.body.readUtf8())
        assertTrue(body.getBoolean("health_ok"))
        assertTrue(body.getBoolean("car_ok"))
        assertTrue(body.getBoolean("no_alcohol"))
        assertEquals("Черновик", body.getString("note"))
        assertNull(server.takeRequest(100, TimeUnit.MILLISECONDS))
    }

    @Test
    fun previousOwnerCannotSendConfirmation() = runBlocking {
        val oldOwner = ApiClient.queueSessionGeneration()
        ApiClient.saveToken("fixture-access-for-new-owner")
        assertTrue(PretripApi.confirm(oldOwner, "Прежний черновик").isFailure)
        assertEquals(0, server.requestCount)
    }
}
