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
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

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
    @Volatile private var waitStatus = 200
    @Volatile private var orderReadStatus = 200
    @Volatile private var cancelReply: (() -> MockResponse)? = null
    private val cancellations = CopyOnWriteArrayList<RecordedRequest>()

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken("header.eyJzdWIiOiI5In0.signature")
        LocationPrefs.sharingEnabled = false
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = request.requestUrl!!.encodedPath
                    if (request.method != "GET") writes.add(path)
                    return when (path) {
                        "/instant/availability" -> json("""{"enabled":true}""")
                        "/instant/orders/mine" -> json("""{"items":[{"id":76,"status":"searching","role":"passenger"}]}""")
                        "/instant/orders/76" -> order.let { reads.add(it); json(it, orderReadStatus) }
                        "/instant/orders/76/wait" -> json(waitResponse, waitStatus)
                        "/instant/orders/76/cancel" -> {
                            cancellations.add(request)
                            cancelReply?.invoke() ?: json("{}", 503)
                        }
                        "/places/saved" -> json("""{"items":[{"id":10,"kind":"home","label":"Дом","address":"Тестовая улица","lat":54.751,"lng":56.001}]}""")
                        "/places/recent" -> json("""{"items":[]}""")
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

    private fun queued(boardingRevision: Int = 0) =
        """{"id":76,"role":"passenger","passenger_id":9,"status":"expired","boarding_revision":$boardingRevision,"wait_until":"${Instant.now().plusSeconds(600)}"}"""
    private val stopped = """{"id":76,"role":"passenger","passenger_id":9,"status":"cancelled","cancel_by":"passenger","cancel_fee_kop":0,"no_show":false,"wait_until":null}"""

    private fun visible(text: String) {
        waitUntil { compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty() }
    }

    private fun openQueue(boardingRevision: Int = 0) {
        order = queued(boardingRevision)
        mount(AppLanguage.Ru)
        visible("Заказать заново")
    }

    private fun checkOneCancellation(boardingRevision: Int? = null) {
        assertTrue(writes.toList() == listOf("/instant/orders/76/cancel"))
        val request = cancellations.single()
        assertEquals(boardingRevision?.toString(), request.requestUrl?.queryParameter("boarding_revision"))
        val body = JSONObject(request.body.clone().readUtf8())
        assertTrue(body.getString("reason") == "changed_mind")
        assertTrue(body.getInt("max_cancel_fee_kop") == 0)
    }

    @Test fun queueReorderWaitsForConfirmedStop() {
        val gate = CountDownLatch(1)
        ApiClient.testTimeoutMs = 10_000
        cancelReply = {
            gate.await(10, TimeUnit.SECONDS)
            order = stopped
            json(stopped)
        }
        openQueue(boardingRevision = 2)
        try {
            compose.onNodeWithText("Заказать заново").performScrollTo().performClick()
            waitUntil { cancellations.isNotEmpty() || compose.onAllNodesWithText("Заказать заново").fetchSemanticsNodes().isEmpty() }
            assertTrue("Очередь скрыта до запроса отмены", cancellations.size == 1)
            compose.onNodeWithText("Ищем машину дальше").assertExists()
            compose.onNodeWithText("Заказать заново").assertIsNotEnabled()
        } finally {
            gate.countDown()
        }
        visible("Дом")
        checkOneCancellation(boardingRevision = 2)
    }

    @Test fun queueStopLostResponseOnlyReadsUntilConfirmed() {
        cancelReply = {
            orderReadStatus = 503
            MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
        }
        openQueue(boardingRevision = 2)
        compose.onNodeWithText("Не ждать машину").performScrollTo().performClick()
        visible("Проверить заказ")
        compose.onNodeWithText("Заказать заново").assertIsNotEnabled()
        compose.onNodeWithText("Ищем машину дальше").assertExists()
        order = stopped
        orderReadStatus = 200
        compose.onNodeWithText("Проверить заказ").performScrollTo().performClick()
        visible("Заказ отменён")
        checkOneCancellation(boardingRevision = 2)
    }

    @Test fun queueReorderRejectsForeignAndPartialConfirmations() {
        val invalid = listOf(
            stopped.replace("\"cancel_fee_kop\":0", "\"cancel_fee_kop\":-1"),
            stopped.replace("\"id\":76", "\"id\":77"),
            stopped.replace("\"passenger_id\":9", "\"passenger_id\":11"),
            stopped.replace("\"role\":\"passenger\"", "\"role\":\"driver\""),
            stopped.replace("\"cancel_fee_kop\":0,", ""),
            stopped.replace("\"cancel_fee_kop\":0", "\"cancel_fee_kop\":\"0\""),
            stopped.replace("\"no_show\":false,", ""),
            stopped.dropLast(1) + ""","from_lat":54.5}""",
            stopped.replace("\"no_show\":false", "\"no_show\":\"false\""),
            stopped.replace("\"wait_until\":null", "\"wait_until\":\"still-waiting\""),
        )
        cancelReply = { order = invalid.first(); json(order) }
        openQueue()
        compose.onNodeWithText("Заказать заново").performScrollTo().performClick()
        visible("Проверить заказ")
        for (bad in invalid.drop(1)) {
            order = bad
            compose.onNodeWithText("Проверить заказ").performScrollTo().performClick()
            waitUntil { bad in reads }
            waitUntil { compose.onAllNodes(hasText("Проверить заказ") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("Ищем машину дальше").assertExists()
            compose.onNodeWithText("Новый заказ").assertDoesNotExist()
        }
        order = stopped
        compose.onNodeWithText("Проверить заказ").performScrollTo().performClick()
        visible("Дом")
        checkOneCancellation()
    }

    @Test fun queueWaitLostResponseChecksStatusBeforeReorder() {
        order = """{"id":76,"role":"passenger","status":"expired","wait_until":null}"""
        waitStatus = 503
        mount(AppLanguage.Ru)
        visible("Подожду машину")
        order = queued()
        compose.onNodeWithText("Подожду машину").performScrollTo().performClick()
        visible("Ищем машину дальше")
        assertTrue(writes.toList() == listOf("/instant/orders/76/wait"))
    }

    @Test fun queueJumpToNoShowDisplaysFinalWithoutSeeingTheAssignment() {
        openQueue()
        order = JSONObject(stopped).put("cancel_by", "driver").put("no_show", true).toString()
        visible("Поездка не состоялась")
        compose.onNodeWithText("Платы за отмену нет.", substring = true).assertExists()
        compose.onNodeWithText("Ищем машину дальше").assertDoesNotExist()
        assertTrue(writes.isEmpty())
    }

    @Test fun queueJumpToPaidResultShowsTheReceiptWithoutOpeningDraft() {
        openQueue()
        order = JSONObject(stopped).put("cancel_fee_kop", 2500).toString()
        visible("Заказ отменён")
        compose.onNodeWithText("Переведи водителю 25 ₽ за отмену.", substring = true).assertExists()
        compose.onNodeWithText("Дом").assertDoesNotExist()
        assertTrue(writes.isEmpty())
    }

    @Test fun queueReorderWithPaidResultShowsReceiptAndNeverCreatesOrder() {
        cancelReply = {
            order = JSONObject(stopped).put("cancel_fee_kop", 2500).toString()
            json(order)
        }
        openQueue()
        compose.onNodeWithText("Заказать заново").performScrollTo().performClick()
        visible("Заказ отменён")
        compose.onNodeWithText("Переведи водителю 25 ₽ за отмену.", substring = true).assertExists()
        compose.onNodeWithText("Дом").assertDoesNotExist()
        checkOneCancellation()
    }

    @Test fun queueReorderNeverTreatsNoShowAsAFreeStop() {
        cancelReply = {
            order = JSONObject(stopped).put("no_show", true).toString()
            json(order)
        }
        openQueue()
        compose.onNodeWithText("Заказать заново").performScrollTo().performClick()
        visible("Поездка не состоялась")
        compose.onNodeWithText("Дом").assertDoesNotExist()
        checkOneCancellation()
    }

    @Test fun queueDeadlineOnAnAssignedRideDoesNotHideOwnFinalResult() {
        order = JSONObject(queued()).put("status", "arriving").put("driver_id", 10)
            .put("waiting_started_at", "2026-12-13T00:00:00Z")
            .put("driver_name", "Тестовый водитель").toString()
        mount(AppLanguage.Ru)
        visible("Машина на месте")
        order = JSONObject(stopped).put("cancel_by", "driver").put("no_show", true).toString()
        visible("Поездка не состоялась")
        assertTrue(writes.none { it.endsWith("/cancel") })
    }

    @Test fun queueStopInBashkirShowsConfirmedCancellation() {
        order = queued()
        cancelReply = { order = stopped; json(stopped) }
        mount(AppLanguage.Ba)
        visible("Машинаны көтмәҫкә")
        compose.onNodeWithText("Машинаны көтмәҫкә").performScrollTo().performClick()
        visible("Заказ ҡабул ителмәне")
        checkOneCancellation()
    }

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
