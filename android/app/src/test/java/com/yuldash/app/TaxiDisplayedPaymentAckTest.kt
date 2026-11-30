package com.yuldash.app

import android.app.Application
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.DriverPaymentAckResult
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class TaxiDisplayedPaymentAckTest {
    private val server = MockWebServer()
    private val revision = "a".repeat(64)
    private var generation = 0L

    @Before fun setUp() {
        server.start()
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken("header.eyJzdWIiOiI3In0.signature")
        generation = ApiClient.queueSessionGeneration()
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 1_000
    }

    @After fun tearDown() {
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    private fun reply(code: Int, body: String) {
        server.enqueue(MockResponse().setResponseCode(code).setBody(body))
    }

    private suspend fun shown() = run {
        reply(200, """{"id":42,"role":"driver","driver_id":7,"status":"accepted","payment_method":"cash","payment_changed":true,"payment_change_revision":"$revision"}""")
        ApiClient.getInstantOrder(42, expectedGeneration = generation).getOrThrow().also {
            assertEquals("/instant/orders/42", server.takeRequest(1, TimeUnit.SECONDS)?.path)
        }
    }

    @Test fun exactRevisionWithoutAuthReplay() = runBlocking {
        val order = shown()
        val g = generation
        assertEquals(DriverPaymentAckResult.Unconfirmed,
            ApiClient.acknowledgeDisplayedPayment(g, 7, order.copy(paymentChangeRevision = null)))
        assertEquals(DriverPaymentAckResult.Unconfirmed,
            ApiClient.acknowledgeDisplayedPayment(g, 7, order.copy(paymentMethod = "future")))
        assertEquals(1, server.requestCount)

        reply(409, """{"detail":{"code":"taxi_payment_changed"}}""")
        assertEquals(DriverPaymentAckResult.Changed, ApiClient.acknowledgeDisplayedPayment(g, 7, order))
        val stale = requireNotNull(server.takeRequest(1, TimeUnit.SECONDS))
        assertEquals("/instant/orders/42/payment/ack/v2", stale.path)
        assertEquals(revision, JSONObject(stale.body.readUtf8()).getString("revision"))

        reply(401, "{}")
        assertEquals(DriverPaymentAckResult.Unconfirmed, ApiClient.acknowledgeDisplayedPayment(g, 7, order))
        assertEquals("/instant/orders/42/payment/ack/v2", server.takeRequest(1, TimeUnit.SECONDS)?.path)
        assertEquals(3, server.requestCount)
    }

    @Test fun mismatchedSuccessAndOldLoginDoNotAcknowledge() = runBlocking {
        val order = shown()
        val g = generation
        reply(200, """{"acked":true,"payment_method":"sbp"}""")
        assertEquals(DriverPaymentAckResult.Unconfirmed, ApiClient.acknowledgeDisplayedPayment(g, 7, order))
        reply(200, """{"acked":true,"payment_method":"cash"}""")
        assertEquals(DriverPaymentAckResult.Acknowledged, ApiClient.acknowledgeDisplayedPayment(g, 7, order))
        ApiClient.saveToken("header.eyJzdWIiOiI4In0.signature")
        assertEquals(DriverPaymentAckResult.Unconfirmed, ApiClient.acknowledgeDisplayedPayment(g, 7, order))
        assertEquals(3, server.requestCount)
    }
}
