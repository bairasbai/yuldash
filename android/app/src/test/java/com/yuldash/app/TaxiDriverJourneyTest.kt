package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.COMMAND_TEST_TOKEN
import com.yuldash.app.data.DriverAcceptAttemptStorage
import com.yuldash.app.data.DriverAcceptPending
import org.json.JSONObject
import okhttp3.mockwebserver.*
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import java.util.concurrent.CopyOnWriteArrayList

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiDriverJourneyTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var server: MockWebServer
    private val mounted = mutableStateOf(true)
    private val openedOrder = mutableStateOf<Int?>(null)
    private val writes = CopyOnWriteArrayList<String>()
    private val reads = CopyOnWriteArrayList<String>()
    private var returnedToLine = 0
    @Volatile private var loseAcceptReply = false
    @Volatile private var reviseAfterOldTap = false
    @Volatile private var revisedTerms = false
    private val revisionsSent = CopyOnWriteArrayList<String>()
    private val oldRevision = "a".repeat(64)
    private val newRevision = "b".repeat(64)
    private val offerProof = "c".repeat(64)
    private val offerStorage = object : DriverAcceptAttemptStorage {
        @Volatile private var item: DriverAcceptPending? = null
        override suspend fun pending() = item
        override fun ownsOnWire(item: DriverAcceptPending) = this.item == item
        override suspend fun reserve(item: DriverAcceptPending): Boolean {
            if (this.item != null) return false
            this.item = item
            return true
        }
        override suspend fun release(attempt: String): Boolean {
            if (item?.attempt != attempt) return false
            item = null
            return true
        }
    }
    @Volatile private var status = "offered"
    private val expiry = Instant.now().plusSeconds(600).toString()

    @Volatile private var hideAcceptEvidence = false

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken(COMMAND_TEST_TOKEN)
        LocationPrefs.lastLat = null
        LocationPrefs.lastLng = null
        LocationPrefs.sharingEnabled = false
        NavSignals.openTaxiReceipt.value = 0
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = request.requestUrl!!.encodedPath
                    if (request.method == "GET") reads.add(path)
                    return when {
                        path == "/instant/driver/offer" -> json("""{"offer":${if (status == "offered") order() else "null"},"blocked":""}""")
                        path == "/instant/demand" -> json("""{"zones":[]}""")
                        path == "/instant/driver/current-order" ->
                            json("""{"order_id":${if (status in listOf("accepted", "arriving", "onboard")) 71 else "null"}}""")
                        path == "/instant/driver/accept-status/v2" ->
                            if (hideAcceptEvidence) json("""{"detail":"temporarily unavailable"}""", 503)
                            else json("""{"state":"${if (status == "accepted") "committed" else "unknown"}"}""")
                        path == "/instant/orders/71/accept-retirement/v3" -> {
                            val body = JSONObject(request.body.readUtf8())
                            assertEquals(expiry, body.getString("offer_expires_at"))
                            assertEquals(oldRevision, body.getString("offer_revision"))
                            assertEquals(offerProof, body.getString("offer_proof"))
                            writes.add("retire")
                            json("""{"state":"retired"}""")
                        }
                        path == "/instant/orders/71" -> json(order())
                        request.method == "POST" && path in listOf("/instant/orders/71/accept/v3", "/instant/orders/71/arrived", "/instant/orders/71/onboard", "/instant/orders/71/done") -> {
                            assertEquals("Bearer $COMMAND_TEST_TOKEN", request.getHeader("Authorization"))
                            val action = if (path.endsWith("/accept/v3")) "accept" else path.substringAfterLast('/')
                            writes.add(action)
                            if (action == "accept") {
                                val body = JSONObject(request.body.readUtf8())
                                assertEquals(expiry, body.getString("offer_expires_at"))
                                val revision = body.getString("offer_revision")
                                revisionsSent.add(revision)
                                if (reviseAfterOldTap && revision == oldRevision) {
                                    revisedTerms = true
                                    return json("""{"detail":{"code":"taxi_offer_changed","ru":"Изменился","ba":"Үҙгәрҙе"}}""", 409)
                                }
                                assertEquals(if (revisedTerms) newRevision else oldRevision, revision)
                            }
                            val expected = mapOf("accept" to "offered", "arrived" to "accepted", "onboard" to "arriving", "done" to "onboard")
                            if (status != expected.getValue(action)) return json("{}", 409)
                            status = mapOf("accept" to "accepted", "arrived" to "arriving", "onboard" to "onboard", "done" to "done").getValue(action)
                            if (action == "accept" && loseAcceptReply) {
                                return MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
                            }
                            json(order())
                        }
                        else -> json("{}", 404)
                    }
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 1000
    }

    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        NavSignals.openTaxiReceipt.value = 0
        ApiClient.logout()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    @Test fun driverAcceptsArrivesBoardsAndFinishesThroughRealButtons() {
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Принять").performClick()
        finishTrip()
        assertEquals(listOf("accept", "arrived", "onboard", "done"), writes.toList())
    }

    @Test fun changedTermsAreRefreshedWithoutReplayingOldAccept() {
        reviseAfterOldTap = true
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Принять").performClick()
        waitForText("Новый адрес подачи")
        waitForText("Проверить заказ")
        assertEquals(listOf("accept"), writes.toList())
        compose.runOnIdle { assertNull(openedOrder.value) }
        compose.onNodeWithText("Проверить заказ").performClick()
        waitForText("Принять")
        assertEquals(listOf("accept", "retire"), writes.toList())
        compose.onAllNodesWithText("Новый адрес подачи").onFirst().assertExists()
        compose.onNodeWithText("Принять").performClick()
        finishTrip()
        assertEquals(listOf(oldRevision, newRevision), revisionsSent.toList())
        assertEquals(listOf("accept", "retire", "accept", "arrived", "onboard", "done"), writes.toList())
    }

    @Test fun visibleOfferContinuesPollingAndRefreshesSameDeadline() {
        mount()
        waitForText("Принять")
        revisedTerms = true
        waitForText("Новый адрес подачи")
        compose.onNodeWithText("Принять").performClick()
        finishTrip()
        assertEquals(listOf(newRevision), revisionsSent.toList())
    }

    @Test fun lostAcceptReplyChecksCurrentTripWithoutReplay() {
        loseAcceptReply = true
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Принять").performClick()
        waitForText("Проверить заказ")
        compose.runOnIdle { assertNull(openedOrder.value) }
        compose.onNodeWithText("Проверить заказ").performClick()
        waitForText("Я на месте")
        assertEquals(listOf("accept"), writes.toList())
        assertTrue(reads.count { it == "/instant/driver/current-order" } >= 2)
        compose.runOnIdle { assertEquals(71, openedOrder.value) }
    }

    @Test fun activeTripIsRecoveredEvenWhenPreviousAcceptEvidenceIsUnavailable() {
        loseAcceptReply = true
        hideAcceptEvidence = true
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Принять").performClick()
        waitForText("Проверить заказ")
        compose.runOnIdle { assertNull(openedOrder.value) }
        compose.onNodeWithText("Проверить заказ").performClick()
        waitForText("Я на месте")
        assertEquals(listOf("accept"), writes.toList())
        assertTrue(reads.count { it == "/instant/driver/current-order" } >= 2)
        compose.runOnIdle { assertEquals(71, openedOrder.value) }
    }

    @Test fun missingCurrentTripDoesNotUnlockNewOfferWithoutOldEvidence() {
        reviseAfterOldTap = true
        hideAcceptEvidence = true
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Принять").performClick()
        waitForText("Новый адрес подачи")
        waitForText("Проверить заказ")
        compose.onNodeWithText("Проверить заказ").performClick()
        compose.waitUntil(15_000) {
            reads.any { it == "/instant/driver/accept-status/v2" } &&
                reads.count { it == "/instant/driver/current-order" } >= 2
        }
        waitForText("Проверить заказ")
        compose.onAllNodesWithText("Принять").assertCountEquals(0)
        compose.runOnIdle { assertNull(openedOrder.value) }
        assertEquals(listOf("accept"), writes.toList())
    }

    private fun mount() {
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                val id = openedOrder.value
                if (id == null) {
                    InstantDriverOnlineController(online = true, mapContent = { Box(it) },
                        onOpenTrip = { openedOrder.value = it }, offerStorage = offerStorage)
                } else {
                    InstantDriverTripScreen(orderId = id, onBack = {},
                        onFinished = { returnedToLine++ }, mapContent = { Box(it) })
                }
            }
        }
    }

    private fun finishTrip() {
        waitForText("Я на месте")
        compose.runOnIdle { assertEquals(71, openedOrder.value) }
        assertTrue(reads.contains("/instant/orders/71"))
        compose.onNodeWithText("Я на месте").performClick()
        waitForText("Пассажир сел")
        compose.onNodeWithText("Пассажир сел").performClick()
        waitForText("Завершить поездку")
        compose.onNodeWithText("Завершить поездку").performClick()
        waitForText("Вернуться на линию")
        assertEquals("done", status)
        compose.onNodeWithText("Вернуться на линию").assertIsDisplayed().performClick()
        compose.runOnIdle { assertEquals(1, returnedToLine) }
    }

    private fun waitForText(label: String) {
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.mainClock.advanceTimeBy(100)
            compose.onAllNodesWithText(label).fetchSemanticsNodes().isNotEmpty()
        }
    }
    private fun order() = """{"id":71,"status":"$status","role":"driver","offer_expires_at":"$expiry","from_lat":54.735,"from_lng":55.958,"to_lat":54.751,"to_lng":56.001,"from_text":"${if (revisedTerms) "Новый адрес подачи" else "Пункт А"}","to_text":"Пункт Б","category":"standard","payment_method":"${if (revisedTerms) "sbp" else "cash"}","accept_offer_revision":"${if (revisedTerms) newRevision else oldRevision}","accept_offer_proof":"$offerProof","price_estimate":250,"price_final":250,"passenger_name":"Тестовый пассажир","driver_id":7}"""
    private fun json(body: String, code: Int = 200) = MockResponse().setResponseCode(code)
        .setHeader("Content-Type", "application/json").setBody(body)
}
