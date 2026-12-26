package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.hasScrollAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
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
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiDriverDebtJourneyTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var server: MockWebServer
    private val mounted = mutableStateOf(true)
    private val writes = CopyOnWriteArrayList<String>()
    private val debtReads = AtomicInteger()
    private val firstDebtResponse = CountDownLatch(1)
    private lateinit var paymentReply: MockResponse

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken("local-driver-debt-journey")
        ShadowToast.reset()
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = requireNotNull(request.requestUrl).encodedPath
                    if (request.method == "POST") {
                        writes.add(path)
                        return if (path == "/driver/debt/paid") paymentReply else json("{}", 404)
                    }
                    return when (path) {
                        "/driver/debt" -> {
                            if (debtReads.incrementAndGet() == 1 && !firstDebtResponse.await(12, TimeUnit.SECONDS)) {
                                return json("{}", 503)
                            }
                            json("""{"unpaid_kop":12075,"pending_kop":15050,"blocked":false}""")
                        }
                        "/driver/status" -> json("""{"online":false,"verified":false}""")
                        "/taxi/application" -> json("""{"status":"pending"}""")
                        "/driver/bookings" -> json("""{"items":[]}""")
                        "/me" -> json("""{"id":19,"role":"driver"}""")
                        else -> json("{}")
                    }
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 15_000
    }

    @After fun cleanup() {
        firstDebtResponse.countDown()
        compose.runOnIdle { mounted.value = false }
        ApiClient.logout()
        ApiClient.resetForTest()
        NavSignals.payNowDebtKop.value = 0
        ShadowToast.reset()
        server.shutdown()
    }

    @Test fun pendingWithoutLinkDoesNotPromiseRussianLineAccess() = checkPayment(
        AppLanguage.Ru, "Я оплатил", "Проверь статус комиссии.", "pending",
    )

    @Test fun pendingWithoutLinkDoesNotPromiseBashkirLineAccess() = checkPayment(
        AppLanguage.Ba, "Мин түләнем", "Комиссияның торошон тикшер.", "pending",
    )

    @Test fun aClosedInvoiceDoesNotPromiseLineAccess() = checkPayment(
        AppLanguage.Ru, "Я оплатил", "Проверь статус комиссии.", "succeeded",
    )

    @Test fun failedPaymentShowsServerErrorWithoutOpeningLine() = checkPayment(
        AppLanguage.Ru, "Я оплатил", "Синтетическая ошибка оплаты", "error",
    )

    private fun checkPayment(language: AppLanguage, button: String, expected: String, status: String) {
        paymentReply = if (status == "error") {
            json("""{"detail":"Синтетическая ошибка оплаты"}""", 503)
        } else {
            json("""{"status":"$status","method":"yookassa","payment_id":42,"confirmation_url":""}""")
        }
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides language) {
                DriverCabinetScreen(
                    rides = emptyList(), onBack = {}, onCreateRide = {}, onVerifyDriver = {}, onBoost = {},
                )
            }
        }
        await { debtReads.get() >= 1 }
        compose.onNodeWithText(button).assertDoesNotExist()
        val readsBeforeClick = debtReads.get()
        firstDebtResponse.countDown()
        val debtTitle = if (language == AppLanguage.Ru) "Долг сервису" else "Сервисҡа бурыс"
        await { compose.onAllNodesWithText(debtTitle).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(hasScrollAction()).performScrollToNode(hasText(button))
        compose.onNodeWithText(button).assertIsEnabled().performClick()
        await { ShadowToast.getTextOfLatestToast() == expected }
        if (status != "error") await { debtReads.get() > readsBeforeClick }
        assertEquals(listOf("/driver/debt/paid"), writes.toList())
    }

    private fun await(condition: () -> Boolean) {
        compose.waitUntil(10_000) {
            Shadows.shadowOf(Looper.getMainLooper()).idleFor(100, TimeUnit.MILLISECONDS)
            condition()
        }
    }

    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).addHeader("Content-Type", "application/json").setBody(body)
}
