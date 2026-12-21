package com.yuldash.app.walk.l1_4

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.AppLanguage
import com.yuldash.app.DriverEarningsScreen
import com.yuldash.app.LocalAppLanguage
import com.yuldash.app.data.ApiClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.net.InetAddress
import java.util.Base64
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

/**
 * «Мой заработок» водителя (DriverEarningsScreen.kt) — total/sum приходят в РУБЛЯХ.
 *
 * R1 — число поездок ("Поездок") — это ШТУКИ, не деньги: показывается как есть, без денежного
 * разряда-пробела (ошибка была: `fmtRub(d.trips)` — на малых числах незаметно, но у водителя
 * с историей ≥ 1000 поездок счётчик вдруг получал денежный вид "1 234").
 * R2 — пусто (новичок без поездок) → дружелюбная заглушка, не голый экран.
 * R3 — ошибка → полноэкранное состояние с «Повторить», и «Повторить» реально переспрашивает
 * сервер.
 * R4 — смена периода (неделя/месяц/всё время) уходит на сервер правильным параметром.
 * R5 — данные уже показаны, второй запрос не удался → полоска "может быть старыми", а не
 * замена экрана ошибкой.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h900dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class DriverEarningsScreenTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var server: MockWebServer
    private val context get() = ApplicationProvider.getApplicationContext<Context>()
    private val requestedPeriods = CopyOnWriteArrayList<String>()
    private val requestedOwners = CopyOnWriteArrayList<String>()
    private val unexpected = CopyOnWriteArrayList<String>()
    private val trace = CopyOnWriteArrayList<String>()
    private val heldReads = mutableListOf<HeldRead>()
    private val mounted = mutableStateOf(true)
    private var rendered = false

    private class HeldRead(private val response: MockResponse) {
        val arrived = CountDownLatch(1)
        val release = CountDownLatch(1)
        val returned = CountDownLatch(1)

        fun waitForResponse(): MockResponse {
            arrived.countDown()
            return try {
                if (release.await(18, TimeUnit.SECONDS)) response else MockResponse().setResponseCode(504)
            } finally {
                returned.countDown()
            }
        }
    }

    private fun hold(response: MockResponse) = HeldRead(response).also(heldReads::add)

    private fun token(id: Int): String = "e30." + Base64.getUrlEncoder().withoutPadding()
        .encodeToString("{\"sub\":\"$id\"}".toByteArray()) + ".local"

    private fun start(respond: (String) -> MockResponse) {
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val url = request.requestUrl
                    if (request.method != "GET" || url == null || url.encodedPath != "/driver/earnings") {
                        unexpected += "${request.method} ${url?.encodedPath}"
                        return MockResponse().setResponseCode(404)
                    }
                    val period = url.queryParameter("period") ?: "?"
                    requestedPeriods += period
                    requestedOwners += request.getHeader("Authorization").orEmpty()
                    return respond(period)
                }
            }
            start(InetAddress.getByName("127.0.0.1"), 0)
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 15_000
        ApiClient.testTrace = { if (it.contains("GET /driver/earnings?")) trace += it }
        ApiClient.init(context)
        ApiClient.saveToken(token(101))
    }

    @Before fun prepare() { ApiClient.resetForTest() }

    @After fun cleanup() {
        try {
            if (rendered) {
                compose.runOnUiThread { mounted.value = false }
                compose.waitForIdle()
            }
        } finally {
            heldReads.forEach { it.release.countDown() }
            try {
                if (::server.isInitialized) server.shutdown()
            } finally {
                ApiClient.testTrace = null
                ApiClient.resetForTest()
                ApiClient.testTimeoutMs = null
            }
        }
        assertTrue("Неожиданные запросы: $unexpected", unexpected.isEmpty())
    }

    private fun render() {
        rendered = true
        compose.setContent {
            if (mounted.value) {
                CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                    DriverEarningsScreen(onBack = {})
                }
            }
        }
    }

    private fun waitFor(condition: () -> Boolean) = compose.waitUntil(10_000) {
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        condition()
    }

    private fun isShown(text: String) = compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()

    private fun awaitText(text: String) {
        waitFor { isShown(text) }
        compose.onAllNodes(hasScrollToNodeAction()).onFirst().performScrollToNode(hasText(text))
    }

    private fun refresh() {
        val list = compose.onNode(hasScrollToIndexAction())
        list.performScrollToIndex(0)
        list.performTouchInput { swipeDown(startY = top + 5f, endY = bottom - 5f, durationMillis = 800) }
    }

    private fun earnings(period: String, total: Int) = MockResponse().setBody(
        """{"period":"$period","total":$total,"trips":1,"by_day":[]}""",
    )

    private fun clickAction(label: String): () -> Boolean =
        checkNotNull(compose.onNodeWithText(label).fetchSemanticsNode().config[SemanticsActions.OnClick].action)

    private val fullError = "Что-то пошло не так"
    private val staleStrip = "Не удалось обновить — цифры могут быть старыми"

    @Test
    fun tripsCount_isPlainNumber_notMoneyGrouped() {
        start {
            // by_day намеренно с ДРУГОЙ суммой (20000, не 45000) — иначе денежная сумма итога
            // и денежная сумма дня совпадут цифрами, и поиск текста "45 000 ₽" найдёт два узла.
            MockResponse().setResponseCode(200).setBody(
                """{"period":"week","total":45000,"trips":1234,"by_day":[{"date":"2026-07-14","sum":20000,"trips":1234}]}""",
            )
        }
        render()
        awaitText("45 000 ₽")   // деньги — с разрядом-пробелом

        compose.onNodeWithText("45 000 ₽").assertIsDisplayed()
        compose.onNodeWithText("1234").assertIsDisplayed()       // штуки — без него
        compose.onNodeWithText("1 234").assertDoesNotExist()
    }

    @Test
    fun noTrips_showsFriendlyEmptyState() {
        start { MockResponse().setResponseCode(200).setBody("""{"period":"week","total":0,"trips":0,"by_day":[]}""") }
        render()
        awaitText("Пока нет завершённых поездок")

        compose.onNodeWithText("Пока нет завершённых поездок").assertIsDisplayed()
    }

    @Test
    fun serverError_showsRetryable_errorState() {
        val fail = AtomicBoolean(true)
        start {
            if (fail.get()) MockResponse().setResponseCode(500)
            else MockResponse().setResponseCode(200).setBody("""{"period":"week","total":1000,"trips":3,"by_day":[]}""")
        }
        render()
        awaitText("Что-то пошло не так")
        compose.onNodeWithText("Что-то пошло не так").assertIsDisplayed()

        fail.set(false)
        compose.onNodeWithText("Повторить").performClick()
        awaitText("1 000 ₽")

        compose.onNodeWithText("1 000 ₽").assertIsDisplayed()
        compose.onNodeWithText("Что-то пошло не так").assertDoesNotExist()
    }

    @Test
    fun periodSwitch_requestsCorrectPeriod_eachTime() {
        start { period ->
            MockResponse().setResponseCode(200).setBody(
                """{"period":"$period","total":1000,"trips":1,"by_day":[]}""",
            )
        }
        render()
        compose.waitUntil(5_000) { requestedPeriods.isNotEmpty() }
        compose.waitForIdle()
        assertEquals(listOf("week"), requestedPeriods)

        compose.onNodeWithText("Месяц").performClick()
        compose.waitUntil(5_000) { requestedPeriods.size >= 2 }
        compose.waitForIdle()
        compose.onNodeWithText("Всё время").performClick()
        compose.waitUntil(5_000) { requestedPeriods.size >= 3 }
        compose.waitForIdle()

        assertEquals(listOf("week", "month", "all"), requestedPeriods)
    }

    @Test
    fun samePeriodRefreshFailure_keepsSubtotalAndStaleRetry() {
        val round = AtomicInteger()
        start { period ->
            when (round.incrementAndGet()) {
                1 -> earnings(period, 45000)
                2 -> MockResponse().setResponseCode(503)
                else -> earnings(period, 46000)
            }
        }
        render()
        awaitText("45 000 ₽")

        refresh()
        awaitText(staleStrip)
        compose.onNodeWithText("45 000 ₽").assertIsDisplayed()
        compose.onNodeWithText(fullError).assertDoesNotExist()
        compose.onNodeWithText("Повторить").performClick()
        awaitText("46 000 ₽")
        compose.onNodeWithText(staleStrip).assertDoesNotExist()
        assertEquals(listOf("week", "week", "week"), requestedPeriods.toList())
    }

    @Test
    fun periodSwitchFails_hidesPreviousPeriodAndRetriesSelectedPeriod() {
        val month = AtomicInteger()
        start { period ->
            when {
                period == "week" -> earnings(period, 45000)
                month.incrementAndGet() == 1 -> MockResponse().setResponseCode(503)
                else -> earnings(period, 22000)
            }
        }
        render()
        awaitText("45 000 ₽")
        compose.onNodeWithText("Месяц").performClick()
        waitFor { isShown(fullError) || isShown(staleStrip) }

        compose.onNodeWithText("45 000 ₽").assertDoesNotExist()
        compose.onNodeWithText(staleStrip).assertDoesNotExist()
        compose.onNodeWithText(fullError).assertIsDisplayed()
        compose.onNodeWithText("Повторить").performClick()
        awaitText("22 000 ₽")
        assertEquals(listOf("week", "month", "month"), requestedPeriods.toList())
    }

    @Test
    fun delayedRetryOfOldPeriod_cannotReplaceCompletedMonth() {
        val week = AtomicInteger()
        val previous = hold(earnings("week", 45000))
        start { period ->
            if (period == "month") earnings(period, 22000)
            else if (week.incrementAndGet() == 1) MockResponse().setResponseCode(503)
            else previous.waitForResponse()
        }
        render()
        awaitText(fullError)
        compose.onNodeWithText("Повторить").performClick()
        waitFor { previous.arrived.count == 0L }

        compose.onNodeWithText("Месяц").performClick()
        awaitText("22 000 ₽")
        previous.release.countDown()
        waitFor {
            previous.returned.count == 0L && trace.any {
                it.contains("period=week") && (it.contains("успешно") || it.contains("ОТМЕНЁН"))
            }
        }
        compose.waitForIdle()
        compose.onNodeWithText("22 000 ₽").assertIsDisplayed()
        compose.onNodeWithText("45 000 ₽").assertDoesNotExist()
        compose.onNodeWithText(staleStrip).assertDoesNotExist()
        assertEquals(listOf("week", "week", "month"), requestedPeriods.toList())
    }

    @Test
    fun changedSession_readsItsOwnWeekBeforeOldResponseFinishes() {
        val round = AtomicInteger()
        val previous = hold(earnings("week", 45000))
        start { period ->
            if (round.incrementAndGet() == 1) previous.waitForResponse() else earnings(period, 66000)
        }
        render()
        waitFor { previous.arrived.count == 0L }
        compose.runOnIdle { ApiClient.saveToken(token(102)) }
        awaitText("66 000 ₽")
        assertEquals(listOf("Bearer ${token(101)}", "Bearer ${token(102)}"), requestedOwners.toList())
        previous.release.countDown()
        waitFor { previous.returned.count == 0L }
        compose.waitForIdle()
        compose.onNodeWithText("66 000 ₽").assertIsDisplayed()
        compose.onNodeWithText("45 000 ₽").assertDoesNotExist()
        compose.onNodeWithText(fullError).assertDoesNotExist()
    }

    @Test
    fun mismatchedPeriodResponse_neverAppearsUnderSelectedWeek() {
        start { earnings("month", 45000) }
        render()
        waitFor { isShown(fullError) || isShown("45 000 ₽") }
        compose.onNodeWithText("45 000 ₽").assertDoesNotExist()
        compose.onNodeWithText(fullError).assertIsDisplayed()
        assertEquals(listOf("week"), requestedPeriods.toList())
    }

    @Test
    fun returningToInitialPeriodBeforeRecomposition_readsFinalWeek() {
        val week = AtomicInteger()
        start { period ->
            earnings(period, if (period != "week") 22000 else if (week.incrementAndGet() == 1) 45000 else 46000)
        }
        render()
        awaitText("45 000 ₽")
        val month = clickAction("Месяц")
        val original = clickAction("Неделя")
        compose.runOnIdle {
            month()
            original()
        }

        awaitText("46 000 ₽")
        compose.onNodeWithText("Неделя").assertIsSelected()
        compose.onNodeWithText("22 000 ₽").assertDoesNotExist()
        assertEquals(2, requestedPeriods.count { it == "week" })
    }

    @Test
    fun retryRetainedAfterLeaving_doesNotSendARequest() {
        start { MockResponse().setResponseCode(503) }
        render()
        awaitText(fullError)
        val retry = clickAction("Повторить")
        compose.runOnIdle { mounted.value = false }
        compose.waitForIdle()
        compose.runOnIdle { retry() }
        compose.waitForIdle()

        assertEquals(listOf("week"), requestedPeriods.toList())
        compose.onNodeWithText(fullError).assertDoesNotExist()
    }
}
