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
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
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

    private fun verify(language: AppLanguage, dark: Boolean) {
        check(!BuildConfig.YULDASH_NATIVE_QA_PINNED_API)
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        check(android.os.Build.MODEL.contains("sdk", ignoreCase = true))
        ApiClient.init(instrumentation.targetContext.applicationContext)
        check(!ApiClient.isLoggedIn())
        val listCalls = AtomicInteger()
        val activations = AtomicInteger()
        val releaseResponse = CountDownLatch(1)
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = when (request.requestUrl?.encodedPath) {
                "/instant/scheduled" -> {
                    listCalls.incrementAndGet()
                    MockResponse().setBody("""{"scheduled":[{"id":42,"role":"passenger","status":"scheduled",
                        "scheduled_at":"2020-01-02T12:00:00","from_text":"А","to_text":"Б","round_trip":true}],
                        "activated":[]}""")
                }
                "/instant/orders/mine" -> MockResponse().setBody("[]")
                "/instant/scheduled/42/activate" -> {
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
                        ScheduledOrdersScreen(onBack = {}, onActivated = { error("Unconfirmed search") })
                    }
                }
            }
            val ru = language == AppLanguage.Ru
            val pending = if (ru) "Поиск машины пока не подтверждён." else "Машина эҙләү әлегә раҫланмаған."
            val activate = if (ru) "Начать поиск сейчас" else "Хәҙер эҙләргә"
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
