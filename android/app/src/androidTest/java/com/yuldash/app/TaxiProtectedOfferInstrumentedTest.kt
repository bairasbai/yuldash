package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.lifecycle.Lifecycle
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.data.ApiClient
import kotlinx.coroutines.runBlocking
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.net.InetAddress
import java.time.Instant
import java.util.Base64
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/** Production online controller, real Compose on Android, synthetic loopback-only API. */
@RunWith(AndroidJUnit4::class)
class TaxiProtectedOfferInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()
    private val online = mutableStateOf(true)
    private val opened = mutableStateOf<Int?>(null)
    private val writes = CopyOnWriteArrayList<String>()
    private val paymentRevisions = CopyOnWriteArrayList<String>()
    private val finishOldPaymentAck = CountDownLatch(1)
    private val acceptedRevisions = CopyOnWriteArrayList<String>()
    private val statusRevisions = CopyOnWriteArrayList<String>()
    private val currentOrderReads = java.util.concurrent.atomic.AtomicInteger()
    private val deadline = Instant.now().plusSeconds(180).toString()
    private val tripReads = AtomicInteger()
    private val tripReadSuccesses = AtomicInteger()
    private val releaseStartupRead = CountDownLatch(1)
    private val revisionA = "a".repeat(64)
    private val revisionB = "b".repeat(64)
    private val token = "fixture." + Base64.getUrlEncoder().withoutPadding().encodeToString(
        """{"sub":"9","sid":"${"c".repeat(64)}"}""".toByteArray(Charsets.UTF_8),
    ) + ".fixture"
    @Volatile private var revision = revisionA
    @Volatile private var committed = false
    @Volatile private var loseReply = false
    private lateinit var server: MockWebServer

    @Before fun setUp() {
        check(BuildConfig.DEBUG && !BuildConfig.YULDASH_NATIVE_QA_PINNED_API)
        check(BuildConfig.YULDASH_API_BASE_URL == "http://127.0.0.1:1")
        server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                if (request.getHeader("Authorization") != "Bearer $token") return json("{}", 401)
                val url = request.requestUrl ?: return json("{}", 400)
                val path = url.encodedPath
                if (request.method == "POST") writes.add(path)
                return when {
                    request.method == "GET" && path == "/instant/orders/73" -> when (tripReads.incrementAndGet()) {
                        1 -> if (releaseStartupRead.await(12, TimeUnit.SECONDS)) {
                            tripPayment("cash", revisionA)
                        } else json("{}", 503)
                        2 -> tripPayment("sbp", revisionB)
                        else -> json("{}", 503) // No later success may hide a stale overwrite.
                    }
                    request.method == "GET" && path == "/instant/orders/72" ->
                        json("""{"id":72,"driver_id":9,"role":"driver","status":"accepted","payment_method":"cash","payment_changed":true,"payment_change_revision":"$revisionA"}""")
                    request.method == "POST" && path == "/instant/orders/72/payment/ack/v2" -> {
                        val seen = JSONObject(request.body.readUtf8()).optString("revision")
                        paymentRevisions.add(seen)
                        when (seen) {
                            revisionA -> {
                                if (!finishOldPaymentAck.await(5, TimeUnit.SECONDS)) json("{}", 503)
                                else json("""{"acked":true,"payment_method":"cash"}""")
                            }
                            revisionB -> json("""{"acked":true,"payment_method":"sbp"}""")
                            else -> json("""{"detail":{"code":"taxi_payment_changed"}}""", 409)
                        }
                    }
                    request.method == "GET" && path == "/instant/driver/offer" ->
                        json("""{"offer":${if (committed) "null" else order(revision, false)},"blocked":""}""")
                    request.method == "GET" && path == "/instant/demand" -> json("""{"zones":[]}""")
                    request.method == "GET" && path == "/instant/driver/current-order" -> {
                        currentOrderReads.incrementAndGet()
                        json("""{"order_id":${if (committed) 71 else "null"}}""")
                    }
                    request.method == "GET" && path == "/instant/orders/71" && committed -> json(order(revision, true))
                    request.method == "GET" && path == "/instant/driver/accept-status/v2" -> {
                        val seen = url.queryParameter("offer_revision").orEmpty()
                        statusRevisions.add(seen)
                        val known = committed && seen == revision &&
                            url.queryParameter("offer_expires_at") == deadline &&
                            url.queryParameter("order_id") == "71"
                        if (loseReply) json("""{"detail":"temporarily unavailable"}""", 503)
                        else json("""{"state":"${if (known) "committed" else "unknown"}"}""")
                    }
                    request.method == "POST" && path == "/instant/orders/71/accept/v3" -> {
                        val body = JSONObject(request.body.readUtf8())
                        val seen = body.optString("offer_revision")
                        acceptedRevisions.add(seen)
                        if (seen != revision || body.optString("offer_expires_at") != deadline || committed) {
                            json("""{"detail":{"code":"taxi_offer_changed"}}""", 409)
                        } else {
                            committed = true
                            if (loseReply) MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE)
                            else json(order(seen, true))
                        }
                    }
                    else -> json("{}", 404)
                }
            }
        }
        server.start(InetAddress.getByName("127.0.0.1"), 0)
        compose.runOnUiThread {
            ApiClient.resetForTest()
            ApiClient.init(compose.activity.applicationContext)
            ApiClient.testBaseUrl = "http://127.0.0.1:${server.port}"
            ApiClient.testTimeoutMs = 1500
            ApiClient.saveToken(token)
            LocationPrefs.lastLat = null
            LocationPrefs.lastLng = null
            LocationPrefs.sharingEnabled = false
        }
    }

    @After fun tearDown() {
        finishOldPaymentAck.countDown()
        releaseStartupRead.countDown()
        compose.runOnUiThread {
            ApiClient.testTrace = null
            online.value = false
            ApiClient.logout()
            ApiClient.resetForTest()
            ApiClient.testTimeoutMs = null
        }
        if (::server.isInitialized) server.shutdown()
    }

    @Test fun russianLight() = replacement(AppLanguage.Ru, false)
    @Test fun russianDark() = replacement(AppLanguage.Ru, true)
    @Test fun bashkirLight() = replacement(AppLanguage.Ba, false)
    @Test fun bashkirDark() = replacement(AppLanguage.Ba, true)

    private fun replacement(language: AppLanguage, dark: Boolean) {
        mount(language, dark)
        awaitText("Пункт 101")
        revision = revisionB
        awaitText("Пункт 202")
        compose.onNodeWithText("Пункт 101").assertDoesNotExist()
        val accept = if (language == AppLanguage.Ba) "Ҡабул итеү" else "Принять"
        compose.onNodeWithText(accept).assertIsDisplayed().performClick()
        awaitText("Opened trip 71")
        assertEquals(listOf(revisionB), acceptedRevisions.toList())
        assertEquals(listOf("/instant/orders/71/accept/v3"), writes.toList())
    }

    @Test fun lostReplyReadsAssignmentWithoutSendingAnotherAccept() {
        loseReply = true
        mount(AppLanguage.Ru, false)
        awaitText("Пункт 101")
        compose.onNodeWithText("Принять").performClick()
        compose.waitUntil(20_000) { committed }
        awaitText("Проверить заказ")
        compose.onNodeWithText("Проверить заказ").assertIsDisplayed().performClick()
        awaitText("Opened trip 71")
        assertTrue(currentOrderReads.get() >= 2)
        assertTrue(statusRevisions.all { it == revisionA })
        assertEquals(listOf(revisionA), acceptedRevisions.toList())
        assertEquals(listOf("/instant/orders/71/accept/v3"), writes.toList())
    }

    @Test fun paymentRussianLight() = paymentReplacement(AppLanguage.Ru, false)
    @Test fun paymentRussianDark() = paymentReplacement(AppLanguage.Ru, true)
    @Test fun paymentBashkirLight() = paymentReplacement(AppLanguage.Ba, false)
    @Test fun paymentBashkirDark() = paymentReplacement(AppLanguage.Ba, true)

    private fun paymentReplacement(language: AppLanguage, dark: Boolean) {
        val generation = ApiClient.queueSessionGeneration()
        val first = runBlocking { ApiClient.getInstantOrder(72, generation).getOrThrow() }
        val second = first.copy(paymentChangeRevision = revisionB, paymentMethod = "sbp")
        val displayed = mutableStateOf(first)
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language, LocalNightRide provides dark) {
                YuldashTheme(darkTheme = dark) {
                    DriverPayMethodCard(displayed.value, tripGeneration = generation)
                }
            }
        }
        val ack = if (language == AppLanguage.Ba) "Аңланым" else "Понял"
        compose.onNodeWithText(ack).assertIsDisplayed().performClick()
        compose.waitUntil(5_000) { paymentRevisions.size == 1 }
        compose.runOnIdle { displayed.value = second }
        finishOldPaymentAck.countDown()
        compose.onNodeWithText(ack).assertIsDisplayed().assertIsEnabled().performClick()
        val refreshing = if (language == AppLanguage.Ba) "Түләү ысулын яңыртабыҙ…" else "Обновляем способ оплаты…"
        awaitText(refreshing)
        assertEquals(listOf(revisionA, revisionB), paymentRevisions.toList())
        assertEquals(List(2) { "/instant/orders/72/payment/ack/v2" }, writes.toList())
        compose.runOnIdle { displayed.value = second.copy(paymentChanged = false) }
        compose.onNodeWithText(ack).assertDoesNotExist()
    }

    @Test fun resumedReadKeepsNewPaymentWhenStartupReplyArrivesLate() {
        val scenario = compose.activityRule.scenario
        scenario.moveToState(Lifecycle.State.STARTED)
        compose.runOnUiThread {
            ApiClient.testTimeoutMs = 12_000
            ApiClient.testTrace = { event ->
                if (event.startsWith("ВЫШЛИ из вызова GET /instant/orders/73 успешно")) {
                    tripReadSuccesses.incrementAndGet()
                }
            }
        }
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru, LocalNightRide provides false) {
                YuldashTheme(darkTheme = false) {
                    InstantDriverTripScreen(73, onBack = {}, onFinished = {}, mapContent = { Box(it) })
                }
            }
        }
        compose.waitUntil(5_000) { tripReads.get() == 1 }
        scenario.moveToState(Lifecycle.State.RESUMED)
        awaitText("Переводом по СБП")
        assertEquals(1, tripReadSuccesses.get())
        releaseStartupRead.countDown()
        compose.waitUntil(5_000) { tripReadSuccesses.get() == 2 }
        // Another live poll can fail, but cannot accidentally restore the fresh snapshot.
        compose.waitUntil(8_000) { tripReads.get() >= 3 }
        compose.onNodeWithText("Переводом по СБП").assertIsDisplayed()
        compose.onNodeWithText("Наличными").assertDoesNotExist()
        assertTrue(writes.isEmpty())
    }

    private fun tripPayment(method: String, revision: String) = json(
        """{"id":73,"driver_id":9,"status":"accepted","role":"driver","price_estimate":250,
            "from_lat":54.735,"from_lng":55.958,"to_lat":54.751,"to_lng":56.001,
            "category":"standard","payment_method":"$method","payment_changed":true,
            "payment_change_revision":"$revision"}""",
    )

    private fun mount(language: AppLanguage, dark: Boolean) {
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language, LocalNightRide provides dark) {
                YuldashTheme(darkTheme = dark) {
                    val orderId = opened.value
                    if (orderId == null) {
                        InstantDriverOnlineController(online = online.value, mapContent = { Box(it) },
                            onOpenTrip = { opened.value = it })
                    } else {
                        androidx.compose.material3.Text("Opened trip $orderId")
                    }
                }
            }
        }
    }

    private fun awaitText(text: String) {
        compose.waitUntil(20_000) { compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty() }
    }

    private fun order(revision: String, assigned: Boolean): String =
        """{"id":71,"status":"${if (assigned) "accepted" else "offered"}","role":"driver",
            "offer_expires_at":"$deadline","accept_offer_revision":"$revision","accept_offer_proof":"${"d".repeat(64)}",
            "from_lat":54.735,"from_lng":55.958,"to_lat":54.751,"to_lng":56.001,
            "from_text":"Пункт ${if (revision == revisionA) "101" else "202"}","to_text":"Пункт назначения",
            "category":"standard","payment_method":"cash","price_estimate":250,
            "driver_id":${if (assigned) 9 else "null"}}"""

    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)
}
