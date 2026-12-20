package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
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
import java.time.Instant
import java.util.concurrent.CopyOnWriteArrayList

/** Exercises the real history card and receipt boundary against a loopback HTTP response. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiHistorySearchStatusTest {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(true)
    private lateinit var server: MockWebServer
    private val writes = CopyOnWriteArrayList<String>()
    private val receipts = CopyOnWriteArrayList<Int>()
    @Volatile private var history = """{"items":[]}"""

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken("local-taxi-history")
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(req: RecordedRequest): MockResponse {
                    if (req.method != "GET") writes.add(req.path.orEmpty())
                    if (req.requestUrl?.encodedPath != "/instant/orders/mine") return MockResponse().setResponseCode(404)
                    return MockResponse().setHeader("Content-Type", "application/json").setBody(history)
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 1000
    }

    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        ApiClient.logout()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    @Test fun systemClosureIsNeutralRu() = scenario(AppLanguage.Ru, reason = "stuck_timeout")
    @Test fun systemClosureIsNeutralBa() = scenario(AppLanguage.Ba, reason = "stuck_timeout")
    @Test fun liveWaitTakesPrecedenceOverOldReasonRu() =
        scenario(AppLanguage.Ru, reason = "stuck_timeout", deadline = Instant.now().plusSeconds(600))
    @Test fun liveWaitNotReportedFailedBa() =
        scenario(AppLanguage.Ba, deadline = Instant.now().plusSeconds(600))
    @Test fun endedOrdinarySearchKeepsLabelRu() =
        scenario(AppLanguage.Ru, deadline = Instant.now().minusSeconds(600))
    @Test fun ordinaryNoMatchKeepsLabelBa() = scenario(AppLanguage.Ba)
    @Test fun cancelledIsNotAReceipt() = scenario(AppLanguage.Ru, status = "cancelled")
    @Test fun doneStillOpensReceipt() = scenario(AppLanguage.Ba, status = "done")

    private fun scenario(lang: AppLanguage, status: String = "expired", reason: String = "", deadline: Instant? = null) {
        val row = JSONObject().put("id", 76).put("status", status).put("role", "passenger")
            .put("from_text", "Тестовая точка А").put("to_text", "Тестовая точка Б")
            .put("cancel_by", if (reason == "stuck_timeout") "system" else "")
            .put("cancel_reason", reason).put("wait_until", deadline?.toString() ?: JSONObject.NULL)
            .put("passenger_price_kop", if (status == "done") 17500 else 0)
        history = """{"items":[$row]}"""
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides lang) {
                MyTaxiTripsScreen(onBack = {}, onOpenReceipt = { receipts.add(it) })
            }
        }
        val ba = lang == AppLanguage.Ba
        val expected = when {
            status == "done" -> if (ba) "Сәфәр тамамланды" else "Поездка завершена"
            status == "cancelled" -> if (ba) "Кире алынған" else "Отменена"
            deadline?.isAfter(Instant.now()) == true -> if (ba) "Машина көтөү" else "Ожидание машины"
            reason == "stuck_timeout" -> if (ba) "Эҙләү тамамланды" else "Поиск завершён"
            else -> if (ba) "Машина табылманы" else "Машину не нашли"
        }
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.mainClock.advanceTimeBy(100)
            compose.onAllNodesWithText("Тестовая точка А").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText(expected).assertIsDisplayed()
        if (deadline?.isAfter(Instant.now()) == true) {
            compose.mainClock.advanceTimeBy(601_000)
            compose.onNodeWithText(expected).assertDoesNotExist()
            compose.onNodeWithText(if (ba) "Машина табылманы" else "Поиск завершён").assertIsDisplayed()
        }
        val receiptLabel = if (ba) "Чекты асыр өсөн баҫ" else "Нажми, чтобы открыть чек"
        if (status == "done") {
            compose.onNodeWithText(receiptLabel).assertHasClickAction().performClick()
            assertEquals(listOf(76), receipts.toList())
        } else {
            compose.onNodeWithText(receiptLabel).assertDoesNotExist()
            assertTrue(receipts.isEmpty())
        }
        assertTrue(writes.isEmpty())
    }
}
