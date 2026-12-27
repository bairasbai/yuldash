package com.yuldash.app

import android.Manifest
import android.content.pm.PackageManager
import android.os.Process
import android.os.SystemClock
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.net.InetAddress
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.math.abs

/** Opt-in smoke реальных разрешений и GPS. Запускать на чистом эмуляторе в debug. */
@RunWith(AndroidJUnit4::class)
class TaxiDriverPermissionDeviceTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    @Test
    fun acceptedDriverSendsLocationOnlyWithPrecisePermission() {
        val phase = InstrumentationRegistry.getArguments().getString("taxiGeoPhase").orEmpty()
        assumeTrue("Передайте taxiGeoPhase=fine, hold или denied", phase.isNotBlank())
        require(phase in setOf("fine", "hold", "denied")) { "Неизвестная фаза taxiGeoPhase" }

        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val context = instrumentation.targetContext
        val fine = context.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) ==
            PackageManager.PERMISSION_GRANTED
        val coarse = context.checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) ==
            PackageManager.PERMISSION_GRANTED
        assertEquals("Системное разрешение ACCESS_FINE_LOCATION", phase != "denied", fine)
        assertFalse("Нужен тестовый эмулятор без активной сессии", ApiClient.isLoggedIn())

        MockWebServer().use { server ->
            val fixture = TripFixture()
            server.dispatcher = fixture
            server.start(InetAddress.getByName("127.0.0.1"), 0)
            val base = "http://127.0.0.1:${server.port}"
            val previousBase = ApiClient.testBaseUrl
            val previousTimeout = ApiClient.testTimeoutMs
            // Только память процесса. При отзыве разрешения hold может завершиться без finally.
            val sessionToken = ApiClient::class.java.getDeclaredField("token").apply { isAccessible = true }
            val previousToken = ApiClient.currentToken()
            val mounted = mutableStateOf(false)
            val previousLocation = LocationPrefs.lastLat to LocationPrefs.lastLng
            var contentInstalled = false
            try {
                ApiClient.testBaseUrl = base
                ApiClient.testTimeoutMs = 5_000
                assertEquals("HTTP должен идти на MockWebServer", base, ApiClient.apiBase())
                assertEquals("WS должен идти на MockWebServer", "ws://127.0.0.1:${server.port}", ApiClient.wsBase())
                sessionToken.set(ApiClient, TOKEN)
                assertTrue(ApiClient.isCurrentSession(ApiClient.queueSessionGeneration()))
                instrumentation.runOnMainSync {
                    LocationPrefs.lastLat = if (fine) null else 52.73111
                    LocationPrefs.lastLng = if (fine) null else 58.45111
                    mounted.value = true
                }
                compose.setContent {
                    if (mounted.value) YuldashTheme {
                        CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                            InstantDriverTripScreen(
                                orderId = ORDER_ID,
                                onBack = {},
                                onFinished = {},
                                mapContent = { modifier -> Box(modifier) },
                            )
                        }
                    }
                }
                contentInstalled = true
                compose.waitUntil(timeoutMillis = 10_000) {
                    compose.onAllNodesWithText("Я на месте").fetchSemanticsNodes().isNotEmpty()
                }
                compose.onNodeWithText("Я на месте").assertIsDisplayed()

                val pid = Process.myPid()
                if (fine) {
                    assertTrue("Сокет активной поездки не получил тестовую авторизацию", fixture.auth.await(10, TimeUnit.SECONDS))
                    Log.i(TAG, "FINE_WAITING phase=$phase pid=$pid")
                    val expected = if (phase == "hold") 52.73384 to 58.46411 else 52.73284 to 58.46291
                    compose.waitUntil(timeoutMillis = 35_000) { fixture.hasLocation(expected) }
                    assertEquals("loc до auth", 0, fixture.preAuthLocationCount.get())
                    Log.i(TAG, "FINE_FRAME phase=$phase pid=$pid")
                    if (phase == "hold") {
                        Thread.sleep(45_000)
                        error("В фазе hold ожидалось завершение процесса после отзыва разрешения")
                    }
                } else {
                    Log.i(TAG, "DENIED_READY coarse=$coarse pid=$pid")
                    val observeUntil = SystemClock.elapsedRealtime() + 7_000L
                    compose.waitUntil(timeoutMillis = 9_000) {
                        assertTrue("Без FINE отправлен loc", fixture.locations.isEmpty())
                        SystemClock.elapsedRealtime() >= observeUntil
                    }
                    assertEquals("Без FINE открыт канал геолокации", 0, fixture.upgrades.get())
                    Log.i(TAG, "DENIED_NO_FRAME coarse=$coarse pid=$pid")
                }
            } finally {
                try {
                    instrumentation.runOnMainSync {
                        mounted.value = false
                        LocationPrefs.lastLat = previousLocation.first
                        LocationPrefs.lastLng = previousLocation.second
                    }
                    if (contentInstalled) compose.waitForIdle()
                } finally {
                    sessionToken.set(ApiClient, previousToken)
                    ApiClient.testTimeoutMs = previousTimeout
                    ApiClient.testBaseUrl = previousBase
                }
            }
        }
    }

    private class TripFixture : Dispatcher() {
        val auth = CountDownLatch(1)
        val locations = LinkedBlockingQueue<JSONObject>()
        val upgrades = AtomicInteger()
        val preAuthLocationCount = AtomicInteger()

        override fun dispatch(request: RecordedRequest): MockResponse = when {
            request.method == "GET" && request.path == "/instant/orders/$ORDER_ID" -> {
                if (request.getHeader("Authorization") == "Bearer $TOKEN") {
                    MockResponse().setHeader("Content-Type", "application/json").setBody(
                        """{"id":$ORDER_ID,"status":"accepted","role":"driver","driver_id":77,"passenger_id":91,
                            "from_lat":52.73,"from_lng":58.46,"to_lat":52.74,"to_lng":58.47,
                            "from_text":"Тестовая подача","to_text":"Тестовый финиш","category":"standard",
                            "payment_method":"cash","price_estimate":350,"distance_km":3.8,"eta_min":3.0}""",
                    )
                } else MockResponse().setResponseCode(401)
            }
            request.path == "/ws/instant/$ORDER_ID/location" -> {
                upgrades.incrementAndGet()
                MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
                    private var authorized = false

                    override fun onMessage(webSocket: WebSocket, text: String) {
                        val frame = JSONObject(text)
                        when (frame.optString("type")) {
                            "auth" -> if (frame.optString("token") == TOKEN) {
                                authorized = true
                                auth.countDown()
                            }
                            "loc" -> {
                                if (!authorized) preAuthLocationCount.incrementAndGet()
                                locations.offer(frame)
                            }
                        }
                    }

                    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                        webSocket.close(code, null)
                    }
                })
            }
            else -> MockResponse().setResponseCode(404)
        }

        fun hasLocation(expected: Pair<Double, Double>): Boolean = locations.any { frame ->
            abs(frame.optDouble("lat") - expected.first) < 0.00001 &&
                abs(frame.optDouble("lng") - expected.second) < 0.00001
        }
    }

    private companion object {
        const val TAG = "TaxiGeoDevice"
        const val ORDER_ID = 90_327
        const val TOKEN = "header.eyJzdWIiOiI3NyJ9.signature"
    }
}
