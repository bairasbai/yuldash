package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.graphics.asAndroidBitmap
import androidx.compose.ui.test.ComposeTimeoutException
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.captureToImage
import androidx.compose.ui.test.hasScrollToNodeAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.URI
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

@RunWith(AndroidJUnit4::class)
class DriverTaxiFeeHistoryInstrumentedTest {
    @get:Rule
    val compose = createAndroidComposeRule<ComponentActivity>()

    private data class Ride(
        val id: Int,
        val status: String,
        val ru: String,
        val ba: String,
    ) {
        fun route() = "Пункт ${id} → Пункт Б"
        fun label(language: AppLanguage) = if (language == AppLanguage.Ru) ru else ba

        fun response() = JSONObject().apply {
            val writtenOff = status == "void"
            put("order_id", id)
            put("done_at", "2026-12-28T10:00:00Z")
            put("from", "Пункт ${id}")
            put("to", "Пункт Б")
            put("price", 317)
            put("fee_kop", if (writtenOff) 0 else 1250)
            put("net_kop", if (writtenOff) 0 else 30450)
            put("unpaid_confirmed", writtenOff)
            put("paid", !writtenOff)
            put("fee_status", status)
            put("payment_method", "cash")
        }
    }

    @Test
    fun distinctFeeStatesAndReceiptActionMatchTheSameRide() {
        assumeTrue(InstrumentationRegistry.getArguments().getString("driverFeeHistory") == "local")
        check(BuildConfig.YULDASH_NATIVE_QA_PINNED_API)
        check(BuildConfig.YULDASH_API_BASE_URL == "http://127.0.0.1:8000")
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        ApiClient.init(context)
        check(!ApiClient.isLoggedIn())

        val rides = listOf(
            Ride(7101, "unpaid", "Комиссия не оплачена", "Комиссия түләнмәгән"),
            Ride(7102, "pending", "Оплату проверяем", "Түләүҙе тикшерәбеҙ"),
            Ride(7103, "paid", "Комиссия оплачена", "Комиссия түләнгән"),
            Ride(7104, "void", "Комиссия списана", "Комиссия һүндерелгән"),
        )
        val history = JSONObject()
            .put("rides", JSONArray(rides.map { it.response() }))
            .put("total_price", 951)
            .put("total_fee_kop", 3750)
            .put("total_net_kop", 91350)
        val historyEntered = AtomicBoolean()
        val receiptEntered = AtomicBoolean()
        val unexpectedRequest = AtomicReference<String?>(null)
        val originalTrace = ApiClient.testTrace
        val originalTimeout = ApiClient.testTimeoutMs
        val fetched = CountDownLatch(1)
        val receiptRead = CountDownLatch(1)
        val signedOut = CountDownLatch(1)
        val mode = mutableStateOf(AppLanguage.Ru to false)
        val openedReceipt = mutableStateOf<Int?>(null)
        MockWebServer().use { server ->
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val url = request.requestUrl
                    if (url == null || request.getHeader("Host") != "127.0.0.1:8000") {
                        unexpectedRequest.set("Fixture received an unexpected loopback address")
                        return MockResponse().setResponseCode(400)
                    }
                    return when (request.method to url.encodedPath) {
                        "GET" to "/fixture-ready" -> MockResponse().setResponseCode(204)
                        "GET" to "/driver/taxi-rides" -> {
                            fetched.countDown()
                            MockResponse().setHeader("Content-Type", "application/json").setBody(history.toString())
                        }
                        "GET" to "/instant/orders/7104/receipt" -> {
                            receiptRead.countDown()
                            MockResponse().setHeader("Content-Type", "application/json").setBody(
                                """{"order_id":7104,"role":"driver","from_text":"Пункт 7104","to_text":"Пункт Б",
                                   "done_at":"2026-12-28T10:00:00Z","payment_method":"cash","paid":false,
                                   "amount":317,"amount_kop":31700,"price_kop":31700,"unpaid_confirmed":true,
                                   "driver_fee_kop":0,"driver_net_kop":0,"driver_gross_kop":31700}""",
                            )
                        }
                        "POST" to "/auth/logout" -> MockResponse().setBody("{}").also { signedOut.countDown() }
                        else -> {
                            unexpectedRequest.set("Fixture received an unexpected method or path")
                            MockResponse().setResponseCode(404)
                        }
                    }
                }
            }
            server.start(InetAddress.getByName("127.0.0.1"), 8000)
            val probe = URI("http://127.0.0.1:8000/fixture-ready").toURL().openConnection() as HttpURLConnection
            try {
                probe.connectTimeout = 3_000
                probe.readTimeout = 3_000
                probe.instanceFollowRedirects = false
                assertEquals("The in-guest Android HTTP client must reach the fixture", 204, probe.responseCode)
            } finally {
                probe.disconnect()
            }

            fun awaitRequest(signal: CountDownLatch, entered: AtomicBoolean, resource: String) {
                try {
                    compose.waitUntil(15_000) { signal.count == 0L || unexpectedRequest.get() != null }
                } catch (failure: ComposeTimeoutException) {
                    throw AssertionError(
                        "$resource did not reach the fixture: API call entered=${entered.get()}, " +
                            "HTTP requests after the probe=${server.requestCount - 1}",
                        failure,
                    )
                }
                check(signal.count == 0L) { "${unexpectedRequest.get()} while waiting for $resource" }
            }

            ApiClient.testTimeoutMs = 5_000
            ApiClient.testTrace = { event ->
                when {
                    event.startsWith("вошли в вызов GET /driver/taxi-rides?") -> historyEntered.set(true)
                    event == "вошли в вызов GET /instant/orders/7104/receipt" -> receiptEntered.set(true)
                }
            }
            try {
                ApiClient.saveToken("e30.eyJzdWIiOiIxOSJ9.fixture")
                compose.setContent {
                    val (language, dark) = mode.value
                    CompositionLocalProvider(LocalAppLanguage provides language, LocalNightRide provides dark) {
                        YuldashTheme(darkTheme = dark) {
                            val orderId = openedReceipt.value
                            if (orderId == null) {
                                DriverTaxiRidesScreen(onBack = {}, onOpenReceipt = { openedReceipt.value = it })
                            } else {
                                TaxiReceiptScreen(orderId = orderId, onBack = { openedReceipt.value = null })
                            }
                        }
                    }
                }

                awaitRequest(fetched, historyEntered, "Driver history")
                compose.waitUntil(15_000) {
                    compose.onAllNodes(hasText(rides.first().route())).fetchSemanticsNodes().isNotEmpty()
                }
                val list = compose.onNode(hasScrollToNodeAction())
                for (language in AppLanguage.entries) for (dark in listOf(false, true)) {
                    compose.runOnIdle { mode.value = language to dark }
                    for (ride in rides) {
                        val route = hasText(ride.route())
                        list.performScrollToNode(route)
                        val otherLabels = rides.filter { it != ride }.map { hasText(it.label(language)) }
                        val correctRow = otherLabels.fold(route and hasText(ride.label(language))) { matcher, other ->
                            matcher and !other
                        }
                        compose.onNode(correctRow).assertIsDisplayed()
                    }

                    val themeName = if (dark) "dark" else "light"
                    val captures = File(context.getExternalFilesDir("Pictures"), "neon263").apply { mkdirs() }
                    File(captures, "commission-${language.name.lowercase()}-$themeName.png").outputStream().use {
                        compose.onRoot().captureToImage().asAndroidBitmap().compress(android.graphics.Bitmap.CompressFormat.PNG, 100, it)
                    }
                }
                compose.onNode(hasText(rides.last().route())).performClick()
                compose.runOnIdle { assertEquals(rides.last().id, openedReceipt.value) }
                awaitRequest(receiptRead, receiptEntered, "Receipt 7104")
                val receiptOrigin = hasText("Пункт 7104")
                compose.waitUntil(15_000) { compose.onAllNodes(receiptOrigin).fetchSemanticsNodes().isNotEmpty() }
                compose.onNode(receiptOrigin).assertIsDisplayed()
            } finally {
                try {
                    if (ApiClient.isLoggedIn()) {
                        ApiClient.logout()
                        signedOut.await(10, TimeUnit.SECONDS)
                    }
                } finally {
                    ApiClient.testTrace = originalTrace
                    ApiClient.testTimeoutMs = originalTimeout
                }
            }
        }
    }
}
