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
import org.json.JSONObject
import org.junit.*
import org.junit.Assert.assertTrue
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import java.util.concurrent.CopyOnWriteArrayList

/** Live Compose card using the actual status fetch, not inferred dates or an automatic retry. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiExpiredOrderCopyTest {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(true)
    private lateinit var server: MockWebServer
    private val writes = CopyOnWriteArrayList<String>()
    private val reads = CopyOnWriteArrayList<String>()
    @Volatile private var order = ""
    @Volatile private var waitResponse = "{}"

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken("local-expiry-fixture-session")
        LocationPrefs.sharingEnabled = false
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = request.requestUrl!!.encodedPath
                    if (request.method != "GET") writes.add(path)
                    return when (path) {
                        "/instant/availability" -> json("""{"enabled":true}""")
                        "/instant/orders/mine" -> json("""{"items":[{"id":76,"status":"searching","role":"passenger"}]}""")
                        "/instant/orders/76" -> order.let { reads.add(it); json(it) }
                        "/instant/orders/76/wait" -> json(waitResponse)
                        else -> json("{}", 404)
                    }
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 1000
    }

    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        ApiClient.logout()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    @Test fun staleResultRuDoesNotClaimDriverShortage() = scenario(AppLanguage.Ru, system = true)
    @Test fun staleResultBaDoesNotClaimDriverShortage() = scenario(AppLanguage.Ba, system = true)
    @Test fun womenOnlyStaleResultRuDoesNotClaimDriverShortage() = scenario(AppLanguage.Ru, system = true, womenOnly = true)
    @Test fun womenOnlyStaleResultBaDoesNotClaimDriverShortage() = scenario(AppLanguage.Ba, system = true, womenOnly = true)
    @Test fun ordinaryResultRuKeepsOriginalCopy() = scenario(AppLanguage.Ru)
    @Test fun ordinaryWomenOnlyBaKeepsOriginalCopy() = scenario(AppLanguage.Ba, womenOnly = true)
    @Test fun liveWaitRuIsNotReportedFinished() = scenario(AppLanguage.Ru, system = true, waiting = true)
    @Test fun liveWaitBaIsNotReportedFinished() = scenario(AppLanguage.Ba, system = true, waiting = true)
    @Test fun liveWaitWithoutSystemReason() = scenario(AppLanguage.Ru, waiting = true)

    @Test fun openWaitStopsWhenServerClearsDeadlineRu() = serverEndsWait(AppLanguage.Ru)
    @Test fun openWaitStopsWhenServerClearsDeadlineBa() = serverEndsWait(AppLanguage.Ba)
    @Test fun oldWaitReplyStillStartsPollingAndStopsWhenServerClearsDeadline() =
        serverEndsWait(AppLanguage.Ru, waitReply = WaitReply.LEGACY)
    @Test fun currentWaitReplyStartsPollingAndStopsWhenServerClearsDeadline() =
        serverEndsWait(AppLanguage.Ba, waitReply = WaitReply.CURRENT)

    private enum class WaitReply { LEGACY, CURRENT }

    @Test fun acknowledgementExpiresWithoutFreshOrder() =
        serverEndsWait(AppLanguage.Ru, waitReply = WaitReply.CURRENT, expireLocally = true)

    private fun serverEndsWait(lang: AppLanguage, waitReply: WaitReply? = null, expireLocally: Boolean = false) {
        val ba = lang == AppLanguage.Ba
        val waitingLabel = if (ba) "Машинаны эҙләүҙе дауам итәбеҙ" else "Ищем машину дальше"
        val endedLabel = if (ba) "Эҙләү тамамланды" else "Поиск завершён"
        val waitAction = if (ba) "Машинаны көтәм" else "Подожду машину"
        val deadline = Instant.now().plusSeconds(600).toString()
        val expired = JSONObject().put("id", 76).put("role", "passenger").put("status", "expired")
            .put("cancel_reason", "stuck_timeout").put("cancel_by", "system")
        val ended = expired.put("wait_until", JSONObject.NULL).toString()
        val queued = expired.put("wait_until", deadline).toString()

        if (waitReply != null) {
            order = ended
            waitResponse = JSONObject().put("wait_minutes", 10).put("wait_until", deadline).apply {
                if (waitReply == WaitReply.CURRENT) put("order", JSONObject(queued))
            }.toString()
        } else {
            order = queued
        }
        mount(lang)
        if (waitReply != null) {
            waitUntil { compose.onAllNodesWithText(waitAction).fetchSemanticsNodes().isNotEmpty() }
            order = queued
            compose.onNodeWithText(waitAction).performScrollTo().performClick()
        }
        waitUntil { compose.onAllNodesWithText(waitingLabel).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(waitingLabel).assertIsDisplayed()
        if (waitReply != null) {
            val acknowledgement = if (ba) "Көтөү раҫланды." else "Ожидание подтверждено."
            compose.onNodeWithText(acknowledgement).assertExists()
            compose.onNodeWithText("10 минут", substring = true).assertDoesNotExist()
            if (expireLocally) {
                compose.mainClock.advanceTimeBy(601_000)
                compose.onNodeWithText(acknowledgement).assertDoesNotExist()
                compose.onNodeWithText(waitingLabel).assertDoesNotExist()
                compose.onNodeWithText(endedLabel).assertIsDisplayed()
                compose.onNodeWithText(waitAction).assertExists()
                return
            }
            waitUntil { reads.contains(queued) }
        }

        val priorEndedReads = reads.count { it == ended }
        order = ended
        waitUntil { reads.count { it == ended } > priorEndedReads }
        waitUntil { compose.onAllNodesWithText(endedLabel).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(waitingLabel).assertDoesNotExist()
        compose.onNodeWithText(waitAction).assertExists()
        val expectedWrites = if (waitReply != null) listOf("/instant/orders/76/wait") else emptyList()
        assertTrue("No automatic wait, cancel or re-order: $writes", writes == expectedWrites)
    }

    private fun mount(lang: AppLanguage) {
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides lang) {
                InstantOrderScreen(onBack = {}, onLoginRequired = {}, embedded = true, renderNativeMap = false)
            }
        }
    }

    private fun waitUntil(condition: () -> Boolean) {
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.mainClock.advanceTimeBy(100)
            condition()
        }
    }

    private fun scenario(lang: AppLanguage, system: Boolean = false, womenOnly: Boolean = false, waiting: Boolean = false) {
        val ba = lang == AppLanguage.Ba
        val reason = if (system) "stuck_timeout" else ""
        val actor = if (system) "system" else ""
        val deadline = if (waiting) JSONObject.quote(Instant.now().plusSeconds(600).toString()) else "null"
        order = """{"id":76,"role":"passenger","status":"expired","cancel_reason":"$reason","cancel_by":"$actor","wait_until":$deadline,"women_only":$womenOnly}"""
        mount(lang)

        val noCar = if (ba) "Яҡында әлегә бер кем дә юҡ" else "Рядом пока никого"
        val finished = if (ba) "Эҙләү тамамланды" else "Поиск завершён"
        val headline = when {
            waiting -> if (ba) "Машинаны эҙләүҙе дауам итәбеҙ" else "Ищем машину дальше"
            system -> finished
            else -> noCar
        }
        val phaseAction = if (waiting) {
            if (ba) "Яңынан заказ итеү" else "Заказать заново"
        } else {
            if (ba) "Ҡабат итеп ҡарау" else "Попробовать ещё раз"
        }
        waitUntil { compose.onAllNodesWithText(phaseAction).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(headline).assertIsDisplayed()
        if (system) compose.onNodeWithText(noCar).assertDoesNotExist()
        if (waiting) compose.onNodeWithText(finished).assertDoesNotExist()
        if (system && !waiting) {
            compose.onNodeWithText(if (ba) "Эҙләүҙе дауам итергә йәки ҡабат ҡарарға мөмкин." else
                "Можно продолжить поиск или попробовать ещё раз.").assertExists()
        }
        if (!waiting) {
            compose.onNodeWithText(if (ba) "Машинаны көтәм" else "Подожду машину").assertExists()
        }
        assertTrue("Rendering must not schedule or change an order", writes.isEmpty())
    }

    private fun json(body: String, status: Int = 200) =
        MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json").setBody(body)
}
