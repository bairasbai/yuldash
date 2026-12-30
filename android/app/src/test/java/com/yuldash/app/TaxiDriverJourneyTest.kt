package com.yuldash.app

import android.app.Application
import android.content.Context
import android.location.Location
import android.location.LocationManager
import android.os.Looper
import android.os.SystemClock
import androidx.compose.foundation.layout.Box
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.TextField
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.unit.Density
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import okhttp3.mockwebserver.*
import org.json.JSONObject
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast
import java.time.Instant
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiDriverJourneyTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var server: MockWebServer
    private val mounted = mutableStateOf(true)
    private val openedOrder = mutableStateOf<Int?>(null)
    private val online = mutableStateOf(true)
    @Volatile private var offerReply: (() -> MockResponse)? = null
    @Volatile private var declineReply: (() -> MockResponse)? = null
    private val declines = CopyOnWriteArrayList<JSONObject>()
    @Volatile private var presenceReply: (() -> MockResponse)? = null
    @Volatile private var presenceCode = 200
    private val presenceRequests = CopyOnWriteArrayList<RecordedRequest>()
    private val offerAuthorizations = CopyOnWriteArrayList<String>()
    private val writes = CopyOnWriteArrayList<String>()
    private val reads = CopyOnWriteArrayList<String>()
    @Volatile private var detailReply: (() -> MockResponse)? = null
    @Volatile private var destinationReply: (() -> MockResponse)? = null
    @Volatile private var cancelReply: (() -> MockResponse)? = null
    @Volatile private var arrivalReply: (() -> MockResponse)? = null
    private val arrivals = CopyOnWriteArrayList<JSONObject>()
    @Volatile private var returnedToLine = 0
    private var rejectFirst = false
    private val driverToken = "header.eyJzdWIiOiI5In0.signature"
    @Volatile private var loseAccept = false
    @Volatile private var assignmentCode = 200
    @Volatile private var assignmentId = 71
    @Volatile private var delayedAccept = false
    @Volatile private var malformedAccept = false
    @Volatile private var savedAtAccept: Int? = null
    private var pickupPending = false
    @Volatile private var status = "offered"
    private val expiry = Instant.now().plusSeconds(600).toString()

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken(driverToken)
        LocationPrefs.lastLat = null
        LocationPrefs.lastLng = null
        LocationPrefs.sharingEnabled = false
        NavSignals.openTaxiReceipt.value = 0
        ShadowToast.reset()
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = request.requestUrl!!.encodedPath
                    if (request.method == "GET") reads.add(path)
                    return when {
                        path == "/instant/driver/offer" -> {
                            request.getHeader("Authorization")?.let(offerAuthorizations::add)
                            offerReply?.invoke()
                                ?: json("""{"offer":${if (status == "offered") order() else "null"},"blocked":""}""")
                        }
                        path == "/instant/presence" -> {
                            presenceRequests.add(request)
                            presenceReply?.invoke() ?: json("""{"ok":true}""", presenceCode)
                        }
                        path == "/instant/demand" -> json("""{"zones":[]}""")
                        path == "/instant/orders/71" -> detailReply?.invoke() ?: json(order())
                        request.method == "POST" && path == "/instant/orders/71/destination/ack" -> {
                            assertEquals("Bearer $driverToken", request.getHeader("Authorization"))
                            assertEquals(1, JSONObject(request.body.readUtf8()).getInt("destination_changes"))
                            writes.add("destination/ack")
                            checkNotNull(destinationReply).invoke()
                        }
                        request.method == "POST" && path in listOf("/instant/orders/71/decline", "/instant/orders/71/decline-reason") -> {
                            declines.add(JSONObject(request.body.readUtf8()))
                            writes.add(path.substringAfterLast('/'))
                            if (path.endsWith("/decline")) declineReply?.invoke() ?: json(released)
                            else json("""{"recorded":true}""")
                        }
                        request.method == "POST" && path == "/instant/orders/71/cancel" -> {
                            assertEquals("Bearer $driverToken", request.getHeader("Authorization"))
                            writes.add(org.json.JSONObject(request.body.readUtf8()).getString("reason"))
                            cancelReply?.invoke() ?: json("{}", 409)
                        }
                        path == "/instant/driver/assignment" ->
                            json("""{"order_id":${if (status == "accepted") assignmentId.toString() else "null"}}""", assignmentCode)
                        request.method == "POST" && path in listOf("/instant/orders/71/accept", "/instant/orders/71/arrived", "/instant/orders/71/onboard", "/instant/orders/71/done") -> {
                            assertEquals("Bearer $driverToken", request.getHeader("Authorization"))
                            writes.add(path.substringAfterLast('/'))
                            if (rejectFirst && writes.size == 1) return json(
                                """{"detail":{"ru":"Тестовый отказ принятия","ba":"Һынау","code":"pickup_position_unavailable"}}""", 503)
                            val action = writes.last()
                            if (action == "arrived") {
                                arrivals.add(JSONObject(request.body.readUtf8()))
                                arrivalReply?.let { return it() }
                            }
                            if (action == "accept") {
                                savedAtAccept = ApiClient.recoverableTaxiDriverOrder(ApiClient.queueSessionGeneration())
                                if (delayedAccept) return json("{}", 503)
                            }
                            val expected = mapOf("accept" to "offered", "arrived" to "accepted", "onboard" to "arriving", "done" to "onboard")
                            if (status != expected.getValue(action)) return json("{}", 409)
                            status = mapOf("accept" to "accepted", "arrived" to "arriving", "onboard" to "onboard", "done" to "done").getValue(action)
                            if (loseAccept && action == "accept") return MockResponse().setSocketPolicy(
                                okhttp3.mockwebserver.SocketPolicy.DISCONNECT_AFTER_REQUEST)
                            if (malformedAccept && action == "accept") return json("""{"id":71}""")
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
        ApiClient.testRetryTimeoutMs = null
        server.shutdown()
    }

    @Test fun unverifiedSuccessAndConflictingDetailKeepManualCheckAfterReentry() {
        malformedAccept = true
        detailReply = { json("{}", 403) }
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Принять").performClick()
        waitForText("Повторить")
        compose.onNodeWithText("Назад").performClick()
        waitForText("Открыть поездку")
        compose.runOnIdle { mounted.value = false }
        compose.waitForIdle()
        detailReply = null
        compose.runOnIdle { mounted.value = true }
        waitForText("Открыть поездку")
        compose.runOnIdle { assertNull(openedOrder.value) }
        compose.onNodeWithText("Открыть поездку").performClick()
        waitForText("Я на месте")
        assertEquals(2, reads.count { it == "/instant/driver/assignment" })
        assertEquals(listOf("accept"), writes.toList())
    }

    @Test fun lostAcceptReplyOnlyRetriesAssignmentRead() {
        loseAccept = true
        assignmentCode = 503
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Принять").performClick()
        waitForText("Повторить")
        compose.onNodeWithText("Принять").assertDoesNotExist()
        assertEquals("accepted", status)
        assertEquals(1, reads.count { it == "/instant/driver/assignment" })
        assignmentCode = 200
        compose.onNodeWithText("Повторить").performClick()
        waitForText("Я на месте")
        compose.runOnIdle { assertEquals(71, openedOrder.value) }
        assertEquals(2, reads.count { it == "/instant/driver/assignment" })
        assertTrue(reads.contains("/instant/orders/71"))
        assertEquals(listOf("accept"), writes.toList())
    }

    @Test fun lostAcceptReplyKeepsRetryAboveZoneSheet() {
        loseAccept = true
        assignmentCode = 503
        mount(zoneSheetOpen = true)
        val draft = "Баймак"
        compose.onNode(hasSetTextAction()).performTextInput(draft)
        val inDialog = hasAnyAncestor(isDialog())

        waitForText("Принять")
        compose.onNode(hasText("Принять") and inDialog).assertIsDisplayed().performClick()
        waitForText("Повторить")
        compose.onNode(hasText("Повторить") and inDialog).assertIsDisplayed().performClick()
        waitForText("Повторить")
        assertEquals(2, reads.count { it == "/instant/driver/assignment" })
        compose.onNode(hasText("Назад") and inDialog).performClick()

        waitForText("Открыть поездку")
        compose.onNodeWithText(draft).assertExists()
        assignmentCode = 200
        compose.onNode(hasText("Открыть поездку") and inDialog).assertIsDisplayed().performClick()
        waitForText("Я на месте")
        compose.runOnIdle { assertEquals(71, openedOrder.value) }
        assertEquals(3, reads.count { it == "/instant/driver/assignment" })
        assertEquals(listOf("accept"), writes.toList())
    }

    @Test fun earlyEmptyAssignmentPreservesHintForLateAcceptanceOnColdRead() {
        delayedAccept = true
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Принять").performClick()
        waitForText("Повторить")
        compose.runOnIdle { mounted.value = false }
        assertEquals(71, savedAtAccept)
        val generation = ApiClient.queueSessionGeneration()
        assertEquals(71, ApiClient.recoverableTaxiDriverOrder(generation))
        kotlinx.coroutines.runBlocking {
            val pending = readColdTaxi(generation, 9, embeddedTaxi = true)
            assertNull(pending.destination)
            assertTrue(pending.retry)
            status = "accepted"
            assertEquals(ColdTaxiDestination(Screen.InstantDriverTrip, 71),
                readColdTaxi(generation, 9, embeddedTaxi = true).destination)
        }
        assertEquals(listOf("accept"), writes.toList())
    }

    @Test fun lostAcceptNeverOpensAnotherOfferOrAnotherDriver() {
        loseAccept = true
        assignmentId = 72
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Принять").performClick()
        waitForText("Повторить")
        assertFalse(reads.contains("/instant/orders/72"))
        assignmentId = 71
        detailReply = { json(order().replace("\"driver_id\":9", "\"driver_id\":10")) }
        compose.onNodeWithText("Повторить").performClick()
        advanceUntil { reads.contains("/instant/orders/71") }
        waitForText("Повторить")
        compose.runOnIdle { assertNull(openedOrder.value) }
        compose.onNodeWithText("Принять").assertDoesNotExist()
        assertEquals(listOf("accept"), writes.toList())
    }

    @Test fun missingAssignmentApiRecoversSavedOfferByVerifiedDetail() {
        loseAccept = true
        assignmentCode = 404
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Принять").performClick()
        waitForText("Я на месте")
        compose.runOnIdle { assertEquals(71, openedOrder.value) }
        assertEquals(1, reads.count { it == "/instant/driver/assignment" })
        assertTrue(reads.count { it == "/instant/orders/71" } >= 2)
        assertEquals(listOf("accept"), writes.toList())
    }

    @Test fun detailForAnotherOrderCannotExposeActions() =
        rejectDetail { it.replace("\"id\":71", "\"id\":72") }

    @Test fun detailForAnotherDriverCannotExposeActions() =
        rejectDetail { it.replace("\"driver_id\":9", "\"driver_id\":10") }

    @Test fun passengerDetailCannotExposeDriverActions() =
        rejectDetail { it.replace("\"role\":\"driver\"", "\"role\":\"passenger\"") }

    private fun rejectDetail(change: (String) -> String) {
        status = "accepted"
        openedOrder.value = 71
        detailReply = { json(change(order())) }
        mount()
        waitForText("Повторить")
        compose.onNodeWithText("Я на месте").assertDoesNotExist()
        detailReply = null
        compose.onNodeWithText("Повторить").performClick()
        waitForText("Я на месте")
        assertTrue(writes.isEmpty())
    }

    @Test fun wrongOwnerDuringPollingRemovesPreviouslyAvailableAction() {
        status = "accepted"
        openedOrder.value = 71
        mount()
        waitForText("Я на месте")
        detailReply = { json(order().replace("\"driver_id\":9", "\"driver_id\":10")) }
        advanceUntil { reads.count { it == "/instant/orders/71" } >= 2 }
        waitForText("Повторить")
        compose.onNodeWithText("Я на месте").assertDoesNotExist()
        assertTrue(writes.isEmpty())
    }

    @Test fun timeoutAllowsManualDetailRetry() = retryDetail(408)
    @Test fun rateLimitAllowsManualDetailRetry() = retryDetail(429)

    private fun retryDetail(code: Int) {
        status = "accepted"
        openedOrder.value = 71
        detailReply = { json("{}", code) }
        mount()
        waitForText("Повторить")
        compose.onNodeWithText("Заказ не найден").assertDoesNotExist()
        assertEquals(1, reads.count { it == "/instant/orders/71" })
        detailReply = null
        compose.onNodeWithText("Повторить").performClick()
        waitForText("Я на месте")
        assertEquals(2, reads.count { it == "/instant/orders/71" })
        assertTrue(writes.isEmpty())
    }

    private fun cancelTrip(reply: () -> MockResponse) {
        status = "accepted"
        openedOrder.value = 71
        cancelReply = reply
        mount()
        waitForText("Я на месте")
        compose.onNodeWithText("Отменить заказ").performScrollTo().performClick()
        compose.onNodeWithText("Отменить поездку").assertIsEnabled().performClick()
    }

    private val released = """{"id":71,"role":"driver","status":"cancelled","driver_released":true,"from_text":"","to_text":""}"""

    @Test fun driverCancelConfirmedReturnsToLineWithoutSecondRequest() {
        cancelTrip { json(released) }
        advanceUntil { returnedToLine == 1 }
        compose.onNodeWithText("Я на месте").assertDoesNotExist()
        assertFalse("/instant/driver/assignment" in reads)
        assertEquals(listOf("driver_cancel"), writes.toList())
    }

    @Test fun driverCancelLostReplyKeepsTripUntilReleaseConfirmed() {
        ApiClient.testTimeoutMs = null
        ApiClient.testRetryTimeoutMs = 1000
        assignmentCode = 503
        cancelTrip {
            status = "expired"
            detailReply = { json("{}", 403) }
            MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
        }
        advanceUntil { "/instant/driver/assignment" in reads }
        compose.onNodeWithText("Я на месте").assertExists()
        compose.onNodeWithText("Отменить заказ").assertIsNotEnabled()
        assertEquals(0, returnedToLine)
        assignmentCode = 200
        advanceUntil { returnedToLine == 1 }
        assertTrue(reads.count { it == "/instant/orders/71" } >= 2)
        compose.onNodeWithText("Я на месте").assertDoesNotExist()
        assertEquals(listOf("driver_cancel"), writes.toList())
    }

    @Test fun driverCancelMalformedReleaseAndForbiddenDetailKeepCurrentAssignment() {
        cancelTrip {
            detailReply = { json("{}", 403) }
            json(released.replace("cancelled", "accepted"))
        }
        advanceUntil { reads.count { it == "/instant/driver/assignment" } >= 2 }
        compose.onNodeWithText("Я на месте").assertExists()
        compose.onNodeWithText("Отменить заказ").assertIsNotEnabled()
        assertEquals(0, returnedToLine)
        detailReply = null
        advanceUntil { compose.onAllNodes(hasText("Отменить заказ") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Я на месте").assertIsEnabled()
        assertEquals(listOf("driver_cancel"), writes.toList())
    }

    @Test fun fastVerifiedArrivalDoesNotTurnTheSecondTapIntoBoarding() = checkArrivalDoubleTap(verified = true)

    @Test fun fastUnverifiedArrivalKeepsLocationCheckSeparateFromTheSecondTap() = checkArrivalDoubleTap(verified = false)

    private fun checkArrivalDoubleTap(verified: Boolean) {
        status = "accepted"
        openedOrder.value = 71
        arrivalReply = {
            status = "arriving"
            val snapshot = JSONObject(order())
            if (verified) snapshot.put("waiting_started_at", Instant.now().toString())
            json(snapshot.toString())
        }
        mount()
        waitForText("Я на месте")
        val board = compose.onNodeWithText("Пассажир сел")
        compose.mainClock.autoAdvance = false
        try {
            compose.onNodeWithText("Я на месте").performClick()
            compose.waitUntil(15_000) {
                Shadows.shadowOf(Looper.getMainLooper()).idle()
                compose.mainClock.advanceTimeBy(2, ignoreFrameDuration = true)
                compose.onAllNodesWithText("Пассажир сел").fetchSemanticsNodes().isNotEmpty()
            }
            board.assertIsDisplayed().assertIsNotEnabled()
            if (!verified) compose.onNodeWithText("Проверить местоположение").assertIsEnabled()
            board.performTouchInput { click() }
            compose.mainClock.advanceTimeBy(android.view.ViewConfiguration.getDoubleTapTimeout().toLong() + 32L)
            board.assertIsDisplayed().assertIsEnabled()
            assertEquals(listOf("arrived"), writes.toList())
        } finally {
            compose.mainClock.autoAdvance = true
        }
        board.performClick()
        waitForText("Завершить поездку")
        assertEquals(listOf("arrived", "onboard"), writes.toList())
    }

    @Test fun arrivalWithoutGpsAllowsBoardingAndAnIndependentLocationCheck() {
        status = "accepted"
        openedOrder.value = 71
        detailReply = { json(JSONObject(order()).put("reassigns", 2).put("no_show_at", "2020-01-01T00:00:00Z").toString()) }
        arrivalReply = {
            status = "arriving"
            checkNotNull(detailReply).invoke()
        }
        mount()
        waitForText("Я на месте")
        compose.onNodeWithText("Я на месте").performClick()
        waitForText("Пассажир сел")
        waitForBoarding()
        compose.onNodeWithText("Проверь местоположение, чтобы начать ожидание.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Пассажир не вышел").assertDoesNotExist()
        compose.onNodeWithText("Проверить местоположение").performScrollTo().assertIsEnabled().performClick()
        waitForText("Не получилось подтвердить местоположение")
        assertEquals(2, arrivals.size)
        for (body in arrivals) {
            assertEquals(1, body.length())
            assertEquals(2, body.getInt("reassigns"))
        }
        compose.onNodeWithText("Пассажир сел").assertIsEnabled().performClick()
        waitForText("Завершить поездку")
        assertEquals(listOf("arrived", "arrived", "onboard"), writes.toList())
    }

    @Test fun rejectedArrivalRemainsVisibleAfterReadingTheSameAcceptedOrder() {
        assertArrivalRejectionSurvivesRead("accepted", "Я на месте")
    }

    @Test fun rejectedPickupCheckRemainsVisibleAfterReadingTheSameUnconfirmedArrival() {
        assertArrivalRejectionSurvivesRead("arriving", "Проверить местоположение")
    }

    private fun assertArrivalRejectionSurvivesRead(initialStatus: String, action: String) {
        val message = "Ты ещё не на месте подачи — ожидание начнётся, когда подъедешь"
        val updatedPassenger = "Пассажир из повторной сверки"
        status = initialStatus
        openedOrder.value = 71
        detailReply = {
            val detail = JSONObject(order())
            if ("arrived" in writes) detail.put("passenger_name", updatedPassenger)
            json(detail.toString())
        }
        arrivalReply = { json(JSONObject().put("detail", message).toString(), 409) }
        mount()
        waitForText(action)
        val arrivalAction = compose.onNodeWithText(action)
        if (initialStatus == "arriving") arrivalAction.performScrollTo()
        arrivalAction.assertIsDisplayed().assertIsEnabled().performClick()

        waitForText(updatedPassenger)
        compose.onNodeWithText(message).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText(action).assertIsEnabled()
        assertEquals(listOf("arrived"), writes.toList())
    }

    @Test fun lostArrivalReplyIsReconciledByReadingTheOrderWithoutASecondPost() {
        status = "accepted"
        openedOrder.value = 71
        arrivalReply = {
            status = "arriving"
            MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
        }
        mount(AppLanguage.Ba)
        waitForText("Мин урында")
        compose.onNodeWithText("Мин урында").performClick()
        waitForText("Пассажир ултырҙы")
        compose.onNodeWithText("Урынды тикшерергә").performScrollTo().assertIsEnabled()
        compose.onNodeWithText("Сәфәрҙе яңыртып булманы. Селтәрҙе тикшереп ҡабатла.").assertDoesNotExist()
        compose.onNodeWithText("Мин урында").assertDoesNotExist()
        assertEquals(listOf("arrived"), writes.toList())
        assertTrue(reads.count { it == "/instant/orders/71" } >= 2)
    }

    @Test fun liveGpsAfterArrivalStartsTheServerTimerAndKeepsBoardingAvailable() {
        val app = ApplicationProvider.getApplicationContext<Application>()
        val locations = Shadows.shadowOf(requireNotNull(app.getSystemService(LocationManager::class.java)))
        Shadows.shadowOf(app).grantPermissions(android.Manifest.permission.ACCESS_FINE_LOCATION)
        locations.setProviderEnabled(LocationManager.GPS_PROVIDER, true)
        locations.setProviderEnabled(LocationManager.NETWORK_PROVIDER, true)
        status = "arriving"
        openedOrder.value = 71
        val started = Instant.now().toString()
        arrivalReply = {
            detailReply = { json(JSONObject(order()).put("waiting_started_at", started).toString()) }
            checkNotNull(detailReply).invoke()
        }
        mount()
        waitForText("Проверить местоположение")
        val measured = System.currentTimeMillis() - 2_000L
        compose.runOnIdle {
            val listener = locations.getLocationUpdateListeners(LocationManager.GPS_PROVIDER).single()
            fun reading(provider: String, timeMs: Long) = Location(provider).apply {
                latitude = 54.735
                longitude = 55.958
                accuracy = 8f
                time = timeMs
                elapsedRealtimeNanos = SystemClock.elapsedRealtimeNanos()
            }
            listener.onLocationChanged(reading(LocationManager.GPS_PROVIDER, measured))
            listener.onLocationChanged(reading(LocationManager.NETWORK_PROVIDER, measured + 1_000))
        }
        compose.onNodeWithText("Проверить местоположение").performScrollTo().performClick()
        advanceUntil { compose.onAllNodesWithText("Бесплатное ожидание", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Проверить местоположение").assertDoesNotExist()
        compose.onNodeWithText("Пассажир сел").assertIsEnabled()
        assertEquals("arrived", writes.single())
        assertEquals(Instant.ofEpochMilli(measured).toString(), arrivals.single().getString("measured_at"))
    }

    @Test fun driverCancelNoShowDisplaysOwnFinalOrder() {
        status = "arriving"
        openedOrder.value = 71
        detailReply = { json(order().dropLast(1) + ""","waiting_started_at":"2019-12-31T23:52:00Z","no_show_at":"2020-01-01T00:00:00"}""") }
        cancelReply = {
            status = "cancelled"
            json(order().dropLast(1) + ""","no_show":true}""")
        }
        mount()
        waitForText("Пассажир не вышел")
        compose.onNodeWithText("Пассажир не вышел").performScrollTo().performClick()
        compose.onNodeWithText("Да, не вышел").performClick()
        waitForText("Вернуться на линию")
        compose.onNodeWithText("Пассажир не вышел").assertExists()
        compose.onNodeWithText("Заказ закрыт · Заказ № 71").assertExists()
        assertEquals(0, returnedToLine)
        compose.onNodeWithText("Вернуться на линию").performClick()
        assertEquals(1, returnedToLine)
        assertEquals(listOf("no_show"), writes.toList())
    }

    @Test fun driverCancelRejectsForeignOrIncompleteRelease() {
        val generation = ApiClient.queueSessionGeneration()
        for (invalid in listOf(
            released.replace("71", "72"),
            released.replace("driver\"", "passenger\""),
            released.replace("cancelled", "accepted"),
            released.replace("true", "\"true\""),
            released.replace("\"from_text\":\"\"", "\"from_text\":\"Пункт А\""),
            released.replace(",\"to_text\":\"\"", ""),
            released.dropLast(1) + ""","driver_id":9}""",
        )) {
            cancelReply = { json(invalid) }
            val result = kotlinx.coroutines.runBlocking {
                ApiClient.instantCancel(71, "driver_cancel", generation, singleAttempt = true)
            }
            assertTrue(invalid, result.exceptionOrNull() is IllegalArgumentException)
        }
    }

    @Test fun driverCancelReleaseCannotCrossSession() {
        val unblock = CountDownLatch(1)
        val responded = CountDownLatch(1)
        ApiClient.testTimeoutMs = 15_000
        try {
            cancelTrip {
                unblock.await(15, TimeUnit.SECONDS)
                responded.countDown()
                json(released)
            }
            advanceUntil { writes.isNotEmpty() }
            // Тот же водитель входит заново. Одного сравнения driver_id недостаточно.
            val oldGeneration = ApiClient.queueSessionGeneration()
            compose.runOnIdle { ApiClient.saveToken(driverToken) }
            assertFalse(ApiClient.isCurrentSession(oldGeneration))
            assertEquals(9, ApiClient.myUserId())
            waitForText("Заказ не найден")
        } finally {
            unblock.countDown()
        }
        advanceUntil { responded.count == 0L }
        compose.onNodeWithText("Я на месте").assertDoesNotExist()
        compose.runOnIdle { assertEquals(0, returnedToLine) }
        assertFalse("/instant/driver/assignment" in reads)
    }

    private fun mountChangedDestination(reply: (JSONObject) -> MockResponse) {
        status = "accepted"
        openedOrder.value = 71
        val shown = JSONObject(order()).put("destination_changes", 1).toString()
        detailReply = { json(shown) }
        destinationReply = { reply(JSONObject(shown).put("destination_ack", true)) }
        mount()
        waitForText("Понял")
    }

    @Test fun confirmedDestinationOpensNavigatorAtAcknowledgedPoint() {
        mountChangedDestination { json("""{"ok":true,"order":$it}""") }
        compose.onNodeWithText("Понял").assertIsEnabled().performClick()
        val app = Shadows.shadowOf(ApplicationProvider.getApplicationContext<Application>())
        advanceUntil { app.peekNextStartedActivity() != null }
        val intent = checkNotNull(app.nextStartedActivity)
        assertEquals(android.content.Intent.ACTION_VIEW, intent.action)
        assertEquals("54.751", intent.data?.getQueryParameter("lat_to"))
        assertEquals("56.001", intent.data?.getQueryParameter("lon_to"))
        assertEquals(listOf("destination/ack"), writes.toList())
    }

    @Test fun delayedAckForAnotherRevisionDoesNotOpenOldPoint() {
        val release = CountDownLatch(1)
        ApiClient.testTimeoutMs = 15_000
        mountChangedDestination {
            release.await(15, TimeUnit.SECONDS)
            it.put("destination_changes", 2)
            json("""{"ok":true,"order":$it}""")
        }
        try {
            compose.onNodeWithText("Понял").performClick()
            advanceUntil { writes.isNotEmpty() }
        } finally {
            release.countDown()
        }
        waitForText("Не получилось обновить поездку. Проверь сеть и повтори.")
        assertNull(Shadows.shadowOf(ApplicationProvider.getApplicationContext<Application>()).nextStartedActivity)
    }

    @Test fun failedDestinationAckKeepsRetryWithoutLaunchingNavigator() {
        mountChangedDestination { json("{}", 409) }
        compose.onNodeWithText("Понял").performClick()
        waitForText("Не получилось обновить поездку. Проверь сеть и повтори.")
        compose.onNodeWithText("Понял").assertIsEnabled()
        assertEquals(listOf("destination/ack"), writes.toList())
        assertNull(Shadows.shadowOf(ApplicationProvider.getApplicationContext<Application>()).nextStartedActivity)
    }

    @Test fun retainedDriverNavigationAndChatCannotFollowRelogin() {
        mountChangedDestination { json("{}", 409) }
        fun retain(matcher: SemanticsMatcher) = compose.onNode(matcher and hasClickAction())
            .fetchSemanticsNode().config[SemanticsActions.OnClick].action!!
        val navigate = retain(hasText("Навигатор · к пассажиру"))
        val chat = retain(hasContentDescription("Написать пассажиру"))
        val sos = retain(hasText("SOS"))
        val ack = retain(hasText("Понял"))
        NavSignals.openInstantChat.value = 0
        NavSignals.openSosForOrder.value = null
        try {
            compose.runOnIdle {
                ApiClient.saveToken(driverToken)
                navigate()
                chat()
                sos()
                ack()
            }
            waitForText("Заказ не найден")
            assertTrue(writes.isEmpty())
            assertEquals(0, NavSignals.openInstantChat.value)
            assertNull(NavSignals.openSosForOrder.value)
            assertNull(Shadows.shadowOf(ApplicationProvider.getApplicationContext<Application>()).nextStartedActivity)
        } finally {
            NavSignals.openInstantChat.value = 0
            NavSignals.openSosForOrder.value = null
        }
    }

    @Test fun delayedDetailCannotUndoArrival() {
        status = "accepted"
        openedOrder.value = 71
        val requests = AtomicInteger()
        val release = CountDownLatch(1)
        ApiClient.testTimeoutMs = 15_000
        detailReply = {
            when (requests.incrementAndGet()) {
                1 -> json(order())
                2 -> {
                    val snapshot = order()
                    release.await(15, TimeUnit.SECONDS)
                    json(snapshot)
                }
                else -> json("{}", 503)
            }
        }
        mount()
        try {
            waitForText("Я на месте")
            advanceUntil { requests.get() >= 2 }
            compose.onNodeWithText("Я на месте").performClick()
            waitForText("Пассажир сел")
        } finally {
            release.countDown()
        }
        advanceUntil { requests.get() >= 3 }
        compose.onNodeWithText("Я на месте").assertDoesNotExist()
        compose.onNodeWithText("Пассажир сел").assertIsEnabled()
        assertEquals(listOf("arrived"), writes.toList())
    }

    @Test fun driverAcceptsArrivesBoardsAndFinishesThroughRealButtons() {
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Принять").performClick()
        finishTrip()
        assertEquals(listOf("accept", "arrived", "onboard", "done"), writes.toList())
    }

    @Test fun refusalKeepsOfferAndRetryCanFinishTrip() {
        rejectFirst = true
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Принять").performClick()
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            ShadowToast.getTextOfLatestToast() == "Тестовый отказ принятия"
        }
        compose.runOnIdle { assertNull(openedOrder.value) }
        assertEquals("offered", status)
        compose.onNodeWithText("Принять").assertIsEnabled().performClick()
        finishTrip()
        assertEquals(listOf("accept", "accept", "arrived", "onboard", "done"), writes.toList())
    }

    @Config(qualifiers = "w320dp-h568dp")
    @Test fun russianOfferExplainsPendingPickupBeforeAccept() {
        checkPendingOffer(AppLanguage.Ru, "Принять", "Доплата за подачу ещё не рассчитана и не входит в сумму.")
    }

    @Config(qualifiers = "w320dp-h568dp")
    @Test fun bashkirOfferExplainsPendingPickupBeforeAccept() {
        checkPendingOffer(AppLanguage.Ba, "Ҡабул итеү", "Килеп алыу өсөн өҫтәмә хаҡ әлегә иҫәпләнмәгән һәм суммаға инмәй.")
    }

    private fun skipOffer() {
        waitForText("Пропустить")
        compose.onNodeWithText("Пропустить").performClick()
    }

    private fun declined(event: Int) = json(JSONObject(released).put("decline_event_id", event).toString())

    @Test fun declineLegacyResponseDoesNotAskOrRetry() {
        declineReply = { status = "searching"; json(released) }
        mount()
        skipOffer()
        advanceUntil { reads.count { it == "/instant/driver/offer" } >= 2 }
        compose.onNodeWithText("Почему не взял?").assertDoesNotExist()
        assertEquals(listOf("decline"), writes.toList())
        assertEquals(expiry, declines.single().getString("offer_expires_at"))
        assertTrue(declines.single().getBoolean("track_reason"))
    }

    @Test fun declineAutoSkipsExpiredVersionOnlyOnceAndIgnoresMissingDeadline() {
        val old = "2020-05-06T10:11:12.123456"
        val polls = AtomicInteger()
        offerReply = {
            val incoming = JSONObject(order())
            if (polls.incrementAndGet() == 1) incoming.remove("offer_expires_at")
            else incoming.put("offer_expires_at", old)
            json("""{"offer":$incoming}""")
        }
        mount()
        advanceUntil { polls.get() >= 4 }
        compose.onNodeWithText("Почему не взял?").assertDoesNotExist()
        assertEquals(listOf("decline"), writes.toList())
        assertEquals(old, declines.single().getString("offer_expires_at"))
        assertFalse(declines.single().getBoolean("track_reason"))
    }

    @Test fun declineLateResponseCannotReplaceReofferedOrderOrItsReason() {
        val next = Instant.now().plusSeconds(900).toString()
        val release = CountDownLatch(1)
        val replied = CountDownLatch(1)
        ApiClient.testTimeoutMs = 15_000
        declineReply = {
            offerReply = { json("""{"offer":${order().replace(expiry, next)}}""") }
            release.await(15, TimeUnit.SECONDS)
            replied.countDown()
            declined(81)
        }
        try {
            mount()
            skipOffer()
            advanceUntil { writes.isNotEmpty() }
            compose.onNodeWithText("Почему не взял?").assertDoesNotExist()
            advanceUntil { compose.onAllNodesWithText("Принять").fetchSemanticsNodes().isNotEmpty() }
            declineReply = { offerReply = { json("""{"offer":null}""") }; declined(82) }
            skipOffer()
            waitForText("Почему не взял?")
        } finally {
            release.countDown()
        }
        advanceUntil { replied.count == 0L }
        val polls = reads.size
        advanceUntil { reads.size > polls }
        compose.onNodeWithText("Далеко подавать").performClick()
        advanceUntil { writes.size >= 3 }
        assertEquals(listOf("decline", "decline", "decline-reason"), writes.toList())
        assertEquals(expiry, declines[0].getString("offer_expires_at"))
        assertEquals(next, declines[1].getString("offer_expires_at"))
        assertEquals(82, declines.last().getInt("decline_id"))
        assertEquals("far", declines.last().getString("reason"))
    }

    @Test fun declineLateConfirmationDoesNotFollowNewSession() {
        val release = CountDownLatch(1)
        val replied = CountDownLatch(1)
        ApiClient.testTimeoutMs = 15_000
        declineReply = {
            status = "searching"
            release.await(15, TimeUnit.SECONDS)
            replied.countDown()
            declined(81)
        }
        try {
            mount()
            skipOffer()
            advanceUntil { status == "searching" }
            compose.runOnIdle { ApiClient.saveToken(driverToken) }
        } finally {
            release.countDown()
        }
        advanceUntil { replied.count == 0L }
        val polls = reads.size
        advanceUntil { reads.size > polls }
        compose.onNodeWithText("Почему не взял?").assertDoesNotExist()
        assertEquals(listOf("decline"), writes.toList())
    }

    @Test fun settledOfferDoesNotWarnAboutUnknownPickup() {
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Доплата за подачу ещё не рассчитана и не входит в сумму.").assertDoesNotExist()
        assertTrue(writes.isEmpty())
    }

    @Test fun debtSurvivesOneFailedPollUntilSuccessfulUnblockedReply() {
        val polls = AtomicInteger()
        val release = CountDownLatch(1)
        ApiClient.testTimeoutMs = 15_000
        offerReply = {
            when (polls.incrementAndGet()) {
                1 -> json("""{"offer":null,"blocked":"debt"}""")
                2 -> json("{}", 503)
                else -> {
                    release.await(15, TimeUnit.SECONDS)
                    json("""{"offer":null}""")
                }
            }
        }
        mount()
        try {
            waitForText("Линия на паузе из-за комиссии")
            // Третий запрос начинается только после обработки второго (503).
            advanceUntil { polls.get() >= 3 }
            compose.onNodeWithText("Проверь статус комиссии в кабинете").assertIsDisplayed()
        } finally {
            release.countDown()
        }
        waitForText("Сегодня —")
        compose.onNodeWithText("Линия на паузе из-за комиссии").assertDoesNotExist()
    }

    @Test fun debtDoesNotCarryAcrossSessionOrOfflineBoundary() {
        val debt = "Линия на паузе из-за комиссии"
        offerReply = { json("""{"offer":null,"blocked":"debt"}""") }
        mount()
        waitForText(debt)
        offerReply = { json("{}", 503) }
        compose.runOnIdle { ApiClient.saveToken("local-second-driver") }
        waitForText("Сегодня —")
        compose.onNodeWithText(debt).assertDoesNotExist()

        offerReply = { json("""{"offer":null,"blocked":"debt"}""") }
        advanceUntil { compose.onAllNodesWithText(debt).fetchSemanticsNodes().isNotEmpty() }
        compose.runOnIdle { online.value = false }
        compose.onNodeWithText("Уйти с линии").assertDoesNotExist()
        offerReply = { json("{}", 503) }
        compose.runOnIdle { online.value = true }
        waitForText("Сегодня —")
        compose.onNodeWithText(debt).assertDoesNotExist()
    }

    @Test fun screenPresenceRejectsPreviousDriverFix() {
        val app = ApplicationProvider.getApplicationContext<Application>()
        val locations = Shadows.shadowOf(requireNotNull(app.getSystemService(LocationManager::class.java)))
        Shadows.shadowOf(app).grantPermissions(android.Manifest.permission.ACCESS_FINE_LOCATION)
        locations.setProviderEnabled(LocationManager.GPS_PROVIDER, true)
        locations.setProviderEnabled(LocationManager.NETWORK_PROVIDER, true)
        fun fix(provider: String, lat: Double, lng: Double) = Location(provider).apply {
            latitude = lat
            longitude = lng
            accuracy = 8f
            time = System.currentTimeMillis()
            elapsedRealtimeNanos = SystemClock.elapsedRealtimeNanos()
        }
        fun pointsSentBy(token: String) = presenceRequests
            .filter { it.method == "POST" && it.getHeader("Authorization") == "Bearer $token" }
            .map { JSONObject(it.body.clone().readUtf8()) }
            .map { it.getDouble("lat") to it.getDouble("lng") }

        val secondToken = "header.eyJzdWIiOiIxMCJ9.signature"
        val secondAuthorization = "Bearer $secondToken"
        val firstPoint = 54.7351 to 55.9587
        val secondPoint = 54.751 to 56.001
        val reconnecting = "Нет связи · переподключаемся"
        offerReply = { json("""{"offer":null}""") }
        mount()
        advanceUntil {
            locations.simulateLocation(fix(LocationManager.GPS_PROVIDER, firstPoint.first, firstPoint.second))
            firstPoint in pointsSentBy(driverToken)
        }

        val delayedFirstFix = fix(LocationManager.NETWORK_PROVIDER, 54.7362, 55.9598)
        Shadows.shadowOf(Looper.getMainLooper()).idleFor(250, TimeUnit.MILLISECONDS)
        compose.runOnIdle { ApiClient.saveToken(secondToken) }
        advanceUntil { secondAuthorization in offerAuthorizations }
        assertTrue("Previous driver's point was sent when the new session started: ${pointsSentBy(secondToken)}",
            pointsSentBy(secondToken).isEmpty())

        locations.simulateLocation(delayedFirstFix)
        advanceUntil { LocationPrefs.lastLat == delayedFirstFix.latitude }
        // Two skips show that the new session reached both the initial pass and the next tick.
        advanceUntil {
            pointsSentBy(secondToken).isNotEmpty() ||
                compose.onAllNodesWithText(reconnecting).fetchSemanticsNodes().isNotEmpty()
        }
        assertTrue("Previous driver's point was sent before a new measurement: ${pointsSentBy(secondToken)}",
            pointsSentBy(secondToken).isEmpty())
        assertTrue("Delayed measurement must still be fresh at the second pass",
            freshTaxiPresence(delayedFirstFix.elapsedRealtimeNanos, SystemClock.elapsedRealtimeNanos()))

        advanceUntil {
            locations.simulateLocation(fix(LocationManager.GPS_PROVIDER, secondPoint.first, secondPoint.second))
            secondPoint in pointsSentBy(secondToken)
        }
        assertTrue(pointsSentBy(secondToken).all { it == secondPoint })
        waitForText("На линии · ищем заказ")
    }

    @Test fun presenceDenialDoesNotOverrideDebtOrPretendNetworkLoss() = checkPresenceDenial(403)

    @Test fun offlinePresenceDoesNotAdvertiseSearchingBeforeRecovery() = checkPresenceDenial(409)

    @Test fun russianPretripPausePointsToPretripCheck() = checkPretripPause(
        AppLanguage.Ru, "Подтверди готовность к смене", "Открой предрейсовую проверку",
        "На линии · ищем заказ",
    )

    @Test fun bashkirPretripPausePointsToPretripCheck() = checkPretripPause(
        AppLanguage.Ba, "Сменаға әҙерлегеңде раҫла", "Рейс алдынан тикшереүҙе ас",
        "Линияла · заказ эҙләйбеҙ",
    )

    private fun checkPretripPause(language: AppLanguage, title: String, instruction: String, searching: String) {
        offerReply = { json("""{"offer":null,"blocked":"pretrip"}""") }
        mount(language)
        waitForText(title)
        compose.onNodeWithText(instruction).assertIsDisplayed()
        compose.onNodeWithText(searching).assertDoesNotExist()
    }

    private fun checkPresenceDenial(denialStatus: Int) {
        val app = ApplicationProvider.getApplicationContext<Application>()
        val gps = Shadows.shadowOf(requireNotNull(app.getSystemService(LocationManager::class.java)))
        Shadows.shadowOf(app).grantPermissions(android.Manifest.permission.ACCESS_FINE_LOCATION)
        gps.setProviderEnabled(LocationManager.GPS_PROVIDER, true)
        fun sendFix() {
            gps.simulateLocation(Location(LocationManager.GPS_PROVIDER).apply {
                latitude = 54.7351
                longitude = 55.9587
                accuracy = 8f
                time = System.currentTimeMillis()
                elapsedRealtimeNanos = SystemClock.elapsedRealtimeNanos()
            })
        }
        val debt = "Линия на паузе из-за комиссии"
        val denied = "Новые заказы недоступны"
        presenceCode = denialStatus
        offerReply = { json("""{"offer":null,"blocked":"debt"}""") }
        mount()
        waitForText(debt)
        offerReply = { json("""{"offer":null}""") }
        advanceUntil {
            sendFix()
            compose.onAllNodesWithText(denied).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Нет связи · переподключаемся").assertDoesNotExist()
        offerReply = { json("""{"offer":null,"blocked":"debt"}""") }
        advanceUntil {
            sendFix()
            compose.onAllNodesWithText(debt).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText(denied).assertDoesNotExist()
        offerReply = { json("""{"offer":null}""") }
        val unconfirmed = AtomicInteger()
        presenceReply = {
            unconfirmed.incrementAndGet()
            json("""{"ok":false}""")
        }
        advanceUntil {
            sendFix()
            unconfirmed.get() >= 2
        }
        compose.onNodeWithText(denied).assertIsDisplayed()
        compose.onNodeWithText("На линии · ищем заказ").assertDoesNotExist()
        presenceCode = 200
        presenceReply = null
        advanceUntil {
            sendFix()
            compose.onAllNodesWithText("На линии · ищем заказ").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText(denied).assertDoesNotExist()
    }

    private fun advanceUntil(condition: () -> Boolean) {
        compose.waitUntil(15_000) {
            Shadows.shadowOf(Looper.getMainLooper()).idleFor(250, TimeUnit.MILLISECONDS)
            compose.mainClock.advanceTimeBy(250)
            condition()
        }
    }

    private fun checkPendingOffer(language: AppLanguage, accept: String, notice: String) {
        pickupPending = true
        mount(language, fontScale = 1.3f)
        waitForText(accept)
        val scroll = compose.onNode(hasScrollAction()).getUnclippedBoundsInRoot()
        val countLabel = if (language == AppLanguage.Ru) "Остановки по пути: 2" else "Юлдағы туҡталыштар: 2"
        val countBounds = compose.onNodeWithText(countLabel).assertIsDisplayed().getUnclippedBoundsInRoot()
        assertTrue("Stop count must be above the route scrollport", countBounds.bottom <= scroll.top)
        compose.onNodeWithText("Скрытая проверочная точка один").assertDoesNotExist()
        val disclosure = compose.onNodeWithText(notice).assertIsDisplayed().getUnclippedBoundsInRoot()
        val action = compose.onNodeWithText(accept).assertIsDisplayed().assertIsEnabled().getUnclippedBoundsInRoot()
        assertTrue("Warning must be outside the scroll and above the action", disclosure.top >= scroll.bottom && disclosure.bottom <= action.top)
        compose.onNode(hasScrollAction()).performScrollToNode(hasText("сельского клуба", substring = true))
        compose.onNodeWithText("сельского клуба", substring = true).assertIsDisplayed()
        compose.onNodeWithText(accept).assertIsDisplayed().assertIsEnabled()
        assertTrue(writes.isEmpty())
    }

    @OptIn(ExperimentalMaterial3Api::class)
    private fun mount(language: AppLanguage = AppLanguage.Ru, fontScale: Float? = null, zoneSheetOpen: Boolean = false) {
        compose.setContent {
            val density = LocalDensity.current
            if (mounted.value) CompositionLocalProvider(
                LocalAppLanguage provides language,
                LocalDensity provides if (fontScale == null) density else Density(density.density, fontScale),
            ) {
                val id = openedOrder.value
                if (id == null) {
                    if (zoneSheetOpen) AppModalBottomSheet(onDismissRequest = {}) {
                        var city by remember { mutableStateOf("") }
                        TextField(value = city, onValueChange = { city = it })
                    }
                    InstantDriverOnlineController(online = online.value, mapContent = { Box(it) },
                        zoneSheetOpen = zoneSheetOpen,
                        onOpenTrip = { openedOrder.value = it })
                } else {
                    InstantDriverTripScreen(orderId = id, onBack = {},
                        onFinished = { returnedToLine++; openedOrder.value = null }, mapContent = { Box(it) })
                }
            }
        }
    }

    private fun waitForBoarding() {
        advanceUntil { compose.onAllNodes(hasText("Пассажир сел") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Пассажир сел").assertIsEnabled()
    }

    private fun finishTrip() {
        waitForText("Я на месте")
        compose.runOnIdle { assertEquals(71, openedOrder.value) }
        assertTrue(reads.contains("/instant/orders/71"))
        compose.onNodeWithText("Я на месте").performClick()
        waitForBoarding()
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
    private fun order(): String {
        val from = if (pickupPending) "Уфа, улица Менделеева, 158, вход со стороны парковки" else "Пункт А"
        val to = if (pickupPending) "Баймакский район, село Большебасаево, улица Центральная, у сельского клуба" else "Пункт Б"
        val promo = if (pickupPending) 3000 else 0
        val stops = if (pickupPending) """[{"lat":54.71,"lng":56.04,"text":"Скрытая проверочная точка один"},{"lat":54.72,"lng":56.05,"text":"Скрытая проверочная точка два"}]""" else "[]"
        return """{"id":71,"status":"$status","role":"driver","offer_expires_at":"$expiry","from_lat":54.735,"from_lng":55.958,"to_lat":54.751,"to_lng":56.001,"from_text":"$from","to_text":"$to","category":"standard","payment_method":"cash","price_estimate":250,"price_final":250,"pickup_pending":$pickupPending,"stops":$stops,"promo_discount_kop":$promo,"passenger_price_kop":${25000 - promo},"passenger_name":"Тестовый пассажир","driver_id":9}"""
    }
    private fun json(body: String, code: Int = 200) = MockResponse().setResponseCode(code)
        .setHeader("Content-Type", "application/json").setBody(body)
}
