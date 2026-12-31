package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.printToString
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.toInstantOrderDto
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.atomic.AtomicInteger

class TaxiScheduledRouteInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    @Test fun ruLight() = verify(AppLanguage.Ru, false)
    @Test fun ruDark() = verify(AppLanguage.Ru, true)
    @Test fun baLight() = verify(AppLanguage.Ba, false)
    @Test fun baDark() = verify(AppLanguage.Ba, true)

    @Test fun coldOpenClosed() = verify(AppLanguage.Ru, false, Scenario.Closed)
    @Test fun deadlineNeedsServerCheck() = verify(AppLanguage.Ba, true, Scenario.Check)
    @Test fun lateActivate() = verify(AppLanguage.Ru, true, Scenario.Activate)
    @Test fun lateConsent() = verify(AppLanguage.Ba, false, Scenario.Consent)

    @Test fun expiredSearchHidesPrice() = verify(AppLanguage.Ru, false, Scenario.Search)

    @Test fun lateCancelSurvivesFailedRefresh() = verify(AppLanguage.Ru, false, Scenario.Cancel)

    private enum class Scenario { RouteFailure, Closed, Check, Activate, Consent, Search, Cancel }

    private fun verify(language: AppLanguage, dark: Boolean, scenario: Scenario = Scenario.RouteFailure) {
        check(!BuildConfig.YULDASH_NATIVE_QA_PINNED_API)
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        check(android.os.Build.MODEL.contains("sdk", ignoreCase = true))
        ApiClient.init(instrumentation.targetContext.applicationContext)
        check(!ApiClient.isLoggedIn())
        val listCalls = AtomicInteger()
        val checks = AtomicInteger()
        val cancellations = AtomicInteger()
        val activations = AtomicInteger()
        val releaseResponse = CountDownLatch(1)
        val server = MockWebServer()
        val closed = """{"id":42,"role":"passenger","status":"expired","scheduled_at":"2020-01-02T12:00:00",
            "from_text":"А","to_text":"Б","cancel_reason":"scheduled_pickup_timeout"}"""
        val deadline = if (scenario == Scenario.Check) "2020-01-02T12:20:00" else "2099-01-02T12:20:00"
        val consent = if (scenario == Scenario.Consent)
            ""","price_consent":{"reason":"scheduled","id":"q1","previous_kop":10000,"total_kop":12000}""" else ""
        val window = if (scenario == Scenario.RouteFailure) "" else ""","scheduled_pickup_deadline":"$deadline"$consent"""
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = when (request.requestUrl?.encodedPath) {
                "/instant/scheduled" -> {
                    val call = listCalls.incrementAndGet()
                    if (cancellations.get() > 0) MockResponse().setResponseCode(503)
                    else if (scenario == Scenario.Closed || (scenario == Scenario.Check && call > 1) ||
                        (scenario != Scenario.RouteFailure && activations.get() > 0)
                    ) MockResponse().setBody("""{"scheduled":[],"activated":[],"closed":[$closed]}""")
                    else MockResponse().setBody("""{"scheduled":[{"id":42,"role":"passenger","status":"scheduled",
                        "scheduled_at":"2020-01-02T12:00:00","from_text":"А","to_text":"Б","round_trip":true$window}],
                        "activated":[]}""")
                }
                "/instant/orders/mine" -> MockResponse().setBody("[]")
                "/instant/scheduled/42/cancel" -> {
                    cancellations.incrementAndGet()
                    MockResponse().setBody(closed)
                }
                "/instant/orders/42/price-consent" -> {
                    check(scenario == Scenario.Consent)
                    activations.incrementAndGet()
                    MockResponse().setBody(closed)
                }
                "/instant/scheduled/42/activate" -> if (scenario == Scenario.Activate) {
                    activations.incrementAndGet()
                    MockResponse().setBody(closed)
                } else {
                    val attempt = activations.incrementAndGet()
                    if (attempt == 1) releaseResponse.await()
                    MockResponse().setResponseCode(409).setBody(
                        """{"detail":{"code":"scheduled_return_unavailable","ru":"Повтори позже ($attempt)","ba":"Һуңыраҡ ҡабатла ($attempt)"}}"""
                    )
                }
                else -> MockResponse().setResponseCode(404)
            }
        }
        server.start()
        val previous = ApiClient.testBaseUrl
        try {
            ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
            ApiClient.setUiLanguageBashkir(language != AppLanguage.Ru)
            ApiClient.saveToken("e30.eyJzdWIiOiIxMSJ9.fixture")
            compose.setContent {
                CompositionLocalProvider(LocalAppLanguage provides language, LocalNightRide provides dark) {
                    YuldashTheme(darkTheme = dark) {
                        if (scenario == Scenario.Search) {
                            val order = JSONObject("""{"id":42,"role":"passenger","status":"searching",
                                "scheduled_at":"2020-01-02T12:00:00","scheduled_pickup_deadline":"2020-01-02T12:20:00",
                                "price_consent":{"reason":"pickup","id":"q1","previous_kop":10000,"total_kop":12000}}""")
                                .toInstantOrderDto()
                            TaxiSearchingScreen(order, onCancel = {}, consentEnabled = true,
                                onCheckOrder = { checks.incrementAndGet() }, mapContent = {})
                        } else ScheduledOrdersScreen(onBack = {}, onActivated = { error("Unconfirmed search") })
                    }
                }
            }
            val ru = language == AppLanguage.Ru
            if (scenario == Scenario.Search) {
                compose.onNodeWithText("Проверяем заказ…").assertIsDisplayed()
                compose.onNodeWithText("Согласиться на ${formatTaxiKop(12000)}").assertDoesNotExist()
                compose.onNodeWithText("Ищем машину").assertDoesNotExist()
                compose.onNodeWithText("Проверить заказ").assertIsEnabled().performClick()
                assertEquals(1, checks.get())
                assertEquals(0, server.requestCount)
                return
            }
            val pending = if (ru) "Поиск машины пока не подтверждён." else "Машина эҙләү әлегә раҫланмаған."
            val activate = if (ru) "Начать поиск сейчас" else "Хәҙер эҙләргә"
            if (scenario != Scenario.RouteFailure) {
                fun visible(label: String) {
                    compose.waitUntil(15000) { compose.onAllNodesWithText(label).fetchSemanticsNodes().isNotEmpty() }
                    compose.onNodeWithText(label).performScrollTo().assertIsDisplayed()
                }
                val title = if (ru) "Время предзаказа прошло" else "Алдан заказдың ваҡыты үтте"
                if (scenario == Scenario.Check) {
                    val checkLabel = "Заказды тикшерергә"
                    visible(checkLabel)
                    compose.onNodeWithText(title).assertDoesNotExist()
                    compose.onNodeWithText(activate).assertDoesNotExist()
                    compose.onNodeWithText(checkLabel).assertIsEnabled().performClick()
                } else if (scenario == Scenario.Cancel) {
                    visible("Отменить")
                    compose.onNodeWithText("Отменить").assertIsEnabled().performClick()
                    compose.onNodeWithText("Отменить заказ").assertIsEnabled().performClick()
                    visible("Не удалось обновить — время могло измениться. Потяни вниз.")
                    assertEquals(1, cancellations.get())
                } else if (scenario != Scenario.Closed) {
                    val time = formatDepart(deadline)
                    visible(if (ru) "Поиск машины до $time" else "Яңы хаҡты $time ваҡытына тиклем ҡабул итеп була")
                    val action = if (ru) activate else "${formatTaxiKop(12000)} хаҡына ризалашырға"
                    compose.onNodeWithText(action).performScrollTo().assertIsEnabled().performClick()
                }
                visible(title)
                visible(if (ru) "Машина не назначена. Предзаказ закрыт без сбора."
                    else "Машина тәғәйенләнмәне. Алдан заказ түләүһеҙ ябылды.")
                compose.onNodeWithText(activate).assertDoesNotExist()
                assertEquals(if (scenario == Scenario.Consent || scenario == Scenario.Activate) 1 else 0, activations.get())
                return
            }
            compose.waitUntil(15000) { compose.onAllNodesWithText(pending).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText(pending).performScrollTo().assertIsDisplayed()
            // Первый ответ удерживаем до проверки блокировки. Второй отдаём сразу:
            // у него промежуточное состояние может не попасть ни в один кадр.
            for (attempt in 1..2) {
                compose.onNodeWithText(activate).performScrollTo().assertIsEnabled().performClick()
                compose.waitUntil(10000) { activations.get() >= attempt }
                if (attempt == 1) {
                    val busy = hasContentDescription(activate) and !isEnabled()
                    compose.waitUntil(10000) { compose.onAllNodes(busy).fetchSemanticsNodes().isNotEmpty() }
                    compose.onNode(busy).assertIsNotEnabled()
                    releaseResponse.countDown()
                }
                val ready = hasText(activate) and isEnabled()
                val reply = if (ru) "Повтори позже ($attempt)" else "Һуңыраҡ ҡабатла ($attempt)"
                try {
                    compose.waitUntil(10000) {
                        compose.onAllNodesWithText(reply).fetchSemanticsNodes().isNotEmpty() &&
                            compose.onAllNodes(ready).fetchSemanticsNodes().isNotEmpty()
                    }
                } catch (timeout: androidx.compose.ui.test.ComposeTimeoutException) {
                    throw AssertionError("attempt=$attempt, POST=${activations.get()}, GET=${listCalls.get()}\n" +
                        compose.onRoot().printToString(), timeout)
                }
                compose.onNodeWithText(activate).assertIsEnabled()
                compose.onNodeWithText(reply).performScrollTo().assertIsDisplayed()
                assertEquals(attempt, activations.get())
                assertEquals(1, listCalls.get())
            }
        } finally {
            releaseResponse.countDown()
            ApiClient.logout()
            ApiClient.setUiLanguageBashkir(false)
            ApiClient.resetForTest()
            ApiClient.testBaseUrl = previous
            server.shutdown()
        }
    }
}
