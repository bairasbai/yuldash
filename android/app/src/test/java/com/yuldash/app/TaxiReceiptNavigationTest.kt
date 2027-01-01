package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.*
import androidx.lifecycle.viewmodel.compose.LocalViewModelStoreOwner
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.TaxiOrderAttempt
import okhttp3.mockwebserver.*
import org.json.JSONObject
import com.yuldash.app.data.toInstantOrderDto
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.CopyOnWriteArrayList

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiReceiptNavigationTest {
    @get:Rule val compose = createComposeRule()
    private val owner = object : ViewModelStoreOwner { override val viewModelStore = ViewModelStore() }
    private val mounted = mutableStateOf(true)
    private lateinit var vm: YuldashViewModel
    private lateinit var server: MockWebServer
    private val receiptTokens = CopyOnWriteArrayList<String>()
    private val cashTokens = CopyOnWriteArrayList<String>()
    private val requests = CopyOnWriteArrayList<String>()   // все запросы к серверу — для показаний таймаута
    @Volatile private var paid = false
    private var role = "passenger"
    private var firstReceiptBody: String? = null
    private var firstFailure = 0
    private var orderReply = """{"id":71,"role":"driver","status":"done","for_other":false,"can_rate":true}"""
    private var breakdownHistory = false
    @Volatile private var secondBreakdownOrder: String? = null
    private val availabilityQueries = CopyOnWriteArrayList<String>()

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        NavSignals.openTaxiReceipt.value = 0
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    requests.add("${request.method} ${request.requestUrl!!.encodedPath}")
                    return when (request.requestUrl!!.encodedPath) {
                        "/instant/orders/71/receipt" -> {
                            receiptTokens.add(request.getHeader("Authorization").orEmpty())
                            if (firstFailure != 0 && receiptTokens.size == 1) json("{}", firstFailure)
                            else json(firstReceiptBody?.takeIf { receiptTokens.size == 1 } ?: receipt())
                        }
                        "/instant/orders/71/tip" -> json("""{"already_thanked":false}""")
                        "/instant/orders/72/receipt" -> if (secondBreakdownOrder == null) json("{}", 404) else json(
                            JSONObject(receipt()).put("order_id", 72).put("early_finish_reason", "breakdown")
                                .put("for_other", false).toString(),
                        )
                        "/instant/orders/mine" -> if (breakdownHistory) {
                            val orders = if (request.requestUrl?.queryParameter("limit") == "50") orderReply else ""
                            json("""{"items":[$orders]}""")
                        } else json("{}", 404)
                        "/instant/orders/71" -> if (breakdownHistory) json(orderReply) else json("{}", 404)
                        "/instant/orders/72" -> secondBreakdownOrder?.let { json(it) } ?: json("{}", 404)
                        "/instant/availability" -> {
                            availabilityQueries.add(request.requestUrl?.encodedQuery.orEmpty())
                            json("""{"enabled":false,"reason":"city_off"}""")
                        }
                        "/instant/orders/71/cash-received" -> {
                            cashTokens.add(request.getHeader("Authorization").orEmpty())
                            paid = true
                            json("""{"status":"paid"}""")
                        }
                        else -> json("{}", 404)
                    }
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 1000
        vm = ViewModelProvider(owner, object : ViewModelProvider.Factory {
            @Suppress("UNCHECKED_CAST") override fun <T : ViewModel> create(modelClass: Class<T>): T =
                YuldashViewModel(SavedStateHandle(mapOf("yuldash_screen" to "Support"))) as T
        })[YuldashViewModel::class.java]
    }

    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        owner.viewModelStore.clear()
        NavSignals.openTaxiReceipt.value = 0
        ApiClient.logout()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    @Test fun passengerSignalOpensServerReceiptWithExactKopecks() {
        openThroughSignal()
        verifyReceipt()
        compose.onNodeWithText("Оценить водителя").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText("Наличные получил").assertCountEquals(0)
    }

    @Test fun historicalBreakdownReceiptReadsScopedOrderAndLeavesPickupForManualChoice() {
        breakdownHistory = true
        orderReply = """{"id":71,"role":"passenger","status":"done","early_finish_reason":"breakdown","for_other":true,
            "from_text":"Историческая подача","to_text":"Адрес из прочитанного заказа",
            "from_lat":54.73,"from_lng":55.95,"to_lat":54.75,"to_lng":56.01}"""
        firstReceiptBody = JSONObject(receipt()).put("early_finish_reason", "breakdown").toString()
        ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.signature")
        val context = ApplicationProvider.getApplicationContext<Context>()
        assertTrue(TaxiOrderAttempt.setBreakdownSchedulePending(context, ApiClient.queueSessionGeneration(), 71, true))
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalViewModelStoreOwner provides owner,
                LocalAppLanguage provides AppLanguage.Ru, LocalPoolingNativeMapEnabled provides false) { YuldashApp() }
        }
        compose.runOnIdle { vm.screen.value = Screen.MyTaxiTrips }
        waitForText("Нажми, чтобы открыть чек")
        compose.onNode(hasText("Нажми, чтобы открыть чек") and hasClickAction()).performClick()
        waitForText("Новый заказ")
        compose.onNodeWithText("Новый заказ").performScrollTo().performClick()
        waitForText("Выбери точку подачи")
        waitForText("Адрес из прочитанного заказа")
        waitForText("Мои предзаказы")
        compose.onNodeWithText("Новый заказ не создан.").assertDoesNotExist()
        waitOrExplain("доступность проверена без подстановки GPS") { availabilityQueries.isNotEmpty() }
        assertTrue(availabilityQueries.all { it.isEmpty() })
        assertEquals(1, requests.count { it == "GET /instant/orders/71" })
        assertTrue(requests.none { it == "POST /instant/orders/attempt/v2" || it.startsWith("GET /instant/nearby-drivers") })
        compose.onNodeWithText("Заказать").assertIsNotEnabled()

        secondBreakdownOrder = JSONObject(orderReply).put("id", 72).put("for_other", false)
            .put("to_text", "Второй пункт назначения")
            .put("breakdown_stop", JSONObject().put("lat", 54.748).put("lng", 55.98)).toString()
        compose.runOnIdle { vm.screen.value = Screen.MyTaxiTrips }
        waitForText("Мои поездки на такси")
        compose.runOnIdle { NavSignals.openTaxiReceipt.value = 72 }
        waitForText("Новый заказ")
        compose.onNodeWithText("Новый заказ").performScrollTo().performClick()
        waitForText("Второй пункт назначения")
        compose.onNodeWithText("Адрес из прочитанного заказа").assertDoesNotExist()
        compose.onNodeWithText("Мои предзаказы").assertDoesNotExist()
        waitOrExplain("доступность проверена по точке второго заказа") {
            availabilityQueries.contains("lat=54.748&lng=55.98")
        }
        assertEquals(1, requests.count { it == "GET /instant/orders/72" })
        assertTrue(requests.none { it == "POST /instant/orders/attempt/v2" })
    }

    @Test fun passengerReceiptRespectsExplicitRatingDenial() {
        orderReply = """{"can_rate":false}"""
        verifyPassengerReceiptWithoutRating()
    }

    @Test fun passengerReceiptRejectsStringInsteadOfBoolean() {
        orderReply = """{"can_rate":"true"}"""
        verifyPassengerReceiptWithoutRating()
    }

    @Test fun passengerReceiptRejectsExplicitNull() {
        orderReply = """{"can_rate":null}"""
        verifyPassengerReceiptWithoutRating()
    }

    private fun verifyPassengerReceiptWithoutRating() {
        openThroughSignal()
        verifyReceipt()
        compose.onNodeWithText("Оценить водителя").assertDoesNotExist()
        assertFalse("POST /instant/orders/71/rate" in requests)
    }

    @Test fun legacyPassengerReceiptWithoutRatingFlagStillAllowsRating() {
        orderReply = "{}"
        openThroughSignal()
        verifyReceipt()
        compose.onNodeWithText("Оценить водителя").performScrollTo().assertIsDisplayed()
    }

    @Test fun driverSignalOpensReceiptAndCashAcknowledgement() {
        role = "driver"
        openThroughSignal()
        verifyReceipt()
        waitForText("Оценить пассажира")
        compose.onNodeWithText("Оценить пассажира").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Наличные получил").performScrollTo().performClick()
        waitOrExplain("нет отметки «Оплачено»") {
            compose.onAllNodesWithText("Оплачено", substring = true).fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(listOf("Bearer local-receipt-driver"), cashTokens.toList())
        assertEquals(2, receiptTokens.size)
        compose.onAllNodesWithText("Наличные получил").assertCountEquals(0)
        compose.onNodeWithText("Оплачено", substring = true).performScrollTo().assertIsDisplayed()
    }

    @Test fun guestReceiptKeepsMoneyAndHidesRatingEvenOnPermissiveServer() {
        orderReply = JSONObject(orderReply).put("for_other", true).toString()
        verifyDriverReceiptWithoutRating()
    }

    @Test fun unavailableRatingCheckDoesNotBlockReceipt() {
        orderReply = "{}"
        verifyDriverReceiptWithoutRating()
    }

    private fun verifyDriverReceiptWithoutRating() {
        role = "driver"
        openThroughSignal()
        verifyReceipt()
        assertFalse("GET /instant/orders/71" in requests)
        compose.onNodeWithText("Наличные получил").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Оценить пассажира").assertDoesNotExist()
        assertFalse("POST /instant/orders/71/rate" in requests)
    }

    @Test fun ratingNeedsBothExplicitFlagsForThisDriverAndCompletedOrder() {
        fun checkReply(key: String, value: Any?) =
            JSONObject(orderReply).put(key, value).toInstantOrderDto().canRate
        assertTrue(JSONObject(orderReply).toInstantOrderDto().canRate)
        assertFalse(checkReply("id", 0))
        assertFalse(checkReply("status", "onboard"))
        assertFalse(checkReply("role", "unknown"))
        assertFalse(checkReply("can_rate", "true"))
        assertFalse(checkReply("can_rate", false))
        assertFalse(checkReply("can_rate", null))
        assertFalse(checkReply("for_other", true))
        assertFalse(checkReply("for_other", null))
        assertFalse(checkReply("for_other", "false"))
    }

    @Test fun loadFailureCanRetrySameOrderWithoutLosingNavigation() {
        firstFailure = 503
        openThroughSignal()
        waitForText("Повторить")
        compose.onAllNodesWithText("350,50 ₽").assertCountEquals(0)
        compose.onNodeWithText("Повторить").performClick()
        verifyReceipt(expectedReads = 2)
    }

    @Test fun passengerReceiptWithoutAmountCanRetry() {
        verifyReceiptWithoutAmountCanRetry()
    }

    @Test fun driverReceiptWithoutAmountCanRetry() {
        role = "driver"
        verifyReceiptWithoutAmountCanRetry()
    }

    private fun verifyReceiptWithoutAmountCanRetry() {
        firstReceiptBody = JSONObject(receipt()).apply {
            remove("amount_kop")
            remove("amount")
        }.toString()

        openThroughSignal()
        waitOrExplain("нет завершённого состояния загрузки чека") {
            compose.onAllNodesWithText("Повторить").fetchSemanticsNodes().isNotEmpty() ||
                compose.onAllNodesWithText("Итого").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onAllNodesWithText("0 ₽").assertCountEquals(0)
        compose.onAllNodesWithText("350,50 ₽").assertCountEquals(0)
        compose.onNodeWithText("Итого").assertDoesNotExist()
        compose.onNodeWithText("Поделиться чеком").assertDoesNotExist()
        compose.onNodeWithContentDescription("Поделиться чеком").assertIsNotEnabled()
        assertEquals(listOf("Bearer local-receipt-$role"), receiptTokens.toList())

        compose.onNodeWithText("Повторить").assertIsDisplayed().performClick()
        verifyReceipt(expectedReads = 2)
        assertReceiptCanBeShared()
    }

    @Test fun passengerReceiptAcceptsExplicitZeroAmount() {
        verifyExplicitZeroReceipt()
    }

    @Test fun driverReceiptAcceptsExplicitZeroAmount() {
        role = "driver"
        verifyExplicitZeroReceipt()
    }

    private fun verifyExplicitZeroReceipt() {
        firstReceiptBody = """{"order_id":71,"role":"$role","amount_kop":0,"payment_method":"cash","paid":true}"""
        openThroughSignal()
        waitForText("Итого")
        compose.onAllNodesWithText("0 ₽").onFirst().performScrollTo().assertIsDisplayed()
        assertReceiptCanBeShared()
        compose.onNodeWithText("Повторить").assertDoesNotExist()
        assertEquals(listOf("Bearer local-receipt-$role"), receiptTokens.toList())
    }

    @Test fun legacyReceiptUsesTheProvidedWholeRubleAmount() {
        firstReceiptBody = JSONObject(receipt()).apply {
            remove("amount_kop")
            put("amount", 350)
        }.toString()

        openThroughSignal()
        waitForText("Итого")
        compose.onAllNodesWithText("350 ₽").onFirst().performScrollTo().assertIsDisplayed()
        assertReceiptCanBeShared()
        assertEquals(listOf("Bearer local-receipt-$role"), receiptTokens.toList())
    }

    private fun assertReceiptCanBeShared() {
        val shareAction = hasContentDescription("Поделиться чеком") and hasClickAction()
        compose.onNode(shareAction and !hasText("Поделиться чеком")).assertIsEnabled()
        compose.onNode(shareAction and hasText("Поделиться чеком")).assertIsEnabled()
    }

    @Test fun unfinishedOrderShowsPendingInsteadOfInventedReceipt() {
        firstFailure = 409
        openThroughSignal()
        waitForText("Чек ещё не готов")
        compose.onAllNodesWithText("350,50 ₽").assertCountEquals(0)
        assertEquals(1, receiptTokens.size)
        compose.runOnIdle { assertEquals(Screen.TaxiReceipt, vm.screen.value) }
    }

    private fun openThroughSignal() {
        ApiClient.saveToken("local-receipt-$role")
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalViewModelStoreOwner provides owner,
                LocalAppLanguage provides AppLanguage.Ru) { YuldashApp() }
        }
        compose.runOnIdle {
            assertEquals(Screen.Support, vm.screen.value)
            NavSignals.openTaxiReceipt.value = 71
        }
        waitOrExplain("чек не открылся по сигналу") {
            vm.screen.value == Screen.TaxiReceipt && NavSignals.openTaxiReceipt.value == 0
        }
    }

    private fun verifyReceipt(expectedReads: Int = 1) {
        waitForText("350,50 ₽")
        compose.onAllNodesWithText("350,50 ₽").onFirst().performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Итого").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Пункт А").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Пункт Б").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Заказ № 71").performScrollTo().assertIsDisplayed()
        assertEquals(List(expectedReads) { "Bearer local-receipt-$role" }, receiptTokens.toList())
    }
    private fun waitForText(value: String) = waitOrExplain("нет текста «$value»") {
        compose.onAllNodesWithText(value).fetchSemanticsNodes().isNotEmpty()
    }
    // Таймаут здесь в CI выглядел как голое «Condition still not satisfied after 15000 ms»:
    // ни экрана, ни сигнала, ни запросов (2026-09-26, 1 прогон из 3, локально не повторяется).
    // Теперь он сам говорит, где остановились, — чинить по показаниям, а не по догадке.
    // Сообщить Compose о записях состояния, сделанных вне композиции (сигнал из теста, ответы
    // ViewModel). Обычно это делает GlobalSnapshotManager, но в Robolectric он может «уснуть»
    // до конца прогона: сброс главного Looper между тестами выкидывает его отложенную отправку,
    // а флаг «уже отправлено» остаётся поднятым — экран больше не узнаёт об изменениях
    // (CI 2026-09-26: screen=Support, signal=71). Встроенное ожидание Compose делает то же.
    private fun settle() {
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        Snapshot.sendApplyNotifications()
    }
    private fun waitOrExplain(what: String, condition: () -> Boolean) {
        try {
            compose.waitUntil(15000) {
                settle()
                condition()
            }
        } catch (e: ComposeTimeoutException) {
            throw AssertionError(
                "$what: screen=${vm.screen.value}, signal=${NavSignals.openTaxiReceipt.value}, " +
                    "loggedIn=${ApiClient.isLoggedIn()}, запросы=${requests.toList()}", e,
            )
        }
    }
    private fun receipt() = JSONObject("""{"order_id":71,"role":"$role","from_text":"Пункт А","to_text":"Пункт Б","done_at":"2030-01-02T10:30:00Z","distance_km":8.5,"amount":350,"amount_kop":35050,"price_kop":35050,"payment_method":"cash","paid":$paid,"driver_name":"Тестовый водитель","driver_verified":true,"counterparty_id":9,"counterparty_name":"Тестовый участник","my_stars":0,"ride_price":350,"driver_fee_percent":15,"driver_fee_kop":5250,"driver_gross_kop":35050,"driver_net_kop":29800}""").apply {
        val reply = JSONObject(orderReply)
        for (key in listOf("for_other", "can_rate")) {
            if (reply.has(key)) put(key, reply.get(key))
        }
    }.toString()
    private fun json(body: String, code: Int = 200) = MockResponse().setResponseCode(code)
        .setHeader("Content-Type", "application/json").setBody(body)
}
