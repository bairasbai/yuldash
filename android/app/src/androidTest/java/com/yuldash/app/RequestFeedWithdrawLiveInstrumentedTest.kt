package com.yuldash.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.net.HttpURLConnection
import java.net.Proxy
import java.net.URL

/** The host observes the passenger API, SQLite and the driver's HTTP requests at each UI boundary. */
@RunWith(AndroidJUnit4::class)
class RequestFeedWithdrawLiveInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()
    private val mounted = mutableStateOf(false)
    private var ownsSession = false

    @After fun signOutDriver() {
        if (!ownsSession) return
        try {
            if (mounted.value) {
                compose.runOnIdle { mounted.value = false }
                compose.waitForIdle()
            }
        } finally { ApiClient.logout() }
    }

    private fun localJson(url: String, body: JSONObject? = null): String {
        val connection = URL(url).openConnection(Proxy.NO_PROXY) as HttpURLConnection
        try {
            connection.instanceFollowRedirects = false
            connection.connectTimeout = 5_000
            connection.readTimeout = 10_000
            if (body != null) {
                connection.requestMethod = "POST"
                connection.doOutput = true
                connection.setRequestProperty("Content-Type", "application/json")
                connection.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            }
            assertEquals(200, connection.responseCode)
            return connection.inputStream.bufferedReader().use { it.readText() }
        } finally { connection.disconnect() }
    }

    private fun checkpoint(stage: String, trial: String) {
        InstrumentationRegistry.getInstrumentation().sendStatus(2, Bundle().apply { putString("withdrawStage", stage) })
        compose.waitUntil(60_000) {
            val events = JSONArray(localJson("http://127.0.0.1:8099/log"))
            (0 until events.length()).any { index ->
                val event = events.getJSONObject(index)
                event.optString("method") == "CONTROL" && event.optString("path") == "up" &&
                    event.optString("fault") == "$trial-$stage"
            }
        }
    }

    @Test fun withdrawFromRealFeed() {
        val args = InstrumentationRegistry.getArguments()
        assumeTrue(args.getString("withdrawLive") == "local")
        val runId = requireNotNull(args.getString("run"))
        val trial = requireNotNull(args.getString("trial"))
        val phone = requireNotNull(args.getString("phone"))
        val language = requireNotNull(args.getString("language"))
        require(runId.matches(Regex("[0-9a-f]{32}")) && trial.matches(Regex("[0-9a-f]{16}")))
        require(phone.matches(Regex("\\+79999[0-9]{6}")) && language in setOf("ru", "ba"))

        val api = "http://127.0.0.1:8000"
        assertTrue(BuildConfig.YULDASH_NATIVE_QA_PINNED_API)
        assertEquals(api, BuildConfig.YULDASH_API_BASE_URL)
        assertNull(ApiClient.testBaseUrl)
        assertEquals(api, ApiClient.apiBase())
        assertFalse(ApiClient.isLoggedIn())
        val proof = JSONObject(localJson("$api/__qa/stand"))
        assertEquals(runId, proof.getString("run_id"))
        assertEquals("mock", proof.getString("sms"))
        assertEquals("blocked", proof.getString("external"))
        assertTrue(JSONObject(localJson("$api/health/ready")).getBoolean("ready"))
        runBlocking {
            ApiClient.features().getOrThrow()
            val request = JSONObject().put("phone", phone).put("channel", "sms")
            val code = JSONObject(localJson("$api/auth/request-code", request)).getString("dev_code")
            ApiClient.verifyCode(phone, code, "Водитель проверки").getOrThrow()
            ownsSession = true
            assertEquals("driver", ApiClient.cachedRole())
        }

        val ba = language == "ba"
        fun label(ru: String, bashkir: String) = if (ba) bashkir else ru
        val target = "Уфа → Баймак"
        val neighbor = "Сибай → Акъяр"
        val withdraw = label("Отозвать", "Кире алыу")
        val keep = label("Оставить", "Ҡалдырыу")
        val offer = label("Предложить поездку", "Сәфәр тәҡдим итеү")
        val sent = label("Отклик отправлен", "Яуап ебәрелде")
        mounted.value = true
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides if (ba) AppLanguage.Ba else AppLanguage.Ru) {
                YuldashTheme { if (mounted.value) RequestsFeedScreen({}) }
            }
        }

        val list = SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange)
        fun cardNode(id: Int, route: String, text: String): SemanticsNodeInteraction {
            // Only ancestors below the LazyColumn may group a button with its route.
            val card = hasAnyAncestor(list) and hasAnyDescendant(hasText(route))
            val node = hasText(text) and hasAnyAncestor(card)
            compose.waitUntil(45_000) {
                runCatching { compose.onNode(list).performScrollToKey(id) }.isSuccess &&
                    compose.onAllNodes(node).fetchSemanticsNodes().size == 1
            }
            return compose.onNode(node).performScrollTo().assertIsDisplayed()
        }
        fun openTargetDialog() {
            cardNode(101, target, withdraw).assertIsEnabled().performClick()
            val consequence = label("Пассажир больше не увидит твой отклик на «$target».",
                "Пассажир «$target» яуабыңды башҡа күрмәйәсәк.")
            compose.onNode(hasText(consequence) and hasAnyAncestor(isDialog())).assertIsDisplayed()
        }
        fun checkAfterWithdrawal() {
            cardNode(101, target, offer).assertIsEnabled()
            cardNode(102, neighbor, sent)
            cardNode(102, neighbor, withdraw).assertIsEnabled()
            compose.onNode(isDialog()).assertDoesNotExist()
        }

        openTargetDialog()
        compose.onNode(hasText(keep) and hasAnyAncestor(isDialog())).performClick()
        compose.onNode(isDialog()).assertDoesNotExist()
        cardNode(101, target, sent)
        cardNode(102, neighbor, sent)
        checkpoint("kept", trial)

        openTargetDialog()
        compose.onNode(hasText(withdraw) and hasAnyAncestor(isDialog())).performClick()
        checkAfterWithdrawal()
        checkpoint("withdrawn", trial)

        compose.runOnIdle { mounted.value = false }
        compose.waitForIdle()
        compose.runOnIdle { mounted.value = true }
        checkAfterWithdrawal()
        checkpoint("reopened", trial)
    }
}
