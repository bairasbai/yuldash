package com.yuldash.app

import android.app.Application
import android.os.Looper
import android.view.ViewGroup
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextReplacement
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowDialog
import org.robolectric.shadows.ShadowToast
import java.net.InetAddress
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h950dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class AdminPaymentRequestsReadTest {
    @get:Rule val compose = createComposeRule()

    private val pending = "/admin/payments/pending"
    private val summary = "/admin/payments/summary"
    private val debts = "/admin/debts"
    private val forgiveness = "$debts/17/forgive-group"
    private val forgiveTitle = "Списать группу долгов?"
    private val forgiveConfirm = "Списать группу"
    private val forgiveLoading = "Загружаем состав долгов…"
    private val forgiveChanged = "Состав или сумма долгов изменились. Сверь свежий список и открой списание снова."
    private val forgiveSuccess = "Группа долгов списана"
    private val debtError = "Не удалось загрузить долги за такси."
    private val summaryErrorBa = "Раҫланған донаттарҙы йөкләп булманы."
    private val noPayments = "Нет заявок на оплату"
    private val confirm = "Подтвердить"
    private val snapshotName = "Тестовый долг"
    private val newName = "Тестовый новый долг"
    private val paymentName = "Тестовый платёж"
    private val showScreen = mutableStateOf(true)
    private val reads = ConcurrentHashMap<String, AtomicInteger>()
    private val writes = CopyOnWriteArrayList<String>()
    private val writeBodies = CopyOnWriteArrayList<String>()
    private val refreshes = AtomicInteger()
    private val unexpected = CopyOnWriteArrayList<String>()
    private val logouts = LinkedBlockingQueue<Unit>()
    private val gates = mutableListOf<CountDownLatch>()
    private var server: MockWebServer? = null
    private var entered = false

    private fun json(body: String, status: Int = 200) =
        MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json").setBody(body)

    private fun failed(status: Int) = json("""{"detail":"Синтетический отказ чтения"}""", status)

    private fun debt(id: Int, name: String, amount: Long = 2300L, weeks: List<String> = listOf("2031-W01")) = json(JSONArray().put(
        JSONObject().put("debt_id", id).put("driver_id", 41).put("driver_name", name)
            .put("amount_kop", amount).put("weeks", JSONArray(weeks)),
    ).toString())

    private fun part(id: Int, amount: Long, week: String) =
        JSONObject().put("debt_id", id).put("amount_kop", amount).put("week", week)

    private fun preview(
        amount: Long = 2300L,
        parts: List<JSONObject> = listOf(part(17, amount, "2031-W01")),
    ) = json(JSONObject().put("debt_id", 17).put("amount_kop", amount).put("debts", JSONArray(parts)).toString())

    private fun forgivenessReceipt(amount: Long, vararg ids: Int) = json(
        JSONObject().put("ok", true).put("status", "paid").put("debt_ids", JSONArray(ids.toList()))
            .put("forgiven_kop", amount).toString(),
    )

    private fun total(amount: Long) = "Итого к списанию · ${kopToRub(amount)}"

    private fun payment(id: Int, name: String) =
        JSONObject().put("payment_id", id).put("payer_name", name).put("purpose", "donate").put("amount", 35)

    private fun payments(vararg rows: JSONObject) =
        json(JSONObject().put("items", JSONArray(rows.toList())).toString())

    private fun donations() = json("""{"donate":{"count":2,"sum_rub":120},"boost":{"count":0,"sum_rub":0}}""")

    private fun count(path: String): Int = reads[path]?.get() ?: 0

    private fun gate() = CountDownLatch(1).also(gates::add)

    private fun held(gate: CountDownLatch, response: MockResponse) =
        if (gate.await(12, TimeUnit.SECONDS)) response else failed(504)

    private fun start(
        language: AppLanguage = AppLanguage.Ru,
        timeoutMs: Int = 15_000,
        withRefresh: Boolean = false,
        onWrite: (String) -> MockResponse = { failed(500) },
        onRead: (String, Int) -> MockResponse,
    ) {
        ApiClient.resetForTest()
        val local = MockWebServer()
        server = local
        local.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.requestUrl?.encodedPath.orEmpty()
                if (request.method == "GET" && path in listOf(pending, summary, debts, forgiveness)) {
                    val ordinal = reads.computeIfAbsent(path) { AtomicInteger() }.incrementAndGet()
                    return onRead(path, ordinal)
                }
                if (withRefresh && request.method == "POST") {
                    when (path) {
                        "/auth/verify" -> return json("""{"access_token":"synthetic-a","refresh_token":"synthetic-r","user":{"role":"admin"}}""")
                        "/auth/refresh" -> {
                            refreshes.incrementAndGet()
                            return json("""{"access_token":"synthetic-b","refresh_token":"synthetic-next"}""")
                        }
                    }
                }
                if (request.method == "POST" && path == "/auth/logout") {
                    logouts.add(Unit)
                    return json("{}")
                }
                if (request.method == "POST" && (path.startsWith("$pending/") ||
                        path.startsWith("/admin/payments/") || path.startsWith("$debts/"))) {
                    writeBodies.add(request.body.readUtf8())
                    writes.add(path)
                    return onWrite(path)
                }
                unexpected.add(request.method.orEmpty() + " " + path)
                return failed(404)
            }
        }
        local.start(InetAddress.getByName("127.0.0.1"), 0)
        ApiClient.testBaseUrl = local.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = timeoutMs
        ApiClient.init(ApplicationProvider.getApplicationContext())
        if (withRefresh) {
            runBlocking { ApiClient.verifyCode("70000000000", "0000", "Local admin").getOrThrow() }
        } else {
            ApiClient.saveToken("synthetic-admin-payments-a")
            ApiClient.saveRole("admin")
        }
        entered = true
        compose.mainClock.autoAdvance = false
        compose.setContent {
            if (showScreen.value) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    YuldashTheme { AdminPaymentRequestsScreen(onBack = {}) }
                }
            }
        }
    }

    @After
    fun cleanup() {
        gates.forEach(CountDownLatch::countDown)
        try {
            if (entered) {
                compose.runOnIdle { showScreen.value = false }
                compose.mainClock.advanceTimeByFrame()
                ApiClient.logout()
                assertNotNull("Выход пришёл только на собственную заглушку", logouts.poll(5, TimeUnit.SECONDS))
            }
            assertTrue("Неожиданные пути: $unexpected", unexpected.isEmpty())
        } finally {
            ApiClient.resetForTest()
            ApiClient.testTimeoutMs = null
            server?.shutdown()
        }
    }

    private fun await(condition: () -> Boolean) = compose.waitUntil(20_000) {
        compose.mainClock.advanceTimeByFrame()
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        condition()
    }

    private fun hasText(text: String) = compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
    private fun waitText(text: String) = await { hasText(text) }

    private val denied = "Доступ к заявкам на оплату закрыт."

    private fun assertClosedWithoutMoreRequests(expectedWrites: List<String> = emptyList()) {
        compose.onNodeWithText(denied).assertExists()
        for (text in listOf(snapshotName, paymentName, forgiveTitle, "Донаты подтверждённые", confirm, "Повторить")) {
            compose.onNodeWithText(text).assertDoesNotExist()
        }
        assertEquals(1, count(summary))
        assertEquals(1, count(debts))
        assertEquals(1, count(pending))
        assertEquals(expectedWrites, writes)
    }

    private fun forbiddenReadClosesOtherVisibleSection(pathDenied: String) {
        val forbidden = gate()
        start { path, _ ->
            when (path) {
                pathDenied -> held(forbidden, failed(403))
                summary -> donations()
                debts -> debt(17, snapshotName)
                else -> payments(payment(19, paymentName))
            }
        }
        waitText(if (pathDenied == debts) paymentName else snapshotName)
        await { count(summary) == 1 && count(debts) == 1 && count(pending) == 1 }
        val staleClick = requireNotNull(
            compose.onAllNodesWithText(confirm)[0].fetchSemanticsNode().config[SemanticsActions.OnClick].action,
        )
        forbidden.countDown()
        waitText(denied)
        compose.runOnIdle { staleClick() }
        compose.waitForIdle()
        assertClosedWithoutMoreRequests()
    }

    @Test
    fun forbiddenSummaryReadClosesVisibleDebtAndBlocksRetainedAction() {
        forbiddenReadClosesOtherVisibleSection(summary)
    }

    @Test
    fun forbiddenDebtReadClosesVisiblePaymentAndBlocksRetainedAction() {
        forbiddenReadClosesOtherVisibleSection(debts)
    }

    @Test
    fun forbiddenPendingReadClosesVisibleDebtAndBlocksRetainedAction() {
        forbiddenReadClosesOtherVisibleSection(pending)
    }

    @Test
    fun initialForbiddenSummaryDoesNotOpenQueuesWhenOtherReadsAnswerLater() {
        val late = gate()
        start { path, _ ->
            when (path) {
                summary -> failed(403)
                debts -> held(late, debt(17, snapshotName))
                else -> held(late, payments(payment(19, paymentName)))
            }
        }
        waitText(denied)
        late.countDown()
        compose.mainClock.advanceTimeByFrame()
        compose.waitForIdle()
        compose.onNodeWithText(denied).assertExists()
        for (text in listOf(snapshotName, paymentName, confirm, "Повторить")) {
            compose.onNodeWithText(text).assertDoesNotExist()
        }
        assertEquals(1, count(summary))
        assertTrue(count(debts) <= 1 && count(pending) <= 1)
        assertEquals(emptyList<String>(), writes)
    }

    @Test
    fun forbiddenReadWhilePostPendingIgnoresLateSuccessAndDoesNotReloadQueues() {
        val forbidden = gate()
        val action = gate()
        val returned = gate()
        val paymentPath = "/admin/payments/19/confirm"
        start(onWrite = {
            held(action, json("""{"payment_id":19,"status":"succeeded"}""")).also { returned.countDown() }
        }) { path, _ ->
            when (path) {
                summary -> held(forbidden, failed(403))
                debts -> debt(17, snapshotName)
                else -> payments(payment(19, paymentName))
            }
        }
        val controls = compose.onAllNodesWithText(confirm)
        await { controls.fetchSemanticsNodes().size == 2 && count(summary) == 1 }
        val staleClick = requireNotNull(controls[0].fetchSemanticsNode().config[SemanticsActions.OnClick].action)
        controls[1].performClick()
        await { writes.size == 1 }
        forbidden.countDown()
        waitText(denied)
        assertEquals(1L, returned.count)
        action.countDown()
        await { returned.count == 0L }
        compose.runOnIdle { staleClick() }
        compose.waitForIdle()
        assertClosedWithoutMoreRequests(listOf(paymentPath))
        assertNull(ShadowToast.getTextOfLatestToast())
    }

    @Test
    fun lateForbiddenReadFromPreviousSessionDoesNotCloseFreshSession() {
        val previous = gate()
        val returned = gate()
        start { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> if (ordinal == 1) {
                    held(previous, failed(403)).also { returned.countDown() }
                } else debt(18, newName)
                else -> payments()
            }
        }
        await { count(debts) == 1 && count(summary) == 1 && count(pending) == 1 }
        compose.runOnIdle {
            ApiClient.saveToken("synthetic-admin-payments-b")
            ApiClient.saveRole("admin")
        }
        waitText(newName)
        await { count(summary) == 2 && count(pending) == 2 }
        previous.countDown()
        await { returned.count == 0L }
        compose.waitForIdle()
        compose.onNodeWithText(newName).assertExists()
        compose.onNodeWithText(denied).assertDoesNotExist()
        assertEquals(2, count(debts))
        assertEquals(2, count(summary))
        assertEquals(2, count(pending))
        assertEquals(emptyList<String>(), writes)
    }

    @Test
    fun debtHttpFailurePreventsFalseEmptyAndRetryReadsOnlyDebts() {
        start { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> if (ordinal == 1) failed(500) else debt(17, snapshotName)
                else -> payments()
            }
        }
        waitText(debtError)
        waitText("Донаты подтверждённые")
        await { count(pending) == 1 }
        compose.onNodeWithText(noPayments).assertDoesNotExist()
        compose.onNodeWithText("Повторить").performClick()
        waitText(snapshotName)
        assertEquals(2, count(debts))
        assertEquals(1, count(summary))
        assertEquals(1, count(pending))
        assertEquals(emptyList<String>(), writes)
    }

    @Test
    fun debtListRejectsFractionAndStringButAcceptsLegacyRublesOnRetry() {
        fun debtReply(amountKop: Any?): MockResponse {
            val row = JSONObject().put("debt_id", 17).put("driver_id", 41)
                .put("driver_name", snapshotName).put("amount", 23)
            if (amountKop != null) row.put("amount_kop", amountKop)
            return json(JSONArray().put(row).toString())
        }
        start { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> debtReply(when (ordinal) {
                    1 -> 2300.75
                    2 -> "2300"
                    else -> null
                })
                else -> payments()
            }
        }
        repeat(2) {
            waitText(debtError)
            compose.onNodeWithText(snapshotName).assertDoesNotExist()
            compose.onNodeWithText("Повторить").performClick()
        }
        waitText(snapshotName)
        waitText(kopToRub(2300))
        assertEquals(3, count(debts))
        assertTrue(writes.isEmpty())
    }

    @Test
    fun summaryHttp404KeepsSuccessfulDebtAndPaymentAndRetryReadsOnlySummary() {
        start(AppLanguage.Ba) { path, ordinal ->
            when (path) {
                summary -> if (ordinal == 1) failed(404) else donations()
                debts -> debt(17, snapshotName)
                else -> payments(payment(19, paymentName))
            }
        }
        waitText(summaryErrorBa)
        waitText(snapshotName)
        waitText(paymentName)
        compose.onNodeWithText("Ҡабатлау").performClick()
        waitText("Раҫланған донаттар")
        assertEquals(2, count(summary))
        assertEquals(1, count(debts))
        assertEquals(1, count(pending))
        assertEquals(emptyList<String>(), writes)
    }

    @Test
    fun lateDebtFromPreviousSessionCannotReplaceCurrentDebt() {
        val previous = gate()
        start { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> if (ordinal == 1) held(previous, debt(17, snapshotName)) else debt(18, newName)
                else -> payments()
            }
        }
        await { count(debts) == 1 }
        compose.runOnIdle {
            ApiClient.saveToken("synthetic-admin-payments-b")
            ApiClient.saveRole("admin")
        }
        waitText(newName)
        previous.countDown()
        compose.waitForIdle()
        compose.onNodeWithText(snapshotName).assertDoesNotExist()
        assertEquals(emptyList<String>(), writes)
    }

    @Test
    fun debtTimeoutCanRetryWithoutWriting() {
        start(timeoutMs = 2_000) { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> if (ordinal == 1) MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE)
                    else debt(17, snapshotName)
                else -> payments()
            }
        }
        waitText(debtError)
        compose.onNodeWithText(noPayments).assertDoesNotExist()
        compose.onNodeWithText("Повторить").performClick()
        waitText(snapshotName)
        assertEquals(2, count(debts))
        assertEquals(emptyList<String>(), writes)
    }

    @Test
    fun lostDebtReplyInvalidatesOldClickAndRetryOnlyReadsExactDebtQueue() {
        start(onWrite = { MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST) }) { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> when (ordinal) {
                    1 -> debt(17, snapshotName, 2379)
                    2 -> failed(500)
                    else -> debt(18, newName)
                }
                else -> payments()
            }
        }
        waitText(snapshotName)
        val oldClick = requireNotNull(compose.onNodeWithText(confirm).fetchSemanticsNode().config[SemanticsActions.OnClick].action)
        compose.runOnIdle { oldClick() }
        waitText("Результат не подтверждён. Сверь свежий список долгов.")
        waitText(debtError)
        compose.onNodeWithText(snapshotName).assertDoesNotExist()
        assertEquals(2, count(debts))
        assertEquals(2379, JSONObject(writeBodies.single()).get("amount_kop"))
        compose.runOnIdle { oldClick() }
        compose.onNodeWithText("Повторить").performClick()
        waitText(newName)
        compose.runOnIdle { oldClick() }
        assertEquals(3, count(debts))
        assertEquals(1, count(summary))
        assertEquals(1, count(pending))
        assertEquals(listOf("$debts/17/confirm"), writes)
    }

    @Test
    fun wrongPaymentReceiptRefreshesQueueAndSummaryWithoutClaimingSuccess() {
        start(onWrite = { json("""{"payment_id":20,"status":"succeeded"}""") }) { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> json("[]")
                else -> if (ordinal == 1) payments(payment(19, paymentName)) else payments()
            }
        }
        waitText(paymentName)
        compose.onNodeWithText(confirm).performClick()
        waitText("Результат не подтверждён. Сверь свежий список заявок.")
        waitText(noPayments)
        await { count(summary) == 2 }
        compose.onNodeWithText(paymentName).assertDoesNotExist()
        assertNull(ShadowToast.getTextOfLatestToast())
        assertEquals(2, count(pending))
        assertEquals(1, count(debts))
        assertEquals(listOf("/admin/payments/19/confirm"), writes)
    }

    @Test
    fun unauthorizedPostDoesNotRefreshOrReplayEvenWithRefreshToken() {
        start(withRefresh = true, onWrite = { failed(401) }) { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> json("[]")
                else -> if (ordinal == 1) payments(payment(19, paymentName)) else payments()
            }
        }
        waitText(paymentName)
        compose.onNodeWithText("Отклонить").performClick()
        waitText("Результат не подтверждён. Сверь свежий список заявок.")
        waitText(noPayments)
        assertEquals(2, count(pending))
        assertEquals(0, refreshes.get())
        assertEquals(listOf("/admin/payments/19/reject"), writes)
    }

    @Test
    fun forbiddenPostClosesDialogAndRevokesOldClicksDespiteLateSummary() {
        val action = gate()
        val late = gate()
        val released = gate()
        val previewReturned = gate()
        start(onWrite = { held(action, failed(403)) }) { path, _ ->
            when (path) {
                summary -> held(late, donations()).also { released.countDown() }
                debts -> debt(17, snapshotName)
                forgiveness -> held(late, preview()).also { previewReturned.countDown() }
                else -> payments(payment(19, paymentName))
            }
        }
        val controls = compose.onAllNodesWithText(confirm)
        await { count(summary) == 1 && controls.fetchSemanticsNodes().size == 2 }
        val oldDebtClick = requireNotNull(controls[0].fetchSemanticsNode().config[SemanticsActions.OnClick].action)
        controls[1].performClick()
        await { writes.size == 1 }
        openForgiveDialog()
        waitText(forgiveLoading)
        await { count(forgiveness) == 1 }
        action.countDown()
        val denied = "Доступ к заявкам на оплату закрыт."
        waitText(denied)
        await { !hasText(forgiveTitle) }
        assertEquals(1L, released.count)
        late.countDown()
        await { released.count == 0L && previewReturned.count == 0L }
        compose.runOnIdle { oldDebtClick() }
        compose.mainClock.advanceTimeByFrame()
        compose.onNodeWithText(denied).assertExists()
        for (text in listOf(snapshotName, paymentName, forgiveTitle, "Донаты подтверждённые", confirm)) {
            compose.onNodeWithText(text).assertDoesNotExist()
        }
        assertEquals(listOf("/admin/payments/19/confirm"), writes)
    }

    @Test
    fun newerReadWinsAfterDifferentActionsAndRetainedClickOnlyWritesOnce() {
        val firstAction = gate()
        val secondAction = gate()
        val olderRead = gate()
        val firstPath = "/admin/payments/19/confirm"
        val secondPath = "/admin/payments/20/confirm"
        start(onWrite = { path ->
            when (path) {
                firstPath -> held(firstAction, json("""{"payment_id":19,"status":"succeeded"}"""))
                secondPath -> held(secondAction, json("""{"payment_id":20,"status":"succeeded"}"""))
                else -> failed(500)
            }
        }) { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> when (ordinal) {
                    1 -> debt(17, snapshotName)
                    2 -> held(olderRead, debt(17, "Тестовый старый ответ"))
                    else -> debt(18, newName)
                }
                else -> if (ordinal == 1) payments(payment(19, paymentName), payment(20, "Тестовый второй платёж"))
                    else payments()
            }
        }
        val controls = compose.onAllNodesWithText(confirm)
        await { controls.fetchSemanticsNodes().size == 3 }
        val confirmFirst = requireNotNull(controls[1].fetchSemanticsNode().config[SemanticsActions.OnClick].action)
        val confirmSecond = requireNotNull(controls[2].fetchSemanticsNode().config[SemanticsActions.OnClick].action)
        compose.runOnIdle {
            confirmFirst()
            confirmFirst()
            confirmSecond()
        }
        await { writes.contains(firstPath) && writes.contains(secondPath) }
        firstAction.countDown()
        await { count(debts) == 2 }
        secondAction.countDown()
        waitText(newName)
        olderRead.countDown()
        compose.waitForIdle()
        compose.onNodeWithText("Тестовый старый ответ").assertDoesNotExist()
        assertEquals(listOf(firstPath, secondPath).sorted(), writes.sorted())
    }

    private fun openForgiveDialog() {
        val previous = ShadowDialog.getLatestDialog()
        compose.onNodeWithText("Списать долг").performClick()
        repeat(10) {
            val dialog = ShadowDialog.getLatestDialog()
            if (dialog != null && dialog !== previous && dialog.isShowing) {
                // Robolectric may keep measuring a platform-width dialog with a text field (QA-B04-002).
                checkNotNull(dialog.window).setLayout(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
                return
            }
            compose.mainClock.advanceTimeByFrame()
        }
        error("Диалог списания долга не открылся")
    }

    @Test
    fun pendingDebtReadAndChangedDebtInvalidateAConfirmationAlreadyOpen() {
        val action = gate()
        val refreshed = gate()
        val paymentPath = "/admin/payments/19/confirm"
        start(onWrite = { path ->
            if (path == paymentPath) held(action, json("""{"payment_id":19,"status":"succeeded"}""")) else failed(500)
        }) { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> if (ordinal == 1) debt(17, snapshotName) else held(refreshed, debt(18, newName, 3100))
                forgiveness -> preview()
                else -> if (ordinal == 1) payments(payment(19, paymentName)) else payments()
            }
        }
        val controls = compose.onAllNodesWithText(confirm)
        await { controls.fetchSemanticsNodes().size == 2 }
        controls[1].performClick()
        await { writes.size == 1 }
        openForgiveDialog()
        waitText(total(2300))
        compose.onNode(hasSetTextAction()).performTextReplacement("Синтетическая причина")
        val oldConfirmation = requireNotNull(
            compose.onNodeWithText(forgiveConfirm).fetchSemanticsNode().config[SemanticsActions.OnClick].action,
        )

        action.countDown()
        await { count(debts) == 2 }
        await { !hasText(snapshotName) }
        compose.runOnIdle { oldConfirmation() }
        refreshed.countDown()
        waitText(newName)
        compose.onNodeWithText(forgiveTitle).assertDoesNotExist()
        compose.runOnIdle { oldConfirmation() }
        assertEquals(listOf(paymentPath), writes)
    }

    @Test
    fun forgivenessShowsExactGroupAboveIntRangeAndSendsOneWrite() {
        val firstAmount = 2_147_484_000L
        val secondAmount = 824L
        val groupAmount = firstAmount + secondAmount
        val reading = gate()
        start(onWrite = { forgivenessReceipt(groupAmount, 16, 17) }) { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> if (ordinal == 1) debt(17, snapshotName, groupAmount, listOf("2031-W02", "2031-W01"))
                    else debt(18, newName)
                forgiveness -> held(reading, preview(groupAmount, listOf(part(16, firstAmount, "2031-W01"), part(17, secondAmount, "2031-W02"))))
                else -> payments()
            }
        }
        waitText(snapshotName)
        openForgiveDialog()
        waitText(forgiveLoading)
        compose.onNodeWithText(forgiveConfirm).assertIsNotEnabled()
        assertTrue(writes.isEmpty())
        reading.countDown()
        waitText(total(groupAmount))
        compose.onNodeWithText("Долг №16 · 2031-W01 · ${kopToRub(firstAmount)}").assertExists()
        compose.onNodeWithText("Долг №17 · 2031-W02 · ${kopToRub(secondAmount)}").assertExists()
        compose.onNodeWithText(forgiveConfirm).assertIsNotEnabled()
        compose.onNode(hasSetTextAction()).performTextReplacement("  Синтетическая причина  ")
        await {
            compose.onAllNodesWithText(forgiveConfirm).fetchSemanticsNodes()
                .singleOrNull()?.config?.contains(SemanticsProperties.Disabled) == false
        }
        val click = requireNotNull(
            compose.onNodeWithText(forgiveConfirm).assertIsEnabled()
                .fetchSemanticsNode().config[SemanticsActions.OnClick].action,
        )

        compose.runOnIdle {
            click()
            click()
        }
        waitText(newName)
        assertEquals(forgiveSuccess, ShadowToast.getTextOfLatestToast())
        assertEquals(listOf(forgiveness), writes)
        val body = JSONObject(writeBodies.single())
        assertEquals(listOf(16, 17), body.getJSONArray("debt_ids").let { listOf(it.getInt(0), it.getInt(1)) })
        assertEquals(2, body.getJSONArray("debt_ids").length())
        assertEquals(groupAmount, body.get("amount_kop"))
        assertEquals("Синтетическая причина", body.get("reason"))
    }

    @Test
    fun forgivenessConflictClosesDialogAndRequiresFreshReason() {
        start(onWrite = { json("""{"detail":{"code":"debt_group_changed"}}""", 409) }) { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> if (ordinal == 1) debt(17, snapshotName) else debt(17, newName, 3100)
                forgiveness -> if (ordinal == 1) preview() else preview(3100)
                else -> payments()
            }
        }
        waitText(snapshotName)
        openForgiveDialog()
        waitText(total(2300))
        compose.onNode(hasSetTextAction()).performTextReplacement("Первая причина")
        val staleClick = requireNotNull(
            compose.onNodeWithText(forgiveConfirm).fetchSemanticsNode().config[SemanticsActions.OnClick].action,
        )
        compose.runOnIdle { staleClick() }
        waitText(forgiveChanged)
        waitText(newName)
        compose.onNodeWithText(forgiveTitle).assertDoesNotExist()
        assertNull(ShadowToast.getTextOfLatestToast())
        openForgiveDialog()
        waitText(total(3100))
        compose.onNodeWithText(forgiveConfirm).assertIsNotEnabled()
        compose.runOnIdle { staleClick() }
        assertEquals(2, count(debts))
        assertEquals(2, count(forgiveness))
        assertEquals(listOf(forgiveness), writes)
    }

    @Test
    fun forgivenessPreviewFromDifferentWeeksReloadsQueueWithoutWriting() {
        start { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> if (ordinal == 1) debt(17, snapshotName) else debt(17, newName, weeks = listOf("2031-W02"))
                forgiveness -> preview(parts = listOf(part(17, 2300, "2031-W02")))
                else -> payments()
            }
        }
        waitText(snapshotName)
        compose.onNodeWithText("Списать долг").performClick()
        waitText(forgiveChanged)
        waitText(newName)
        compose.onNodeWithText(forgiveTitle).assertDoesNotExist()
        assertEquals(1, count(forgiveness))
        assertTrue(writes.isEmpty())
    }

    @Test
    fun unavailableForgivenessPreviewOffersReadRetryWithoutLegacyWrite() {
        start { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> debt(17, snapshotName, 0)
                forgiveness -> if (ordinal == 1) failed(404) else preview(0)
                else -> payments()
            }
        }
        waitText(snapshotName)
        openForgiveDialog()
        waitText("Не удалось загрузить состав долгов.")
        compose.onNodeWithText(forgiveConfirm).assertIsNotEnabled()
        compose.onNode(hasSetTextAction()).assertDoesNotExist()
        compose.onNodeWithText("Повторить").performClick()
        waitText(total(0))
        assertEquals(2, count(forgiveness))
        assertEquals(1, count(debts))
        assertTrue(writes.isEmpty())
    }

    private fun mismatchedForgivenessReceipt(receipt: MockResponse) {
        start(onWrite = { receipt }) { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> if (ordinal == 1) debt(17, snapshotName) else debt(18, newName)
                forgiveness -> preview()
                else -> payments()
            }
        }
        waitText(snapshotName)
        openForgiveDialog()
        waitText(total(2300))
        compose.onNode(hasSetTextAction()).performTextReplacement("Синтетическая причина")
        compose.onNodeWithText(forgiveConfirm).performClick()
        waitText("Результат не подтверждён. Сверь свежий список долгов.")
        waitText(newName)
        compose.onNodeWithText(forgiveTitle).assertDoesNotExist()
        assertNull(ShadowToast.getTextOfLatestToast())
        assertEquals(listOf(forgiveness), writes)
    }

    @Test
    fun forgivenessReceiptWithWrongDebtIdsIsUnconfirmed() =
        mismatchedForgivenessReceipt(forgivenessReceipt(2300, 17, 17))

    @Test
    fun forgivenessReceiptWithWrongTotalIsUnconfirmed() =
        mismatchedForgivenessReceipt(forgivenessReceipt(2301, 17))

    @Test
    fun forbiddenCurrentForgivenessPreviewRevokesTheScreen() {
        start { path, _ ->
            when (path) {
                summary -> donations()
                debts -> debt(17, snapshotName)
                forgiveness -> failed(403)
                else -> payments(payment(19, paymentName))
            }
        }
        waitText(snapshotName)
        compose.onNodeWithText("Списать долг").performClick()
        waitText(denied)
        compose.onNodeWithText(forgiveTitle).assertDoesNotExist()
        compose.onNodeWithText(paymentName).assertDoesNotExist()
        assertEquals(1, count(forgiveness))
        assertTrue(writes.isEmpty())
    }

    @Test
    fun lateForbiddenPreviewDoesNotRevokeAfterDismissAndReopen() {
        val late = gate()
        val returned = gate()
        start { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> debt(17, snapshotName)
                forgiveness -> if (ordinal == 1) held(late, failed(403)).also { returned.countDown() } else preview()
                else -> payments()
            }
        }
        waitText(snapshotName)
        openForgiveDialog()
        waitText(forgiveLoading)
        await { count(forgiveness) == 1 }
        compose.onNodeWithText("Отмена").performClick()
        await { !hasText(forgiveTitle) }
        openForgiveDialog()
        waitText(total(2300))
        late.countDown()
        await { returned.count == 0L }
        compose.waitForIdle()
        compose.onNodeWithText(total(2300)).assertExists()
        compose.onNodeWithText(denied).assertDoesNotExist()
        assertEquals(2, count(forgiveness))
        assertTrue(writes.isEmpty())
    }

    @Test
    fun latePreviewCannotReopenDialogAfterQueueSnapshotChanges() {
        val releasePayment = gate()
        val releasePreview = gate()
        val returned = gate()
        val paymentPath = "/admin/payments/19/confirm"
        start(onWrite = { held(releasePayment, json("""{"payment_id":19,"status":"succeeded"}""")) }) { path, ordinal ->
            when (path) {
                summary -> donations()
                debts -> if (ordinal == 1) debt(17, snapshotName) else debt(18, newName)
                forgiveness -> held(releasePreview, preview()).also { returned.countDown() }
                else -> if (ordinal == 1) payments(payment(19, paymentName)) else payments()
            }
        }
        val controls = compose.onAllNodesWithText(confirm)
        await { controls.fetchSemanticsNodes().size == 2 }
        controls[1].performClick()
        await { writes.size == 1 }
        openForgiveDialog()
        waitText(forgiveLoading)
        await { count(forgiveness) == 1 }
        releasePayment.countDown()
        waitText(newName)
        releasePreview.countDown()
        await { returned.count == 0L }
        compose.waitForIdle()
        compose.onNodeWithText(forgiveTitle).assertDoesNotExist()
        compose.onNodeWithText(total(2300)).assertDoesNotExist()
        assertEquals(listOf(paymentPath), writes)
    }
}
