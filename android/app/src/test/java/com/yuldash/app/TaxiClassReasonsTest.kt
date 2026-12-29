package com.yuldash.app

import android.app.Application
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasScrollAction
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollToIndex
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import java.net.InetAddress
import java.util.concurrent.CopyOnWriteArrayList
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
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiClassReasonsTest {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(true)
    private val calls = CopyOnWriteArrayList<Pair<String?, String?>>()
    private lateinit var server: MockWebServer

    @Before
    fun setUp() {
        ApiClient.resetForTest()
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val call = request.method to request.requestUrl?.encodedPath
                    calls.add(call)
                    return when (call) {
                        "GET" to "/taxi/application" -> json(
                            """{"id":41,"status":"approved","docs_expired":false,"osago_photo_required":false}""",
                        )
                        "GET" to "/taxi/classes" -> json(
                            """
                            {"place":"","options":[],"all_options":[],"classes":[
                              {"car_class":"business","category":"business","available":false,"enabled":true,
                               "missing":["too_old","not_sedan","color_business","no_leather","no_ac",
                                          "clean_salon","body","not_verified_premium"],"open":true},
                              {"car_class":"minivan","category":"minivan","available":false,"enabled":true,
                               "missing":["constructor"],"open":true},
                              {"car_class":"comfort","category":"comfort","available":false,"enabled":true,
                               "missing":[],"open":true},
                              {"car_class":"economy","category":"economy","available":true,"enabled":true,
                               "missing":[],"open":true}
                            ]}
                            """.trimIndent(),
                        )
                        else -> MockResponse().setResponseCode(404).setBody("{}")
                    }
                }
            }
            start(InetAddress.getByName("127.0.0.1"), 0)
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.init(ApplicationProvider.getApplicationContext<Application>())
        ApiClient.saveToken("synthetic-taxi-class-reasons")
        ApiClient.testTimeoutMs = 3000
    }

    @After
    fun tearDown() {
        try {
            compose.runOnIdle { mounted.value = false }
            compose.waitForIdle()
        } finally {
            ApiClient.resetForTest()
            ApiClient.testTimeoutMs = null
            server.shutdown()
        }
    }

    @Test fun businessShowsAllReasonsInRussian() = verifyBusiness(
        AppLanguage.Ru,
        listOf(
            "машина старше нужного",
            "нужен седан",
            "нужен чёрный или белый кузов",
            "нужен кожаный или светлый салон",
            "нужен рабочий кондиционер",
            "салон целый, без чехлов-накидок",
            "кузов без вмятин и ржавчины",
            "нужен осмотр машины — напиши нам",
        ),
    )

    @Test fun businessShowsAllReasonsInBashkir() = verifyBusiness(
        AppLanguage.Ba,
        listOf(
            "машина кәрәгенән иҫкерәк",
            "седан кәрәк",
            "ҡара йәки аҡ кузов кәрәк",
            "күн йәки яҡты салон кәрәк",
            "эшләүсе кондиционер кәрәк",
            "салон бөтөн, чехолһыҙ",
            "кузов бөгөлмәгән, тутыҡмаған",
            "машинаны ҡарау кәрәк — беҙгә яҙ",
        ),
    )

    @Test fun unchangedRowsInRussian() = verifyControls(
        AppLanguage.Ru, "Ждёт подтверждения модератора", "Заказы приходят",
    )

    @Test fun unchangedRowsInBashkir() = verifyControls(
        AppLanguage.Ba, "Модератор раҫлауын көтә", "Заказдар килә",
    )

    @Test fun unknownReasonIsLocalizedInRussian() = verifyUnknown(
        AppLanguage.Ru, "уточни требования у поддержки",
    )

    @Test fun unknownReasonIsLocalizedInBashkir() = verifyUnknown(
        AppLanguage.Ba, "талаптарҙы ярҙам хеҙмәтенән асыҡла",
    )

    private fun verifyUnknown(language: AppLanguage, fallback: String) {
        showCatalogue(language)
        compose.onNodeWithText(fallback).assertIsNotEnabled()
        compose.onNodeWithText("constructor").assertDoesNotExist()
    }

    private fun verifyBusiness(language: AppLanguage, reasons: List<String>) {
        showCatalogue(language)
        compose.onNodeWithText(reasons.joinToString(" · ")).assertIsNotEnabled()
    }

    private fun verifyControls(language: AppLanguage, waiting: String, available: String) {
        showCatalogue(language)
        compose.onNodeWithText(waiting).assertIsNotEnabled()
        compose.onNodeWithText(available).assertIsEnabled()
    }

    private fun showCatalogue(language: AppLanguage) {
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides language) {
                TaxiOnboardingScreen(onBack = {}, onOpenDriverCabinet = { error("Unexpected navigation") })
            }
        }
        val heading = if (language == AppLanguage.Ru) "Какие заказы тебе приходят" else "Һиңә ниндәй заказдар килә"
        compose.waitUntil(20_000) {
            shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodesWithText(heading).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNode(hasScrollAction()).performScrollToIndex(2)
        val ready = if (language == AppLanguage.Ru) "Заказы приходят" else "Заказдар килә"
        compose.waitUntil(20_000) {
            shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodesWithText(ready).fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(listOf("GET" to "/taxi/application", "GET" to "/taxi/classes"), calls.toList())
    }

    private fun json(body: String) = MockResponse()
        .setHeader("Content-Type", "application/json")
        .setBody(body)
}
