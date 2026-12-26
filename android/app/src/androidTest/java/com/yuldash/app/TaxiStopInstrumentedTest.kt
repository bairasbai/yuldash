package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.toInstantOrderDto
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.net.InetAddress
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

@RunWith(AndroidJUnit4::class)
class TaxiStopInstrumentedTest {
    @get:Rule
    val compose = createAndroidComposeRule<ComponentActivity>()

    @Test
    fun driverCanStartAndResumeWithTheConfirmedRevision() {
        check(!BuildConfig.YULDASH_NATIVE_QA_PINNED_API)
        ApiClient.init(InstrumentationRegistry.getInstrumentation().targetContext)
        check(!ApiClient.isLoggedIn())
        val previousBase = ApiClient.testBaseUrl
        val appearance = mutableStateOf(AppLanguage.Ru to false)
        val logout = CountDownLatch(1)
        MockWebServer().use { server ->
            var revision = 0
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    return when (request.requestUrl?.encodedPath) {
                        "/instant/orders/901/stop" -> {
                            val input = JSONObject(request.body.clone().readUtf8())
                            if (request.method != "PUT" || input.optInt("expected_stop_revision", -1) != revision ||
                                input.opt("standing") != (revision % 2 == 0)
                            ) return MockResponse().setResponseCode(409)
                            val standing = input.getBoolean("standing")
                            revision++
                            MockResponse().setBody(
                                """{"ok":true,"standing":$standing,"order":{"id":901,"role":"driver","status":"onboard",
                                   "driver_id":19,"standing":$standing,"stop_revision":$revision,"payment_method":"cash",
                                   "stops":[{"lat":54.75,"lng":56.02,"text":"Точка"}],"price_estimate":300}}"""
                            )
                        }
                        "/auth/logout" -> MockResponse().setBody("{}").also { logout.countDown() }
                        else -> MockResponse().setResponseCode(404)
                    }
                }
            }
            server.start(InetAddress.getByName("127.0.0.1"), 0)
            try {
                ApiClient.testBaseUrl = "http://127.0.0.1:${server.port}"
                ApiClient.saveToken("e30.eyJzdWIiOiIxOSJ9.fixture")
                val initial = JSONObject(
                    """{"id":901,"status":"onboard","role":"driver","driver_id":19,"standing":false,
                       "stop_revision":0,"stops":[{"lat":54.75,"lng":56.02,"text":"Точка"}],
                       "price_estimate":300,"payment_method":"cash"}"""
                ).toInstantOrderDto()
                compose.setContent {
                    val (language, dark) = appearance.value
                    CompositionLocalProvider(LocalAppLanguage provides language, LocalNightRide provides dark) {
                        YuldashTheme(darkTheme = dark) {
                            InstantDriverTripScreen(
                                orderId = initial.id, initialOrder = initial, observeRemote = false,
                                onBack = {}, onFinished = {}, mapContent = { Box(it) },
                            )
                        }
                    }
                }
                for (language in AppLanguage.entries) for (dark in listOf(false, true)) {
                    compose.runOnIdle { appearance.value = language to dark }
                    val ru = language == AppLanguage.Ru
                    val start = if (ru) "Стоим" else "Туҡтап торабыҙ"
                    val resume = if (ru) "Поехали" else "Киттек"
                    compose.onNodeWithText(start).assertIsDisplayed().performClick()
                    compose.waitUntil(12_000) { compose.onAllNodesWithText(resume).fetchSemanticsNodes().isNotEmpty() }
                    compose.onNodeWithText(resume).assertIsDisplayed().performClick()
                    compose.waitUntil(12_000) { compose.onAllNodesWithText(start).fetchSemanticsNodes().isNotEmpty() }
                }
                assertEquals(8, server.requestCount)
            } finally {
                try {
                    if (ApiClient.isLoggedIn()) {
                        ApiClient.logout()
                        check(logout.await(10, TimeUnit.SECONDS))
                    }
                } finally {
                    ApiClient.testBaseUrl = previousBase
                }
            }
        }
    }
}
