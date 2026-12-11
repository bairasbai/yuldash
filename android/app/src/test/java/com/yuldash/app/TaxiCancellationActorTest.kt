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
import org.junit.*
import org.junit.Assert.assertTrue
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.CopyOnWriteArrayList

/** A server-side closure reaches the passenger through normal order polling. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiCancellationActorTest {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(true)
    private lateinit var server: MockWebServer
    private val requests = CopyOnWriteArrayList<Pair<String, String>>()
    private val order = """{"id":71,"role":"passenger","status":"accepted","from_text":"Точка А","to_text":"Точка Б","category":"standard","price_estimate":250,"driver_name":"Тестовый водитель"}"""

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken("local-taxi-cancellation")
        LocationPrefs.sharingEnabled = false
    }

    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        ApiClient.resetForTest()
        if (::server.isInitialized) server.shutdown()
    }

    @Test fun automaticClosureRu() = checkClosure(AppLanguage.Ru, "\"system\"", "Заказ закрыт автоматически.")
    @Test fun automaticClosureBa() = checkClosure(AppLanguage.Ba, "\"system\"", "Заказ автоматик ябылды.")
    @Test fun olderServerWithoutActorRu() = checkClosure(AppLanguage.Ru, null, "Не удалось уточнить, кто отменил заказ.")
    @Test fun olderServerWithoutActorBa() = checkClosure(AppLanguage.Ba, null, "Заказды кем кире алғанын асыҡлап булманы.")
    @Test fun passengerCancellationRu() = checkClosure(AppLanguage.Ru, "\"passenger\"", "Ты отменил заказ — бесплатно.", true)
    @Test fun passengerCancellationBa() = checkClosure(AppLanguage.Ba, "\"passenger\"", "Һин заказды кире алдың — бушлай.", true)

    private fun checkClosure(language: AppLanguage, actor: String?, expected: String, passenger: Boolean = false) {
        val cancelled = order.replace("\"accepted\"", "\"cancelled\"").dropLast(1) +
            (actor?.let { ",\"cancel_by\":$it" } ?: "") + "}"
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = request.requestUrl!!.encodedPath
                    requests.add(request.method!! to path)
                    return when (path) {
                        "/instant/availability" -> json("""{"enabled":true}""")
                        "/instant/orders/mine" -> json("""{"items":[$order]}""")
                        "/instant/orders/71" -> json(cancelled)
                        else -> json("{}")
                    }
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides language) {
                InstantOrderScreen(onBack = {}, onLoginRequired = {}, embedded = true, renderNativeMap = false)
            }
        }
        val button = if (language == AppLanguage.Ba) "Яңы заказ" else "Новый заказ"
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.mainClock.advanceTimeBy(100)
            compose.onAllNodesWithText(button).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText(expected).assertExists()
        if (!passenger) {
            compose.onAllNodesWithText("Ты отменил", substring = true).assertCountEquals(0)
            compose.onAllNodesWithText("Һин заказды кире алдың", substring = true).assertCountEquals(0)
        }
        assertTrue(requests.any { it == ("GET" to "/instant/orders/71") })
        assertTrue(requests.none { (method, path) -> method != "GET" && path.startsWith("/instant/orders") })
    }

    private fun json(body: String) = MockResponse().setHeader("Content-Type", "application/json").setBody(body)
}
