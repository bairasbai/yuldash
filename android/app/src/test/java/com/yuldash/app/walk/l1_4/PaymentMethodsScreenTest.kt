package com.yuldash.app.walk.l1_4

import android.app.Application
import android.content.Context
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.AppLanguage
import com.yuldash.app.LocalAppLanguage
import com.yuldash.app.NavSignals
import com.yuldash.app.PayMethods
import com.yuldash.app.PaymentMethodsScreen
import com.yuldash.app.Screen
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.TaxiPaymentChanges
import com.yuldash.app.data.TaxiPaymentOrder
import com.yuldash.app.data.TaxiPaymentPhase
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.Base64
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * Способ расчёта на живой поездке (PaymentMethodsScreen.kt).
 *
 * R1 — нет активного заказа: выбор уходит вызывающему мгновенно, без сети (это память на
 * будущий заказ, серверу про неё знать ещё нечего).
 * R2 — есть активный заказ: приложение узнаёт о выборе (зовёт onPick) ТОЛЬКО после ответа
 * сервера, не раньше. Раньше `onPick`/галочка срабатывали сразу, а отправка уходила молча:
 * пропал интернет на секунду — пассажир уверен, что предупредил водителя, а тот ждёт прежний
 * расчёт.
 * R3 — неясный итог открывает только проверку GET. Аргумент 2xx должен совпасть с выбором.
 * R4 — пока первый выбор летит, второй тап по другому способу не улетает вторым запросом:
 * после всего сценария сервер обязан увидеть РОВНО один запрос.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h800dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class PaymentMethodsScreenTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var server: MockWebServer
    private val context get() = ApplicationProvider.getApplicationContext<Context>()
    private val calls = AtomicInteger(0)
    private val reads = AtomicInteger(0)
    private val successfulReads = AtomicInteger(0)
    private val route = mutableStateOf(Screen.PaymentMethods)

    private fun token(id: Int): String = "e30." + Base64.getUrlEncoder().withoutPadding()
        .encodeToString("{\"sub\":\"$id\"}".toByteArray()) + ".local"

    private fun startServer(
        orderMethod: () -> String = { "cash" },
        responseMethod: () -> String = { "sbp" },
        beforeOrderRead: (Int) -> Unit = {},
        code: (RecordedRequest) -> Int,
    ) {
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    if (request.method == "GET" && request.path == "/instant/orders/55") {
                        beforeOrderRead(reads.incrementAndGet())
                        return MockResponse().setBody(
                            "{\"id\":55,\"role\":\"passenger\",\"status\":\"accepted\",\"payment_method\":\"${orderMethod()}\"}",
                        ).also { successfulReads.incrementAndGet() }
                    }
                    if (request.method != "POST" || request.path != "/instant/orders/55/payment") {
                        return MockResponse().setResponseCode(404)
                    }
                    calls.incrementAndGet()
                    val status = code(request)
                    return MockResponse().setResponseCode(status).setBody(
                        if (status in 200..299) "{\"payment_method\":\"${responseMethod()}\",\"changed\":true}" else "{}",
                    )
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 8_000
        ApiClient.init(context)
        ApiClient.saveToken(token(101))
    }

    @Before fun prepare() {
        ApiClient.resetForTest()
    }

    @After fun cleanup() {
        NavSignals.activeTaxiTrip.value = 0
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        if (::server.isInitialized) server.shutdown()
    }

    private fun render(current: String, activeOrderId: Int, onPick: (String) -> Unit = {}) {
        NavSignals.activeTaxiTrip.value = activeOrderId
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                PaymentMethodsScreen(
                    current = current,
                    onPick = onPick,
                    onBack = { route.value = Screen.PaymentInfo },
                    activeOrderId = activeOrderId,
                    navigationScreen = route,
                )
            }
        }
        if (activeOrderId > 0) {
            compose.waitUntil(5_000) { reads.get() >= 1 }
            compose.waitUntil(5_000) {
                runCatching { compose.onNodeWithText("Переведёшь на телефон водителя").assertIsEnabled() }.isSuccess
            }
        }
    }

    @Test
    fun noActiveOrder_picksImmediately_withoutAnyNetworkCall() {
        startServer { 200 }
        var picked: String? = null
        render(current = PayMethods.CASH, activeOrderId = 0, onPick = { picked = it })

        compose.onNodeWithText("Переведёшь на телефон водителя").performClick()

        assertEquals(PayMethods.SBP, picked)
        assertEquals("activeOrderId=0 не должен звонить на сервер", 0, calls.get())
    }

    @Test
    fun activeOrder_onPickFiresOnlyAfterServerConfirms() {
        // Ответ сервера нарочно задержан настоящим latch (а не заморозкой часов Compose):
        // сама отправка идёт в фоновом потоке через реальный MockWebServer, и частичный
        // прогон кадра может случайно докрутить короткий ответ до конца. Latch даёт точно
        // наблюдаемое «запрос точно ещё летит».
        val latch = java.util.concurrent.CountDownLatch(1)
        startServer { latch.await(5, java.util.concurrent.TimeUnit.SECONDS); 200 }
        var picked: String? = null
        render(current = PayMethods.CASH, activeOrderId = 55, onPick = { picked = it })

        compose.onNodeWithText("Переведёшь на телефон водителя").performClick()
        compose.waitUntil(2_000) { calls.get() == 1 }
        // Ответ ещё не пришёл (висит на latch) — вызывающий ещё не узнал о выборе.
        assertEquals("onPick не должен звать раньше ответа сервера", null, picked)

        latch.countDown()
        // Ответ дочитывается на Dispatchers.IO — waitForIdle() его не ждёт (как и в тесте R4 ниже).
        compose.waitUntil(5_000) { picked != null }
        assertEquals(PayMethods.SBP, picked)
    }

    @Test
    fun activeOrder_lostReply_onlyReadsToVerify() {
        val method = java.util.concurrent.atomic.AtomicReference("cash")
        startServer(orderMethod = method::get) { 503 }
        var picked: String? = null
        render(current = PayMethods.CASH, activeOrderId = 55, onPick = { picked = it })
        compose.onNodeWithText("Переведёшь на телефон водителя").performClick()
        compose.waitUntil(5_000) {
            compose.onAllNodesWithText("Проверить способ оплаты").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Переведёшь на телефон водителя").assertIsNotEnabled()
        assertEquals(1, calls.get())
        assertEquals(null, picked)

        compose.onNodeWithText("Проверить способ оплаты").performClick()
        compose.waitUntil(5_000) { reads.get() == 3 }
        compose.waitUntil(5_000) {
            runCatching { compose.onNodeWithText("Проверить способ оплаты").assertIsEnabled() }.isSuccess
        }
        assertEquals(null, picked)
        assertEquals(1, calls.get())

        method.set("sbp")
        compose.onNodeWithText("Проверить способ оплаты").performClick()
        compose.waitUntil(5_000) { picked == PayMethods.SBP }
        assertEquals(4, reads.get())
        assertEquals(1, calls.get())
    }

    @Test
    fun activeOrder_wrongMethodInSuccessfulResponseDoesNotChangePreference() {
        startServer(responseMethod = { "cash" }) { 200 }
        var picked: String? = null
        render(current = PayMethods.CASH, activeOrderId = 55, onPick = { picked = it })
        compose.onNodeWithText("Переведёшь на телефон водителя").performClick()
        compose.waitUntil(5_000) {
            compose.onAllNodesWithText("Проверить способ оплаты").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(null, picked)
        assertEquals(1, calls.get())
        compose.onNodeWithText("Переведёшь на телефон водителя").assertIsNotEnabled()
    }

    @Test
    fun activeOrder_explicitRejectionLeavesMethodAvailableForNewChoice() {
        startServer { 409 }
        var picked: String? = null
        render(current = PayMethods.CASH, activeOrderId = 55, onPick = { picked = it })
        compose.onNodeWithText("Переведёшь на телефон водителя").performClick()
        compose.waitUntil(5_000) {
            compose.onAllNodesWithText("Не получилось изменить способ оплаты. Выбери способ ещё раз.")
                .fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Переведёшь на телефон водителя").assertIsEnabled()
        assertEquals(1, calls.get())
        assertEquals(null, picked)
    }

    @Test
    fun activeOrder_quickReturnDuringOldPreflightDoesNotSendPost() {
        val releaseRead = CountDownLatch(1)
        startServer(beforeOrderRead = { if (it == 2) check(releaseRead.await(5, TimeUnit.SECONDS)) }) { 200 }
        var picked: String? = null
        render(current = PayMethods.CASH, activeOrderId = 55, onPick = { picked = it })
        compose.onNodeWithText("Переведёшь на телефон водителя").performClick()
        compose.waitUntil(5_000) { reads.get() == 2 }
        try {
            // AnimatedContent can keep this composition mounted after the destination changes.
            compose.runOnIdle { route.value = Screen.PaymentInfo }
            compose.onNodeWithText("Переведёшь на телефон водителя").assertIsNotEnabled()
            compose.runOnIdle { route.value = Screen.PaymentMethods }
        } finally {
            releaseRead.countDown()
        }
        compose.waitUntil(5_000) {
            val order = TaxiPaymentOrder(ApiClient.queueSessionGeneration(), 55)
            successfulReads.get() >= 2 && TaxiPaymentChanges.live.states.value[order]?.phase != TaxiPaymentPhase.SENDING
        }
        assertEquals(0, calls.get())
        assertEquals(null, picked)
    }

    @Test
    fun sameOrderRepublishedWhilePostIsPending_requiresAnotherReadBeforeSelecting() {
        val releasePost = CountDownLatch(1)
        val releaseNextRead = CountDownLatch(1)
        startServer(beforeOrderRead = { if (it == 3) releaseNextRead.await(5, TimeUnit.SECONDS) }) {
            releasePost.await(5, TimeUnit.SECONDS)
            200
        }
        var picked: String? = null
        render(current = PayMethods.CASH, activeOrderId = 55, onPick = { picked = it })
        compose.onNodeWithText("Переведёшь на телефон водителя").performClick()
        compose.waitUntil(5_000) { calls.get() == 1 }
        try {
            compose.runOnIdle { NavSignals.activeTaxiTrip.value = 55 }
        } finally {
            releasePost.countDown()
        }
        try {
            compose.waitUntil(5_000) { reads.get() == 3 }
            compose.onNodeWithContentDescription("Выбрано").assertDoesNotExist()
            assertEquals(null, picked)
        } finally {
            releaseNextRead.countDown()
        }
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasContentDescription("Выбрано") and hasText("Отдашь деньги водителю в конце поездки"))
                .fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(null, picked)
        assertEquals(1, calls.get())
    }

    @Test
    fun sameOrderRepublishedWhileChecking_doesNotInheritTheOldVerification() {
        val releaseVerification = CountDownLatch(1)
        val method = java.util.concurrent.atomic.AtomicReference("cash")
        startServer(orderMethod = method::get, beforeOrderRead = {
            if (it == 3) check(releaseVerification.await(5, TimeUnit.SECONDS))
        }) { 503 }
        var picked: String? = null
        render(current = PayMethods.CASH, activeOrderId = 55, onPick = { picked = it })
        compose.onNodeWithText("Переведёшь на телефон водителя").performClick()
        compose.waitUntil(5_000) {
            runCatching { compose.onNodeWithText("Проверить способ оплаты").assertIsEnabled() }.isSuccess
        }
        method.set("sbp")
        compose.onNodeWithText("Проверить способ оплаты").performClick()
        compose.waitUntil(5_000) { reads.get() == 3 }
        try {
            compose.runOnIdle { NavSignals.activeTaxiTrip.value = 55 }
        } finally {
            releaseVerification.countDown()
        }
        compose.waitUntil(5_000) { successfulReads.get() == 3 }
        compose.waitUntil(5_000) {
            runCatching { compose.onNodeWithText("Проверить способ оплаты").assertIsEnabled() }.isSuccess
        }
        compose.onNodeWithText("Переведёшь на телефон водителя").assertIsNotEnabled()
        assertEquals(null, picked)
        assertEquals(1, calls.get())
        assertEquals(3, reads.get())
    }

    @Test
    fun activeOrder_secondTapDuringFlight_sendsExactlyOneRequestTotal() {
        // Ответ нарочно задержан настоящим latch (а не заморозкой часов Compose): сама
        // отправка идёт в фоновом потоке через реальный MockWebServer, и на быстром localhost
        // первый запрос мог бы полностью завершиться за то же время, что уходит на обработку
        // кадра — тогда "второй тап" на самом деле пришёлся бы уже ПОСЛЕ ответа, ничего не
        // проверяя. Latch даёт точно наблюдаемое «первый запрос точно ещё летит».
        val latch = java.util.concurrent.CountDownLatch(1)
        startServer { latch.await(5, java.util.concurrent.TimeUnit.SECONDS); 200 }
        var picked: String? = null
        render(current = PayMethods.CASH, activeOrderId = 55, onPick = { picked = it })

        compose.onNodeWithText("Переведёшь на телефон водителя").performClick()   // SBP: запрос #1 летит
        compose.waitUntil(5_000) { calls.get() == 1 }   // запрос реально дошёл до сервера и висит
        // Второй тап по ДРУГОМУ способу, пока первый ответ ещё не пришёл. Если бы `занято`
        // не выключал остальные строки, это был бы второй, гоночный запрос.
        runCatching { compose.onNodeWithText("Обсудишь с водителем").performClick() }

        latch.countDown()
        compose.waitUntil(5_000) { picked != null }
        compose.waitForIdle()

        assertEquals("за весь сценарий должен уйти ровно один запрос", 1, calls.get())
        assertEquals("выигравшим обязан остаться первый тап (СБП)", PayMethods.SBP, picked)
    }
}
