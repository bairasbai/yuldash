package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.parseRequestFeedDto
import com.yuldash.app.data.parseResponseDto
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h1400dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RequestWithdrawResponseTest {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(true)
    private val requests = CopyOnWriteArrayList<String>()
    private val logout = CountDownLatch(1)
    private lateinit var server: MockWebServer
    private val feed = "GET /requests/feed"
    private val delete = "DELETE /responses/77"
    private val mine = "GET /responses/mine"
    @Volatile private var responseIdJson = "77"
    @Volatile private var deleteCode = 200
    @Volatile private var deleteBody = """{"ok":true}"""
    @Volatile private var mineCode = 200
    @Volatile private var mineBody = "[]"

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val wire = "${request.method} ${request.path}"
                    requests += wire
                    return when (wire) {
                        feed -> MockResponse().setBody("""[{"id":5,"from_city":"Ургаза","to_city":"Бурибай","seats":1,"responded":true,"my_response_id":$responseIdJson}]""")
                        delete -> MockResponse().setResponseCode(deleteCode).setBody(deleteBody)
                        mine -> MockResponse().setResponseCode(mineCode).setHeader("Retry-After", "0").setBody(mineBody)
                        "POST /auth/logout" -> { logout.countDown(); MockResponse().setBody("{}") }
                        else -> MockResponse().setResponseCode(404)
                    }
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 30000
        ApiClient.saveToken("synthetic-withdraw-driver")
        ApiClient.saveRole("driver")
        ShadowToast.reset()
    }

    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        ApiClient.logout()
        try { assertTrue(logout.await(10, TimeUnit.SECONDS)) } finally {
            ApiClient.resetForTest()
            ApiClient.testTimeoutMs = null
            ApiClient.setUiLanguageBashkir(false)
            server.shutdown()
        }
    }

    private fun checkOutcome(ba: Boolean, closes: Boolean, expectedText: String, readMine: Boolean = false) {
        ApiClient.setUiLanguageBashkir(ba)
        val language = if (ba) AppLanguage.Ba else AppLanguage.Ru
        val withdraw = if (ba) "Кире алыу" else "Отозвать"
        val title = if (ba) "Яуапты кире аларғамы?" else "Отозвать отклик?"
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language) { if (mounted.value) RequestsFeedScreen({}) }
        }
        fun waitFor(condition: () -> Boolean) = compose.waitUntil(20000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            condition()
        }
        waitFor { compose.onAllNodesWithText(withdraw).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(withdraw).performScrollTo().performClick()
        compose.onNodeWithText(title).assertExists()
        compose.onNodeWithText(if (ba) "Пассажир «Ургаза → Бурибай» яуабыңды башҡа күрмәйәсәк."
            else "Пассажир больше не увидит твой отклик на «Ургаза → Бурибай».").assertExists()
        assertEquals(listOf(feed), requests.toList())
        compose.onNode(hasText(withdraw) and hasAnyAncestor(isDialog())).performClick()
        if (closes) {
            waitFor { requests.count { it == feed } == 2 && compose.onAllNodesWithText(title).fetchSemanticsNodes().isEmpty() }
            assertEquals(expectedText, ShadowToast.getTextOfLatestToast())
        } else {
            waitFor { compose.onAllNodesWithText(expectedText).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText(title).assertIsDisplayed()
            compose.onNodeWithText(expectedText).assertIsDisplayed()
            compose.onNode(hasText(withdraw) and hasAnyAncestor(isDialog())).assertIsEnabled()
        }
        assertEquals(listOf(feed, delete) + (if (readMine) listOf(mine) else emptyList()) +
            (if (closes) listOf(feed) else emptyList()), requests.toList())
    }

    @Test fun directReceiptConfirmsAndRefreshes() = checkOutcome(false, true, "Отклик отозван")

    private fun accepted(ba: Boolean) {
        deleteCode = 409
        deleteBody = """{"detail":{"code":"response_already_accepted","ru":"Отклик уже принят — отозвать нельзя","ba":"Яуап инде ҡабул ителгән — кире алып булмай"}}"""
        checkOutcome(ba, true, if (ba) "Пассажир яуапты ҡабул иткән — кире алып булмай." else "Пассажир уже принял отклик — отозвать нельзя.")
    }
    @Test fun alreadyAcceptedRussian() = accepted(false)
    @Test fun alreadyAcceptedBashkir() = accepted(true)

    @Test fun concurrentTermsChangeShowsActualReason() {
        deleteCode = 409
        deleteBody = """{"detail":{"code":"response_terms_changed","ru":"Предложение уже изменилось.","ba":"Тәҡдим үҙгәргән инде."}}"""
        checkOutcome(true, true, "Тәҡдим үҙгәргән инде.")
    }
    @Test fun legacyUncodedConflictPreservesServerReason() {
        deleteCode = 409
        deleteBody = """{"detail":{"ru":"Отклик уже принят — отозвать нельзя","ba":"Яуап инде ҡабул ителгән — кире алып булмай"}}"""
        checkOutcome(false, true, "Отклик уже принят — отозвать нельзя")
    }
    @Test fun bareConflictDoesNotClaimAcceptance() {
        deleteCode = 409; deleteBody = "{}"
        checkOutcome(false, true, "Состояние изменилось — обнови экран.")
    }
    @Test fun expiredSessionDoesNotReplayOrReconcile() {
        deleteCode = 401; deleteBody = "{}"
        checkOutcome(true, false, "Сессия бөттө. Яңынан ин.")
    }
    @Test fun missingReceiptReconcilesAccepted() {
        deleteBody = "{}"
        mineBody = """[{"id":77,"request_id":5,"status":"accepted"}]"""
        checkOutcome(true, true, "Пассажир яуапты ҡабул иткән — кире алып булмай.", true)
    }
    @Test fun malformedBooleanReconcilesWithdrawn() {
        deleteBody = """{"ok":"true"}"""
        mineBody = """[{"id":77,"request_id":5,"status":"withdrawn"}]"""
        checkOutcome(false, true, "Отклик отозван", true)
    }
    @Test fun malformedHistoryDoesNotConfirm() {
        deleteBody = """{"ok":false}"""
        mineBody = """{"items":[{"id":77,"request_id":5,"status":"withdrawn"}]}"""
        checkOutcome(false, false, "Не удалось подтвердить отзыв. Проверь сеть и повтори.", true)
    }
    @Test fun differentRequestAndResponseCannotConfirm() {
        deleteCode = 408
        mineBody = """[{"id":77,"request_id":6,"status":"withdrawn"},{"id":78,"request_id":5,"status":"accepted"}]"""
        checkOutcome(true, false, "Яуаптың кире алыныуын раҫлап булманы. Сетте тикшереп ҡабатла.", true)
    }
    @Test fun historyFailureWithRetryAfterStillUsesOnlyOneRead() {
        deleteCode = 503; mineCode = 503
        checkOutcome(false, false, "Не удалось подтвердить отзыв. Проверь сеть и повтори.", true)
    }
    @Test fun oldServerWithoutRequestIdCannotConfirm() {
        deleteCode = 503
        mineBody = """[{"id":77,"status":"withdrawn"}]"""
        checkOutcome(false, false, "Не удалось подтвердить отзыв. Проверь сеть и повтори.", true)
    }
    @Test fun malformedFeedResponseIdKeepsSentBadgeWithoutWithdrawButton() {
        responseIdJson = "\"77\""
        compose.setContent { if (mounted.value) RequestsFeedScreen({}) }
        compose.waitUntil(20000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodesWithText("Отклик отправлен").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Отклик отправлен").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Отозвать").assertDoesNotExist()
        assertEquals(listOf(feed), requests.toList())
    }

    @Test fun missingRouteEndpointsHaveNoLiteralNullOrArrowAndSingleCityStillDisplays() {
        val dto = parseRequestFeedDto(JSONObject("""{"id":5,"matched_ride_id":31,"matched_ride_from_city":null,"matched_ride_to_city":null,"matched_ride_depart_at":null}"""))
        assertEquals("", dto.matchedRideFromCity)
        assertEquals("", dto.matchedRideToCity)
        assertEquals("", dto.matchedRideDepartAt)
        val response = parseResponseDto(JSONObject("""{"ride_id":31,"ride_from_city":null,"ride_to_city":null,"ride_depart_at":null}"""))
        assertEquals("", response.rideFromCity)
        assertEquals("", response.rideToCity)
        assertEquals("", response.rideDepartAt)
        compose.setContent {
            Column {
                MatchedRequestRouteNote(dto)
                MatchedRequestRouteNote(dto.copy(matchedRideFromCity = "Сибай"))
                MatchedRequestRouteNote(dto.copy(matchedRideToCity = "Акъяр"))
            }
        }
        compose.onNodeWithText("Рейс").assertExists()
        compose.onNodeWithText("Рейс: Сибай").assertExists()
        compose.onNodeWithText("Рейс: Акъяр").assertExists()
        compose.onNodeWithText("→", substring = true).assertDoesNotExist()
        compose.onNodeWithText("null", substring = true).assertDoesNotExist()
    }

    @Test fun feedWithdrawalRequiresTypedIdentifiersAndBoolean() {
        for (invalid in listOf(JSONObject.NULL, "77", 0, -1, 77.5, Int.MAX_VALUE.toLong() + 1)) {
            val row = JSONObject().put("id", invalid).put("my_response_id", invalid).put("responded", "true")
            val card = parseRequestFeedDto(row)
            assertNull(card.myResponseId)
            assertEquals(0, card.id)
            assertFalse(card.responded)
        }
    }
}
