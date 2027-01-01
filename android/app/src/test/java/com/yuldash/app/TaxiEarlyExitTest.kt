package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.TaxiEarlyExitAction
import com.yuldash.app.data.TaxiEarlyExitAttempt
import com.yuldash.app.data.TaxiEarlyExitState
import com.yuldash.app.data.TaxiPassengerEarlyExitReason
import com.yuldash.app.data.toInstantOrderDto
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiEarlyExitTest {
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

    private fun order(role: String, version: Int? = null, state: String? = null) = JSONObject()
        .put("id", 71).put("role", role).put("status", "onboard")
        .put("driver_id", if (role == "driver") 11 else 9)
        .put("passenger_id", if (role == "passenger") JSONObject.NULL else 9)
        .put("from_text", "Подъезд").put("to_text", "Парк")
        .put("price_estimate", 250).put("passenger_can_close", true)
        .apply {
            if (version != null) put(
                "early_exit", JSONObject().put("version", version).put("state", state ?: JSONObject.NULL),
            )
        }

    private fun nextRequest() = requireNotNull(server.takeRequest(3, TimeUnit.SECONDS))

    private fun awaitText(text: String) = compose.waitUntil(15000) {
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        compose.mainClock.advanceTimeBy(100)
        compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
    }

    @Test fun oldServerAndStaleRequestsCannotReopenEarlyExit() {
        val unsupported = order("passenger").toInstantOrderDto()
        assertNull(unsupported.earlyExit)
        assertFalse(TaxiEarlyExitAction.Request.isAvailable(unsupported))

        val before = order("passenger", version = 0).toInstantOrderDto()
        val firstRequest = TaxiEarlyExitAttempt(before, TaxiEarlyExitAction.Request)
        val pending = order("passenger", version = 1, state = "pending").toInstantOrderDto()
        val withdrawn = order("passenger", version = 2, state = "withdrawn").toInstantOrderDto()
        assertTrue(TaxiEarlyExitAction.Request.isAvailable(before))
        assertTrue(firstRequest.wasApplied(pending))
        assertTrue(TaxiEarlyExitAction.Withdraw.isAvailable(pending))
        assertFalse(firstRequest.canSend(pending))
        assertFalse(firstRequest.wasApplied(withdrawn))
        assertFalse(TaxiEarlyExitAction.Confirm.isAvailable(pending))
        assertFalse(pending.canReplaceTaxiOrder(withdrawn))
        assertFalse(pending.canReplaceTaxiOrder(withdrawn.copy(reassigns = 1)))
        assertTrue(withdrawn.canReplaceTaxiOrder(pending))
    }

    @Test fun driverConfirmationRequiresTheExactEarlyExitOutcome() {
        val pending = order("driver", version = 1, state = "pending").toInstantOrderDto()
        val attempt = TaxiEarlyExitAttempt(pending, TaxiEarlyExitAction.Confirm)
        val confirmed = order("driver", version = 2, state = "confirmed")
            .put("status", "done").put("early_finish_reason", TaxiPassengerEarlyExitReason).toInstantOrderDto()
        assertTrue(attempt.wasApplied(confirmed))
        assertFalse(attempt.wasApplied(confirmed.copy(earlyFinishReason = "")))
        assertFalse(attempt.wasApplied(confirmed.copy(status = "onboard")))
        assertFalse(attempt.wasApplied(confirmed.copy(boardingRevision = 1)))
        assertFalse(attempt.wasApplied(confirmed.copy(driverId = 17)))
    }

    @Test fun passengerRequestsAndWithdrawsThroughTheTripSheet() {
        val initial = order("passenger", version = 0).toInstantOrderDto()
        assertNull(initial.passengerId)
        val current = mutableStateOf(initial)
        server.enqueue(MockResponse().setBody(order("passenger", 1, "pending").toString()))
        server.enqueue(MockResponse().setBody(order("passenger", 2, "withdrawn").toString()))
        compose.setContent {
            if (mounted.value) TaxiTripScreen(
                current.value, onCancel = { error("Unexpected cancel") },
                onOrderUpdated = { current.value = it }, enableLiveTracking = false, mapContent = { Box(it) },
            )
        }
        compose.onNodeWithText("Попросить закончить поездку").performScrollTo().performClick()
        awaitText("Ждём подтверждения водителя")
        val request = nextRequest()
        assertEquals("POST", request.method)
        assertEquals("/instant/orders/71/early-exit", request.path)
        assertEquals("request", JSONObject(request.body.readUtf8()).getString("action"))

        compose.onNodeWithText("Отозвать просьбу").performScrollTo().performClick()
        awaitText("Попросить закончить поездку")
        assertEquals(TaxiEarlyExitState.Withdrawn, current.value.earlyExit?.state)
        val withdraw = nextRequest()
        assertEquals("POST", withdraw.method)
        assertEquals("/instant/orders/71/early-exit", withdraw.path)
        assertEquals("withdraw", JSONObject(withdraw.body.readUtf8()).getString("action"))
        assertEquals(2, server.requestCount)
    }

    @Test fun explicitlyDifferentPassengerCannotSendTheRequest() {
        val shown = order("passenger", version = 0).put("passenger_id", 99).toInstantOrderDto()
        compose.setContent {
            if (mounted.value) TaxiTripScreen(
                shown, onCancel = { error("Unexpected cancel") },
                onOrderUpdated = { error("Unexpected order update") }, enableLiveTracking = false, mapContent = { Box(it) },
            )
        }
        compose.onNodeWithText("Попросить закончить поездку").performScrollTo().performClick()
        compose.waitForIdle()
        assertEquals(0, server.requestCount)
    }

    @Test fun driverLostConfirmationReadsStatusWithoutPostingAgain() {
        server.enqueue(MockResponse().setResponseCode(503).setBody("{}"))
        server.enqueue(MockResponse().setResponseCode(503).setBody("{}"))
        server.enqueue(MockResponse().setBody(
            order("driver", 2, "confirmed").put("status", "done")
                .put("price_final", 130).put("early_finish_reason", TaxiPassengerEarlyExitReason).toString(),
        ))
        val initial = order("driver", 1, "pending").toInstantOrderDto()
        compose.setContent {
            if (mounted.value) InstantDriverTripScreen(
                71, {}, {}, initialOrder = initial, observeRemote = false, mapContent = { Box(it) },
            )
        }
        compose.onNodeWithText("Завершить поездку").assertIsNotEnabled()
        compose.onNodeWithText("Подтвердить высадку").performScrollTo().performClick()
        compose.onNodeWithText("Пассажир уже вышел?").assertExists()
        compose.onAllNodesWithText("Подтвердить высадку").let { buttons ->
            buttons[buttons.fetchSemanticsNodes().lastIndex].performClick()
        }
        awaitText("Уточняем состояние поездки. Проверь связь.")
        compose.onNodeWithText("Проверить статус поездки").performScrollTo().performClick()
        awaitText("Поездка завершена досрочно по просьбе пассажира.")
        compose.onNodeWithText("Чек и детали").assertExists()
        compose.onNodeWithText("130 ₽").assertDoesNotExist()

        val confirm = nextRequest()
        assertEquals("POST", confirm.method)
        assertEquals("/instant/orders/71/early-exit", confirm.path)
        val body = JSONObject(confirm.body.readUtf8())
        assertEquals("confirm", body.getString("action"))
        assertEquals(1, body.getInt("version"))
        assertEquals(0, body.getInt("boarding_revision"))
        assertEquals(0, body.getInt("reassigns"))
        repeat(2) {
            val read = nextRequest()
            assertEquals("GET", read.method)
            assertEquals("/instant/orders/71", read.path)
        }
        assertEquals(3, server.requestCount)
    }

    @Test fun passengerEarlyExitHistoryOpensReceiptWithoutShowingItsAmount() {
        val row = order("passenger", 2, "confirmed").put("status", "done")
            .put("early_finish_reason", TaxiPassengerEarlyExitReason).put("passenger_price_kop", 12300)
        server.enqueue(MockResponse().setBody("""{"items":[$row]}"""))
        var opened: Int? = null
        compose.setContent {
            if (mounted.value) MyTaxiTripsScreen(onBack = {}, onOpenReceipt = { opened = it })
        }
        awaitText("Подъезд")
        compose.onNodeWithText(kopToRub(12300)).assertDoesNotExist()
        compose.onNodeWithText("Нажми, чтобы открыть чек").performClick()
        compose.runOnIdle { assertEquals(71, opened) }
    }

    @Test fun driverEarlyExitHistoryKeepsTotalsAndOpensReceiptWithoutShowingRowAmounts() {
        server.enqueue(MockResponse().setBody(
            """{"rides":[{"order_id":71,"from":"Подъезд","to":"Парк","price":123,
                "fee_kop":4200,"net_kop":8100,"promo_discount_kop":3000,"promo_comp_kop":2000,
                "early_finish_reason":"passenger_request"}],
                "total_price":500,"total_fee_kop":8000,"total_net_kop":42000}""",
        ))
        var opened: Int? = null
        compose.setContent {
            if (mounted.value) DriverTaxiRidesScreen(onBack = {}, onOpenReceipt = { opened = it })
        }
        awaitText("Подъезд → Парк")
        compose.onAllNodesWithText(kopToRub(42000)).fetchSemanticsNodes().let { assertTrue(it.isNotEmpty()) }
        for (hidden in listOf(kopToRub(12300), kopToRub(8100), "− " + kopToRub(4200),
            "− " + kopToRub(3000), "+ " + kopToRub(2000))) {
            compose.onNodeWithText(hidden).assertDoesNotExist()
        }
        compose.onNodeWithText("Подъезд → Парк").performScrollTo().performClick()
        compose.runOnIdle { assertEquals(71, opened) }
    }
}
