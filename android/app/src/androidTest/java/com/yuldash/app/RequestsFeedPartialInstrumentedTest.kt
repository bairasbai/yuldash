package com.yuldash.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.*
import org.junit.Assume.assumeFalse
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.net.InetAddress
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** Real Compose screen and HTTP client, with deterministic feed headers and a held auxiliary GET. */
@RunWith(AndroidJUnit4::class)
class RequestsFeedPartialInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()
    private val server = MockWebServer()
    private val requests = CopyOnWriteArrayList<String>()
    private val releaseRides = CountDownLatch(1)
    private val signedOut = CountDownLatch(1)
    private val mounted = mutableStateOf(true)
    private val priorTheme = ThemePrefs.darkOverride
    private val priorTimeout = ApiClient.testTimeoutMs
    private val priorBase = ApiClient.testBaseUrl
    private var ownsSession = false
    private var started = false

    private val feed = "/requests/feed"
    private val onRoute = "/requests/feed?on_route=true"
    private val rides = "/driver/rides"

    // Three successive visits to «По пути» return an empty partial page, a partial card and a complete empty page.
    @Before fun start() {
        assumeFalse("The on-device fixture requires the debug loopback override", BuildConfig.YULDASH_NATIVE_QA_PINNED_API)
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.path.orEmpty()
                requests += "${request.method} $path"
                val response = MockResponse().setHeader("Content-Type", "application/json")
                return when {
                    request.method == "POST" && path == "/auth/logout" -> {
                        signedOut.countDown()
                        response.setBody("{}")
                    }
                    request.method != "GET" -> response.setResponseCode(405)
                    path == feed -> response.setBody("[]")
                    path == onRoute -> when (requests.count { it == "GET $onRoute" }) {
                        1 -> response.setHeader("X-Yuldash-Partial", "1").setBody("[]")
                        2 -> response.setHeader("X-Yuldash-Partial", "1").setBody(
                            """[{"id":7,"from_city":"Уфа","to_city":"Баймак","passenger_name":"QA","seats":1,"matched_ride_id":11,"matched_pickup_stop":"Уфа","matched_dropoff_stop":"Баймак"}]"""
                        )
                        else -> response.setBody("[]")
                    }
                    path == rides -> {
                        if (releaseRides.await(90, TimeUnit.SECONDS)) response.setBody("[]")
                        else response.setResponseCode(504)
                    }
                    else -> response.setResponseCode(404)
                }
            }
        }
        server.start(InetAddress.getByName("127.0.0.1"), 0)
        started = true
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        ApiClient.init(context)
        assumeFalse("Use a signed-out test device", ApiClient.isLoggedIn())
        ApiClient.testBaseUrl = "http://127.0.0.1:${server.port}"
        ApiClient.testTimeoutMs = 95000
        ApiClient.saveToken("synthetic-partial-feed-owner")
        ownsSession = true
        ApiClient.saveRole("driver")
        assertEquals("driver", ApiClient.cachedRole())
    }

    @After fun stop() {
        releaseRides.countDown()
        try {
            if (ownsSession) {
                try {
                    compose.runOnIdle { mounted.value = false }
                    compose.waitForIdle()
                } finally {
                    ApiClient.logout()
                    assertTrue("Synthetic logout reached the loopback fixture", signedOut.await(15, TimeUnit.SECONDS))
                }
            }
        } finally {
            if (ownsSession) {
                ApiClient.resetForTest()
                ApiClient.testTimeoutMs = priorTimeout
                ApiClient.testBaseUrl = priorBase
            }
            if (started) server.shutdown()
            ThemePrefs.darkOverride = priorTheme
        }
    }

    @Test fun russianLight() = checkScreen(AppLanguage.Ru, false)
    @Test fun russianDark() = checkScreen(AppLanguage.Ru, true)
    @Test fun bashkirLight() = checkScreen(AppLanguage.Ba, false)
    @Test fun bashkirDark() = checkScreen(AppLanguage.Ba, true)

    private fun checkScreen(language: AppLanguage, dark: Boolean) {
        fun label(ru: String, ba: String) = if (language == AppLanguage.Ba) ba else ru
        val all = label("Все", "Бөтәһе")
        val along = label("По пути", "Юл ыңғайында")
        val today = label("Сегодня", "Бөгөн")
        val reset = label("Все заявки", "Бөтә заявкалар")
        val empty = label("Заявок пока нет", "Әлегә заявкалар юҡ")
        val emptyPartial = label("В просмотренной части совпадений нет. Поиск проверил не все варианты.",
            "Ҡаралған өлөштә тап килгәндәре юҡ. Эҙләү бөтә варианттарҙы ла тикшермәне.")
        val partial = label("Показаны не все результаты.", "Бөтә һөҙөмтәләр ҙә күрһәтелмәгән.")
        val pending = label("По твоим маршрутам заявок пока нет", "Һинең юлдарың буйынса әлегә заявкалар юҡ")
        val noRides = label("Нет опубликованных рейсов", "Баҫтырылған сәфәрҙәр юҡ")
        val offer = label("Предложить поездку", "Сәфәр тәҡдим итеү")
        val verticalList = SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange)
        val live = SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite)
        ThemePrefs.darkOverride = dark
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language) {
                YuldashTheme(darkTheme = dark) { if (mounted.value) RequestsFeedScreen({}) }
            }
        }
        fun visible(text: String): SemanticsNodeInteraction {
            val matcher = hasText(text)
            compose.waitUntil(45000) { compose.onAllNodes(matcher).fetchSemanticsNodes().isNotEmpty() }
            return compose.onNode(matcher).performScrollTo().assertIsDisplayed()
        }
        fun scrollTo(text: String) {
            compose.waitUntil(45000) {
                runCatching { compose.onNode(verticalList).performScrollToNode(hasText(text)) }.isSuccess
            }
        }
        fun select(text: String) {
            scrollTo(text)
            compose.onNodeWithText(text).performClick().assertIsSelected()
        }

        compose.onNodeWithText(label("Заявки пассажиров", "Пассажир заявкалары")).assertIsDisplayed()
        visible(empty)
        compose.onNodeWithText(all).assertIsSelected()
        select(today)
        select(all)
        assertEquals(listOf("GET $feed"), requests.toList())
        select(along)
        visible(emptyPartial).assert(live)
        compose.onNodeWithText(empty).assertDoesNotExist()
        compose.onNodeWithText(noRides).assertDoesNotExist()
        visible(reset).performClick()
        visible(empty)
        compose.onNodeWithText(all).assertIsSelected()

        select(along)
        compose.waitUntil(45000) { requests.count { it == "GET $onRoute" } == 2 }
        // LazyColumn may not compose the trailing hint or the bottom of the card until scrolled.
        scrollTo(offer)
        compose.onNodeWithText(offer).performScrollTo().assertIsDisplayed().assertIsEnabled().assertHasClickAction()
        val sheetNote = label("Цена фиксируется только после принятия пассажиром", "Хаҡ пассажир ҡабул иткәндән һуң ғына теркәлә")
        compose.onNodeWithText(offer).performClick()
        visible(sheetNote)
        compose.onNode(SemanticsMatcher.keyIsDefined(SemanticsActions.Dismiss), useUnmergedTree = true)
            .performSemanticsAction(SemanticsActions.Dismiss) { assertTrue(it()) }
        compose.waitForIdle()
        compose.waitUntil(45000) { compose.onAllNodesWithText(sheetNote).fetchSemanticsNodes().isEmpty() }
        scrollTo(partial)
        visible(partial).assert(live)
        select(all)
        visible(empty)
        assertFalse(requests.contains("GET $rides"))

        select(along)
        compose.waitUntil(45000) { requests.contains("GET $rides") }
        visible(pending)
        compose.onNodeWithText(noRides).assertDoesNotExist()
        releaseRides.countDown()
        visible(noRides)
        visible(reset).performClick()
        visible(empty)
        assertEquals(listOf(feed, onRoute, feed, onRoute, feed, onRoute, rides, feed).map { "GET $it" }, requests.toList())
        InstrumentationRegistry.getInstrumentation().sendStatus(2, Bundle().apply {
            putString("partialFeedLanguage", language.name)
            putString("partialFeedTheme", if (dark) "dark" else "light")
            putString("partialFeedRequests", requests.joinToString(" | "))
        })
    }
}
