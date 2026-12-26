package com.yuldash.app

import android.graphics.Bitmap
import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asAndroidBitmap
import androidx.compose.ui.test.captureToImage
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasScrollToNodeAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeUp
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.ApiClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.io.FileOutputStream
import java.net.InetAddress
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Снимки премиальных экранов такси — чтобы их можно было ПОСМОТРЕТЬ, а не только проверить.
 *
 * Зачем отдельный тест. Тесты держат логику, но не показывают, как экран выглядит: как легли
 * отступы, не наехал ли текст, читается ли цена. Пять экранов, пришедших с премиальной
 * вёрсткой, до сих пор никто не видел живьём — до них не добраться без работающего сервера
 * такси, а он требует Redis. Здесь экран рисуется напрямую с готовым заказом, без сети.
 *
 * Куда кладутся снимки: внешняя папка приложения на устройстве,
 * `/sdcard/Android/data/com.yuldash.app/files/Pictures/premium/`. Забрать: `adb pull`.
 */
@RunWith(AndroidJUnit4::class)
class PremiumTaxiScreenshotTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    @Test
    fun passengerCompleted() = снять("01-пассажир-поездка-завершена") {
        TaxiPassengerCompletedScreen(
            order = заказ(status = "done", role = "passenger"),
            onClose = {}, onNewOrder = {}, onOpenReceipt = {}, onOpenChat = {},
            rateOrder = { _, _, _ -> Result.success(Unit) },
        )
    }

    @Test
    fun driverCompleted() = снять("02-водитель-поездка-завершена") {
        TaxiDriverCompletedScreen(
            order = заказ(status = "done", role = "driver"),
            onReturnToLine = {}, onShiftFinished = {}, onOpenReceipt = {},
            rateOrder = { _, _, _ -> Result.success(Unit) },
            finishShift = { Result.success(Unit) },
        )
    }

    @Test
    fun driverCancelled() = снять("03-водитель-заказ-отменён") {
        TaxiDriverCancelledScreen(
            order = заказ(status = "cancelled", role = "driver").copy(cancelBy = "passenger"),
            onReturnToLine = {}, onShiftFinished = {},
            finishShift = { Result.success(Unit) },
        )
    }

    @Test
    fun searching() = снять("04-поиск-машины") {
        TaxiSearchingScreen(
            order = заказ(status = "searching", role = "passenger"),
            onCancel = {},
            embedded = false,
        )
    }

    @Test
    fun driverHistoryShowsCostWhenCashIsUnmarked() {
        check(!BuildConfig.YULDASH_NATIVE_QA_PINNED_API)
        ApiClient.init(InstrumentationRegistry.getInstrumentation().targetContext)
        check(!ApiClient.isLoggedIn())
        val previous = ApiClient.testBaseUrl
        val mode = mutableStateOf(AppLanguage.Ru to false)
        val openedReceipt = mutableStateOf<Int?>(null)
        val legacyHistory = AtomicBoolean(false)
        val signedOut = CountDownLatch(1)
        MockWebServer().use { server ->
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse =
                    when (request.requestUrl?.encodedPath) {
                        "/driver/taxi-rides" -> MockResponse().setBody(
                            if (legacyHistory.get()) {
                                """{"total_price":917,"total_fee_kop":1551,"total_net_kop":56625,"rides":[{
                                   "order_id":702,"done_at":"2026-12-20T10:00:00Z","from":"В","to":"Г",
                                   "price":317,"fee_kop":951,"net_kop":0,"unpaid_confirmed":true,
                                   "paid":false,"fee_status":"none","payment_method":"cash"},{
                                   "order_id":703,"from":"Д","to":"Е","price":300,"fee_kop":300,"net_kop":27900,
                                   "promo_discount_kop":1800},{
                                   "order_id":704,"from":"Ж","to":"З","price":300,"fee_kop":300,"net_kop":28725,
                                   "promo_comp_kop":625,"paid":true,"payment_method":"yookassa"}]}"""
                            } else {
                                """{"total_price":317,"total_fee_kop":0,"total_net_kop":30749,"rides":[{
                                   "order_id":701,"done_at":"2026-12-20T10:00:00Z","from":"А","to":"Б",
                                   "price":317,"fee_kop":0,"net_kop":30749,"promo_discount_kop":3000,
                                   "promo_comp_kop":2049,"paid":false,"fee_status":"none","payment_method":"cash"}]}"""
                            },
                        )
                        "/instant/orders/701/receipt" -> MockResponse().setBody(
                            """{"order_id":701,"role":"driver","from_text":"А","to_text":"Б",
                               "done_at":"2026-12-20T10:00:00Z","payment_method":"cash","paid":false,
                               "amount":287,"amount_kop":28700,"price_kop":31700,"promo_discount_kop":3000,
                               "driver_fee_kop":951,"driver_net_kop":30749,"driver_gross_kop":31700}"""
                        )
                        "/auth/logout" -> MockResponse().setBody("{}").also { signedOut.countDown() }
                        else -> MockResponse().setResponseCode(404)
                    }
            }
            server.start(InetAddress.getByName("127.0.0.1"), 0)
            try {
                ApiClient.testBaseUrl = "http://127.0.0.1:${server.port}"
                ApiClient.saveToken("e30.eyJzdWIiOiIxOSJ9.fixture")
                composeRule.setContent {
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
                for (language in AppLanguage.entries) for (dark in listOf(false, true)) {
                    composeRule.runOnIdle { mode.value = language to dark }
                    val ru = language == AppLanguage.Ru
                    val label = if (ru) "Стоимость поездок" else "Сәфәрҙәр хаҡы"
                    composeRule.waitUntil(15_000) {
                        composeRule.onAllNodesWithText(if (ru) "Не отмечено" else "Билдәләнмәгән")
                            .fetchSemanticsNodes().isNotEmpty()
                    }
                    val historyList = composeRule.onNode(hasScrollToNodeAction())
                    historyList.performScrollToNode(hasText(label))
                    composeRule.onNodeWithText(label).assertIsDisplayed()
                    composeRule.onNodeWithText(if (ru) "Пассажиры заплатили" else "Юлаусылар түләне").assertDoesNotExist()
                    val compensation = if (ru) "Возврат Юлдаша" else "Юлдаш ҡайтарыуы"
                    historyList.performScrollToNode(hasText(compensation))
                    composeRule.onNodeWithText(if (ru) "Промокод" else "Ташлама коды").assertIsDisplayed()
                    composeRule.onNodeWithText(compensation).assertIsDisplayed()
                    composeRule.onNodeWithText("− 30 ₽").assertIsDisplayed()
                    composeRule.onNodeWithText("+ 20,49 ₽").assertIsDisplayed()
                    снимок("driver-history-cost-$language-$dark")
                }
                composeRule.onNodeWithText("А → Б").performScrollTo().performClick()
                composeRule.runOnIdle { assertEquals(701, openedReceipt.value) }
                composeRule.waitUntil(15_000) {
                    composeRule.onAllNodesWithText("287 ₽").fetchSemanticsNodes().isNotEmpty()
                }
                composeRule.onNodeWithText("Сәфәр ентеклектәре").assertIsDisplayed()
                composeRule.onAllNodesWithText("287 ₽").onFirst().assertIsDisplayed()
                composeRule.onNodeWithText("Түләнгән", substring = true).assertDoesNotExist()
                снимок("driver-history-receipt-ba-dark")
                legacyHistory.set(true)
                composeRule.runOnIdle { openedReceipt.value = null }
                composeRule.waitUntil(15_000) {
                    composeRule.onAllNodesWithText("Һуңғы сәфәрҙәр өсөн таҙа").fetchSemanticsNodes().isNotEmpty()
                }
                val historyList = composeRule.onNode(hasScrollToNodeAction())
                val promo = hasText("Ташлама коды")
                val compensation = hasText("Юлдаш ҡайтарыуы")
                val oldRide = hasText("В → Г")
                val discountOnly = hasText("Д → Е")
                val compensationOnly = hasText("Ж → З")
                historyList.performScrollToNode(oldRide)
                composeRule.onNode(oldRide and hasText("0 ₽") and !promo and !compensation).assertIsDisplayed()
                historyList.performScrollToNode(discountOnly)
                composeRule.onNode(discountOnly and promo and hasText("− 18 ₽") and !compensation).assertIsDisplayed()
                historyList.performScrollToNode(compensationOnly)
                composeRule.onNode(compensationOnly and compensation and hasText("+ 6,25 ₽") and
                    hasText("Онлайн түләү") and !promo).assertIsDisplayed()
            } finally {
                try {
                    if (ApiClient.isLoggedIn()) {
                        ApiClient.logout()
                        check(signedOut.await(10, TimeUnit.SECONDS))
                    }
                } finally {
                    ApiClient.testBaseUrl = previous
                }
            }
        }
    }

    @Test
    fun searchAndCancellationHistory() {
        check(!BuildConfig.YULDASH_NATIVE_QA_PINNED_API)
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = when (request.requestUrl?.encodedPath) {
                "/instant/orders/mine" -> MockResponse().setBody(
                    """[{"id":71,"role":"passenger","status":"cancelled","from_text":"А","to_text":"Б",
                       "cancel_fee_now_kop":12300,"cancel_fee_kop":7550,"paid":false}]"""
                )
                "/instant/nearby-drivers" -> MockResponse().setBody("""{"drivers":[]}""")
                else -> MockResponse().setResponseCode(404)
            }
        }
        server.start()
        val previous = ApiClient.testBaseUrl
        val mode = mutableStateOf(Triple(AppLanguage.Ru, false, false))
        try {
            ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
            composeRule.setContent {
                val (language, dark, history) = mode.value
                CompositionLocalProvider(LocalAppLanguage provides language, LocalNightRide provides dark) {
                    YuldashTheme(darkTheme = dark) {
                        if (history) {
                            MyTaxiTripsScreen(onBack = {}, onOpenReceipt = { error("Unexpected receipt") })
                        } else {
                            TaxiSearchingScreen(
                                order = заказ("searching", "passenger"), onCancel = {}, embedded = false,
                                mapContent = { androidx.compose.foundation.layout.Box(it) },
                            )
                        }
                    }
                }
            }
            for (language in AppLanguage.entries) for (dark in listOf(false, true)) {
                for (history in listOf(false, true)) {
                    composeRule.runOnIdle { mode.value = Triple(language, dark, history) }
                    val label = when {
                        history && language == AppLanguage.Ru -> "Плата за отмену: 75,50 ₽"
                        history -> "Кире алыу өсөн түләү: 75,50 ₽"
                        language == AppLanguage.Ru -> "Подбираем водителя"
                        else -> "Йөрөтөүсе эҙләйбеҙ"
                    }
                    composeRule.waitUntil(15000) {
                        composeRule.onAllNodesWithText(label).fetchSemanticsNodes().isNotEmpty()
                    }
                    composeRule.onNodeWithText(label).assertIsDisplayed()
                    снимок("sync-$language-$dark-$history")
                }
            }
        } finally {
            ApiClient.testBaseUrl = previous
            server.shutdown()
        }
    }

    @Test
    fun driverCancelledScrolledDown() = снять("05-водитель-отмена-прокручено", прокрутить = true) {
        TaxiDriverCancelledScreen(
            order = заказ(status = "cancelled", role = "driver").copy(cancelBy = "passenger"),
            onReturnToLine = {}, onShiftFinished = {},
            finishShift = { Result.success(Unit) },
        )
    }

    @Test
    fun driverCompletedScrolledDown() = снять("06-водитель-завершено-прокручено", прокрутить = true) {
        TaxiDriverCompletedScreen(
            order = заказ(status = "done", role = "driver"),
            onReturnToLine = {}, onShiftFinished = {}, onOpenReceipt = {},
            rateOrder = { _, _, _ -> Result.success(Unit) },
            finishShift = { Result.success(Unit) },
        )
    }

    @Test
    fun экранОтменыДокручиваетсяДоДенег() {
        composeRule.setContent {
            YuldashTheme {
                TaxiDriverCancelledScreen(
                    order = заказ(status = "cancelled", role = "driver").copy(cancelBy = "passenger"),
                    onReturnToLine = {}, onShiftFinished = {},
                    finishShift = { Result.success(Unit) },
                )
            }
        }
        composeRule.waitForIdle()
        // Не жест, а прямая команда «доведи до видимой области». Упадёт — экран не прокручивается.
        // Берём НИЖНИЙ текст карточки, а не заголовок: заголовок виден и без прокрутки.
        composeRule.onNodeWithText("Отмена произошла до платного окна.")
            .performScrollTo().assertIsDisplayed()
        composeRule.waitForIdle()
        снимок("07-отмена-докручено-до-денег")
    }

    // ---------------------------------------------------------------- служебное

    private fun снять(
        имя: String,
        прокрутить: Boolean = false,
        экран: @androidx.compose.runtime.Composable () -> Unit,
    ) {
        composeRule.setContent { YuldashTheme { экран() } }
        composeRule.waitForIdle()
        // Проверка «влезает ли всё»: гоним экран до низа и смотрим, что видно после прокрутки.
        if (прокрутить) {
            repeat(6) { composeRule.onRoot().performTouchInput { swipeUp() } }
            composeRule.waitForIdle()
        }
        снимок(имя)
    }

    private fun снимок(имя: String) {
        val bitmap: Bitmap = composeRule.onRoot().captureToImage().asAndroidBitmap()
        val папка = File(
            InstrumentationRegistry.getInstrumentation().targetContext
                .getExternalFilesDir("Pictures"), "premium",
        ).apply { mkdirs() }
        FileOutputStream(File(папка, "$имя.png")).use {
            bitmap.compress(Bitmap.CompressFormat.PNG, 100, it)
        }
    }

    /** Обычный городской заказ: Баймак, три с половиной километра, наличными. */
    private fun заказ(status: String, role: String) = InstantOrderDto(
        id = 90_001,
        status = status,
        role = role,
        canRate = status == "done",
        fromLat = 52.5931,
        fromLng = 58.3186,
        toLat = 52.6076,
        toLng = 58.3338,
        fromText = "ул. Ленина, 12",
        toText = "ул. Гагарина, 8",
        category = "standard",
        paymentMethod = "cash",
        priceEstimate = 350,
        priceFinal = 350,
        distanceKm = 3.8,
        etaMin = 12.0,
        driverId = 77,
        offerExpiresAt = null,
        cancelBy = "",
        cancelReason = "",
        surgeK = 1.0,
        waitingStartedAt = null,
        waitingFeeKop = 0,
        cancelFeeKop = 0,
        noShow = false,
        waitFreeMin = 5,
        waitFeeRubPerMin = 5,
        noShowAt = null,
        cancelFeeNowKop = 0,
        passengerRating = 4.8,
        passengerTrips = 24,
        driverName = "Ильдар",
        driverCar = "Kia Rio",
        driverCarColor = "серебристый",
        driverVerified = true,
        driverRating = 4.9,
        driverPhone = "+7 927 000-00-00",
        passengerName = "Айгуль",
        passengerPhone = "+7 927 111-11-11",
        driverTrips = 312,
        driverFrom = "Баймак",
        driverPlate = "А123ВС 02",
    )
}
