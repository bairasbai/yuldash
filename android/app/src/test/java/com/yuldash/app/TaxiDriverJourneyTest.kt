package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.*
import androidx.compose.ui.unit.Density
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import okhttp3.mockwebserver.*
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
    private var rejectFirst = false
    private var pickupPending = false
    @Volatile private var status = "offered"
    private val expiry = Instant.now().plusSeconds(600).toString()

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken("local-driver-journey")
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
                        path == "/instant/driver/offer" -> json("""{"offer":${if (status == "offered") order() else "null"},"blocked":""}""")
                        path == "/instant/demand" -> json("""{"zones":[]}""")
                        path == "/instant/orders/71" -> json(order())
                        request.method == "POST" && path in listOf("/instant/orders/71/accept", "/instant/orders/71/arrived", "/instant/orders/71/onboard", "/instant/orders/71/done") -> {
                            assertEquals("Bearer local-driver-journey", request.getHeader("Authorization"))
                            writes.add(path.substringAfterLast('/'))
                            if (rejectFirst && writes.size == 1) return json("""{"detail":"Тестовый отказ принятия"}""", 503)
                            val action = writes.last()
                            val expected = mapOf("accept" to "offered", "arrived" to "accepted", "onboard" to "arriving", "done" to "onboard")
                            if (status != expected.getValue(action)) return json("{}", 409)
                            status = mapOf("accept" to "accepted", "arrived" to "arriving", "onboard" to "onboard", "done" to "done").getValue(action)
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

    @Test fun settledOfferDoesNotWarnAboutUnknownPickup() {
        mount()
        waitForText("Принять")
        compose.onNodeWithText("Доплата за подачу ещё не рассчитана и не входит в сумму.").assertDoesNotExist()
        assertTrue(writes.isEmpty())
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

    private fun mount(language: AppLanguage = AppLanguage.Ru, fontScale: Float? = null) {
        compose.setContent {
            val density = LocalDensity.current
            if (mounted.value) CompositionLocalProvider(
                LocalAppLanguage provides language,
                LocalDensity provides if (fontScale == null) density else Density(density.density, fontScale),
            ) {
                val id = openedOrder.value
                if (id == null) {
                    InstantDriverOnlineController(online = true, mapContent = { Box(it) },
                        onOpenTrip = { openedOrder.value = it })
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
