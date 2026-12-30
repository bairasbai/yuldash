package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import android.view.ViewGroup
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.instantArrived
import com.yuldash.app.data.instantDone
import com.yuldash.app.data.instantOnboard
import com.yuldash.app.data.toIncidentDto
import com.yuldash.app.data.toInstantOrderDto
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowDialog
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiBoardingDisputeTest {
    @get:Rule val compose = createComposeRule()
    private val server = MockWebServer()
    private val mounted = mutableStateOf(true)

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.signature")
        server.start()
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 1500
    }

    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        ApiClient.resetForTest()
        ApiClient.testBaseUrl = null
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    private fun order(role: String) = JSONObject()
        .put("id", 71).put("role", role).put("status", "onboard")
        .put("driver_id", if (role == "driver") 11 else 9)
        .put("passenger_id", if (role == "driver") 9 else 11)
        .put("from_text", "Точка А").put("to_text", "Точка Б").put("price_estimate", 250)
        .put("passenger_can_close", true).put("driver_name", "Тест").put("passenger_name", "Тест")

    private fun pending(role: String) = order(role).put("boarding_revision", 1).put("boarding_dispute_id", 92)
    private fun nextRequest() = requireNotNull(server.takeRequest(3, TimeUnit.SECONDS))
    private fun awaitText(text: String) = compose.waitUntil(15000) {
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        compose.mainClock.advanceTimeBy(100)
        compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
    }

    @Test fun driverDisputesInsteadOfFinishingAndRetainsContactAndSafety() {
        val initial = order("driver").toInstantOrderDto()
        server.enqueue(MockResponse().setBody(pending("driver").toString()))
        compose.setContent {
            if (mounted.value) InstantDriverTripScreen(
                71, {}, {}, initialOrder = initial, observeRemote = false, mapContent = { Box(it) },
            )
        }
        compose.onNodeWithText("Завершить поездку").assertIsEnabled()
        compose.onNodeWithText("Посадка отмечена ошибочно").performScrollTo().performClick()
        awaitText("Разбор посадки открыт · №92")
        compose.onNodeWithText("Завершить поездку").assertDoesNotExist()
        compose.onNodeWithText("Пассажир в машине").assertDoesNotExist()
        compose.onNodeWithText("Посадка отмечена ошибочно").assertDoesNotExist()
        compose.onNodeWithText("Чат").assertIsEnabled()
        compose.onNodeWithText("Безопасность").assertIsEnabled()
        val post = nextRequest()
        assertEquals("POST", post.method)
        assertEquals("/instant/orders/71/boarding-dispute", post.path)
        assertEquals(0, JSONObject(post.body.readUtf8()).getInt("expected_boarding_revision"))
        assertEquals(1, server.requestCount)
    }

    @Test fun passengerLostReplyAndFailedReadOnlyRetryReadingBa() {
        val current = mutableStateOf(order("passenger").toInstantOrderDto())
        server.enqueue(MockResponse().setResponseCode(503).setBody("{}"))
        server.enqueue(MockResponse().setResponseCode(409).setBody("{}"))
        server.enqueue(MockResponse().setBody(pending("passenger").toString()))
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ba) {
                TaxiTripScreen(
                    current.value, onCancel = { fail("unexpected cancel") }, onOrderUpdated = { current.value = it },
                    enableLiveTracking = false, mapContent = { Box(it) },
                )
            }
        }
        compose.onNodeWithText("Ултырыу яңылыш билдәләнгән").performScrollTo().performClick()
        awaitText("Бәхәс асылғанмы икәнен әлегә тикшереп булманы.")
        compose.onNodeWithText("Сәфәр тамамланды").assertDoesNotExist()
        compose.onNodeWithText("Заказды тикшерергә").performScrollTo().performClick()
        awaitText("Ултырыу буйынса бәхәс асылды · №92")
        compose.onNodeWithText("Адресты үҙгәртеү").assertDoesNotExist()
        compose.onNodeWithText("Сәфәр тамамланды").assertDoesNotExist()
        compose.onNodeWithText("Именлек").assertIsEnabled()
        compose.onNodeWithText("Яҙырға").assertIsEnabled()
        assertEquals("/instant/orders/71/boarding-dispute", nextRequest().path)
        repeat(2) {
            val read = nextRequest()
            assertEquals("GET", read.method)
            assertEquals("/instant/orders/71", read.path)
        }
        assertEquals(3, server.requestCount)
    }

    @Test fun collapsingSheetDuringPostRequiresReadingBeforeAnyRetry() {
        val initial = order("driver").toInstantOrderDto()
        val started = CountDownLatch(1)
        val release = CountDownLatch(1)
        ApiClient.testTimeoutMs = 20000
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                if (request.method == "POST") {
                    started.countDown()
                    release.await(20, TimeUnit.SECONDS)
                }
                return MockResponse().setBody(pending("driver").toString())
            }
        }
        compose.setContent {
            if (mounted.value) InstantDriverTripScreen(
                71, {}, {}, initialOrder = initial, observeRemote = false, mapContent = { Box(it) },
            )
        }
        try {
            compose.onNodeWithText("Посадка отмечена ошибочно").performScrollTo().performClick()
            compose.waitUntil(10000) { started.count == 0L }
            compose.onNodeWithTag("taxiSheetDragArea").performTouchInput {
                swipe(center, center.copy(y = center.y + 160f), 300)
            }
            compose.waitForIdle()
            compose.onNodeWithText("Проверяем заказ…").assertDoesNotExist()
        } finally {
            release.countDown()
        }
        compose.onNodeWithTag("taxiSheetDragArea").performTouchInput {
            swipe(center, center.copy(y = center.y - 160f), 300)
        }
        awaitText("Проверить заказ")
        compose.onNodeWithText("Завершить поездку").assertIsNotEnabled()
        compose.onNodeWithText("Проверить заказ").performScrollTo().assertIsEnabled().performClick()
        awaitText("Разбор посадки открыт · №92")
        assertEquals("POST", nextRequest().method)
        assertEquals("GET", nextRequest().method)
        assertEquals(2, server.requestCount)
    }

    @Test fun staleOnboardCannotEraseDisputeOrReopenItAfterDecision() {
        for (role in listOf("driver", "passenger")) {
            val initial = order(role).toInstantOrderDto()
            assertEquals(0, initial.boardingRevision)
            assertNull(initial.boardingDisputeId)
            val open = pending(role).toInstantOrderDto()
            val restored = initial.copy(status = "arriving", boardingRevision = 2)
            val kept = initial.copy(boardingRevision = 2)
            assertTrue(open.canReplaceTaxiOrder(initial))
            assertFalse(initial.canReplaceTaxiOrder(open))
            assertFalse(open.copy(boardingDisputeId = null).canReplaceTaxiOrder(open))
            for (decision in listOf(restored, kept)) {
                assertTrue(decision.canReplaceTaxiOrder(open))
                assertFalse(open.canReplaceTaxiOrder(decision))
                assertFalse(initial.canReplaceTaxiOrder(decision))
                assertFalse(decision.copy(id = 72).canReplaceTaxiOrder(decision))
            }
        }
    }

    @Test fun afterDecisionEachActionUsesTheShownRevision() = runBlocking {
        val generation = ApiClient.queueSessionGeneration()
        suspend fun verify(path: String, send: suspend () -> Result<*>) {
            server.enqueue(MockResponse().setResponseCode(409).setBody("{}"))
            assertTrue(send().isFailure)
            assertEquals("/instant/orders/71/$path?boarding_revision=2", nextRequest().path)
        }
        verify("arrived") { ApiClient.instantArrived(71, 0, generation, boardingRevision = 2) }
        verify("onboard") { ApiClient.instantOnboard(71, 2, generation) }
        verify("done") { ApiClient.instantDone(71, 2, generation) }
        verify("passenger-done") { ApiClient.instantPassengerDone(71, generation, 2) }
        verify("stop") { ApiClient.setInstantStop(71, true, 0, generation, 2) }
        verify("cancel") { ApiClient.instantCancel(71, expectedGeneration = generation, boardingRevision = 2) }
        verify("destination/decline") { ApiClient.declineDestination(71, "test", "", generation, 2) }
        verify("destination/accept") { ApiClient.acceptDestination(71, "2026-12-31T08:00:00Z", generation, 2) }
        verify("destination/withdraw") { ApiClient.withdrawDestination(71, generation, 2) }
        verify("destination/ack") { ApiClient.ackDestination(71, generation, 1, 2) }
        verify("destination") { ApiClient.changeDestination(71, 54.71, 56.04, maxPriceKop = 25000, boardingRevision = 2) }
        verify("waypoints") { ApiClient.setWaypoints(71, emptyList(), generation, 25000, 2) }
    }

    private fun adminDialog(motion: Boolean?) {
        val inc = JSONObject().put("id", 92).put("type", "taxi_boarding_dispute").put("status", "under_review")
            .put("taxi_boarding_revision", 1).put("taxi_boarding_motion_detected", motion).toIncidentDto()
        val open = mutableStateOf(false)
        compose.mainClock.autoAdvance = false
        compose.setContent {
            if (open.value && mounted.value) {
                ResolveIncidentDialog(inc, ApiClient.queueSessionGeneration(), {}, { mounted.value = false })
            }
        }
        val previous = ShadowDialog.getLatestDialog()
        compose.runOnIdle { open.value = true }
        repeat(10) {
            val dialog = ShadowDialog.getLatestDialog()
            if (dialog != null && dialog !== previous && dialog.isShowing) {
                // Robolectric can endlessly remeasure a platform-width dialog with a text field.
                checkNotNull(dialog.window).setLayout(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
                compose.mainClock.autoAdvance = true
                return
            }
            compose.mainClock.advanceTimeByFrame()
        }
        error("Диалог разбора посадки не открылся")
    }

    @Test fun supportMustExplainRestoreAndSendsNoSanctions() =
        verifyDecision(false, "Вернуть заказ на подачу", "taxi_boarding_restore")

    @Test fun supportCanCloseWithoutTelemetryWithReasonAndNoSanctions() =
        verifyDecision(null, "Закрыть как несостоявшуюся", "taxi_boarding_no_trip")

    private fun verifyDecision(motion: Boolean?, option: String, resolution: String) {
        server.enqueue(MockResponse().setBody("""{"id":92,"status":"resolved","resolution":"$resolution"}"""))
        adminDialog(motion)
        compose.onNodeWithText(option).performScrollTo().performClick()
        compose.onNodeWithText("Сохранить решение").assertIsNotEnabled()
        compose.onNode(hasSetTextAction()).performScrollTo().performTextInput("Ошибочная отметка")
        compose.onNodeWithText("Сохранить решение").assertIsEnabled().performClick()
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            !mounted.value
        }
        val post = nextRequest()
        assertEquals("/admin/incidents/92/resolve", post.path)
        val body = JSONObject(post.body.readUtf8())
        assertEquals(resolution, body.getString("resolution"))
        assertEquals("Ошибочная отметка", body.getString("note"))
        assertEquals("none", body.getString("fault"))
        assertEquals(1, body.getInt("expected_boarding_revision"))
        assertFalse(body.getBoolean("strike"))
        assertEquals(0, body.getInt("compensation_kop"))
    }

    @Test fun cancellationAfterDisputeShowsNoFeeOnlyForConfirmedZero() {
        val cancelled = order("passenger").put("status", "cancelled").put("cancel_by", "system")
            .put("cancel_reason", "boarding_dispute_no_trip").put("cancel_fee_kop", 0).toInstantOrderDto()
        val current = mutableStateOf(cancelled)
        val language = mutableStateOf(AppLanguage.Ru)
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides language.value) {
                androidx.compose.material3.Text(taxiCancelReceipt(current.value))
            }
        }
        compose.onNodeWithText("Поездка не состоялась. За отмену не начислено.").assertExists()
        compose.runOnIdle { language.value = AppLanguage.Ba }
        compose.onNodeWithText("Сәфәр булманы. Кире алған өсөн түләү иҫәпләнмәне.").assertExists()
        compose.runOnIdle { current.value = cancelled.copy(cancelFeeKop = 4400) }
        compose.onNodeWithText("Кире алған өсөн түләү иҫәпләнмәне.", substring = true).assertDoesNotExist()
        compose.onNodeWithText("44", substring = true).assertExists()
    }

    @Test fun supportCannotRestoreAfterMovement() {
        adminDialog(motion = true)
        compose.onNodeWithText("После посадки обнаружено движение").assertExists()
        compose.onNodeWithText("Вернуть заказ на подачу").assertDoesNotExist()
        compose.onNodeWithText("Оставить поездку в пути").performScrollTo().assertIsEnabled()
        compose.onNodeWithText("Закрыть как несостоявшуюся").performScrollTo().assertIsEnabled()
        compose.onNodeWithText("Сохранить решение").assertIsNotEnabled()
        assertEquals(0, server.requestCount)
    }
}
