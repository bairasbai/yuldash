package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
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
                    activations.incrementAndGet()
                    MockResponse().setResponseCode(409).setBody(
                        """{"detail":{"code":"scheduled_return_unavailable","ru":"Повтори позже","ba":"Һуңыраҡ ҡабатла"}}"""
                    )
                }
                else -> MockResponse().setResponseCode(404)
            }
        }
        server.start()
        val previous = ApiClient.testBaseUrl
        try {
            ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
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
            compose.onNodeWithText(activate).performScrollTo().performClick()
            compose.waitUntil(10000) { activations.get() > 0 }
            compose.waitUntil(10000) {
                runCatching { compose.onNodeWithText(activate).assertIsEnabled() }.isSuccess
            }
            compose.onNodeWithText(pending).performScrollTo().assertIsDisplayed()
            assertEquals(1, activations.get())
            assertEquals(1, listCalls.get())
        } finally {
            ApiClient.logout()
            ApiClient.resetForTest()
            ApiClient.testBaseUrl = previous
            server.shutdown()
        }
    }
}
