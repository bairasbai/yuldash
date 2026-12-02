package com.yuldash.app

import android.os.Bundle
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith

/** Driver's feed on an actual device. The second explicit attempt commits, then the connection drops. */
@RunWith(AndroidJUnit4::class)
class RequestFeedWithdrawInstrumentedTest : RequestFeedHttpDeviceTest() {
    @Volatile private var withdrawn = false
    private val feed = "GET /requests/feed"
    private val mine = "GET /responses/mine"
    private val target = "DELETE /responses/7103"
    private val neighbor = "DELETE /responses/8104"

    override fun reply(request: RecordedRequest): MockResponse {
        val response = MockResponse().setHeader("Content-Type", "application/json")
        val wire = "${request.method} ${request.path}"
        return when (wire) {
            feed -> response.setBody("""[
                {"id":101,"my_response_id":${if (withdrawn) "null" else 7103},"responded":${!withdrawn},"from_city":"Уфа","to_city":"Баймак","seats":2},
                {"id":102,"my_response_id":8104,"responded":true,"from_city":"Сибай","to_city":"Акъяр","seats":1}
            ]""")
            target -> if (requests.count { it == target } == 1) response.setResponseCode(503) else {
                withdrawn = true
                response.setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
            }
            mine -> response.setBody("""[
                {"id":8104,"request_id":102,"status":"offered"},
                {"id":9105,"request_id":103,"status":"withdrawn"},
                {"id":7103,"request_id":101,"status":"${if (withdrawn) "withdrawn" else "offered"}"}
            ]""")
            neighbor -> response.setResponseCode(409).setBody("""{"detail":{"code":"response_terms_changed","ru":"Предложение уже изменилось. Обнови отклики и проверь условия.","ba":"Тәҡдим үҙгәргән инде. Яуаптарҙы яңырт та шарттарҙы тикшер."}}""")
            else -> response.setResponseCode(404)
        }
    }

    @After fun resetLanguage() { ApiClient.setUiLanguageBashkir(false) }

    @Test fun russianLight() = checkWithdrawal(AppLanguage.Ru, false)
    @Test fun russianDark() = checkWithdrawal(AppLanguage.Ru, true)
    @Test fun bashkirLight() = checkWithdrawal(AppLanguage.Ba, false)
    @Test fun bashkirDark() = checkWithdrawal(AppLanguage.Ba, true)

    private fun checkWithdrawal(language: AppLanguage, dark: Boolean) {
        fun label(ru: String, ba: String) = if (language == AppLanguage.Ba) ba else ru
        val withdraw = label("Отозвать", "Кире алыу")
        val title = label("Отозвать отклик?", "Яуапты кире аларғамы?")
        val keep = label("Оставить", "Ҡалдырыу")
        val offer = label("Предложить поездку", "Сәфәр тәҡдим итеү")
        val dialogConfirm = hasText(withdraw) and hasAnyAncestor(isDialog())
        val list = SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange)
        fun scrollTo(text: String) {
            compose.waitUntil(45000) {
                runCatching { compose.onNode(list).performScrollToNode(hasText(text)) }.isSuccess
            }
        }
        fun openFirstWithdrawal(route: String) {
            scrollTo(withdraw)
            compose.onAllNodesWithText(withdraw).onFirst().performScrollTo().performClick()
            compose.onNodeWithText(title).assertIsDisplayed()
            compose.onNodeWithText(label("Пассажир больше не увидит твой отклик на «$route».",
                "Пассажир «$route» яуабыңды башҡа күрмәйәсәк.")).assertIsDisplayed()
        }
        fun waitForRequests(vararg expected: String) {
            compose.waitUntil(45000) { requests.size >= expected.size }
            assertEquals(expected.toList(), requests.toList())
        }

        ApiClient.setUiLanguageBashkir(language == AppLanguage.Ba)
        ThemePrefs.darkOverride = dark
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language) {
                YuldashTheme(darkTheme = dark) { if (mounted.value) RequestsFeedScreen({}) }
            }
        }
        openFirstWithdrawal("Уфа → Баймак")
        compose.onNodeWithText(keep).performClick()
        compose.onNodeWithText(title).assertDoesNotExist()
        waitForRequests(feed)
        openFirstWithdrawal("Уфа → Баймак")
        compose.onNode(dialogConfirm).performClick()
        waitForRequests(feed, target, mine)
        compose.waitUntil(45000) { compose.onAllNodes(dialogConfirm and isEnabled()).fetchSemanticsNodes().size == 1 }
        compose.onNodeWithText(title).assertIsDisplayed()
        compose.onNodeWithText(label("Не удалось подтвердить отзыв. Проверь сеть и повтори.",
            "Яуаптың кире алыныуын раҫлап булманы. Сетте тикшереп ҡабатла.")).assertIsDisplayed()
        compose.onNode(dialogConfirm).performClick()
        waitForRequests(feed, target, mine, target, mine, feed)
        scrollTo(offer)
        compose.onNodeWithText(offer).performScrollTo().assertIsDisplayed().assertIsEnabled()
        openFirstWithdrawal("Сибай → Акъяр")
        compose.onNode(dialogConfirm).performClick()
        waitForRequests(feed, target, mine, target, mine, feed, neighbor, feed)
        scrollTo(withdraw)
        compose.onNodeWithText(title).assertDoesNotExist()
        compose.onNodeWithText(withdraw).performScrollTo().assertIsDisplayed().assertIsEnabled()

        InstrumentationRegistry.getInstrumentation().sendStatus(2, Bundle().apply {
            putString("withdrawLanguage", language.name)
            putString("withdrawTheme", if (dark) "dark" else "light")
            putString("withdrawRequests", requests.joinToString(" | "))
        })
    }
}
