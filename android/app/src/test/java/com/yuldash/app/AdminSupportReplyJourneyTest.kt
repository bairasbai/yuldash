package com.yuldash.app

import android.app.Application
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextReplacement
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.net.InetAddress
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class AdminSupportReplyJourneyTest {
    @get:Rule val compose = createComposeRule()

    private data class Write(val path: String, val body: String)

    private val writes = CopyOnWriteArrayList<Write>()
    private val firstTicket = 31
    private val secondTicket = 32
    private var server: MockWebServer? = null
    private var entered = false
    private val showScreen = mutableStateOf(true)
    private val listReads = AtomicInteger()
    private val loggedOut = CountDownLatch(1)
    @Volatile private var replyStatus = 200
    @Volatile private var replyTicketId = firstTicket
    @Volatile private var replyGate: CountDownLatch? = null
    private val returnedReply = CountDownLatch(1)

    private fun subject(id: Int) = "Тестовое обращение $id"
    private fun question(id: Int) = "Синтетический вопрос $id"
    private val receipt = "Синтетическое подтверждение ответа"

    private fun response(code: Int, body: String = "{}") =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    private fun message(id: Int, sender: String, body: String) = JSONObject()
        .put("id", id).put("sender", sender).put("body", body)

    private fun thread(id: Int, status: String = "open", withReply: Boolean = false): String {
        val messages = JSONArray().put(message(1, "user", question(id)))
        if (withReply) messages.put(message(2, "admin", receipt))
        return JSONObject()
            .put("id", id).put("subject", subject(id)).put("status", status)
            .put("messages", messages).toString()
    }

    private fun start(language: AppLanguage = AppLanguage.Ru) {
        ApiClient.resetForTest()
        val local = MockWebServer()
        server = local
        local.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.requestUrl?.encodedPath.orEmpty()
                return when (request.method to path) {
                    "GET" to "/admin/support/tickets" -> {
                        listReads.incrementAndGet()
                        response(200, JSONArray(listOf(firstTicket, secondTicket).map {
                            JSONObject().put("id", it).put("subject", subject(it)).put("status", "open")
                        }).toString())
                    }
                    "POST" to "/auth/logout" -> {
                        loggedOut.countDown()
                        response(200)
                    }
                    "GET" to "/admin/support/tickets/$firstTicket" -> response(200, thread(firstTicket))
                    "GET" to "/admin/support/tickets/$secondTicket" -> response(200, thread(secondTicket))
                    "POST" to "/admin/support/tickets/$firstTicket/reply" -> {
                        val body = JSONObject(request.body.readUtf8()).optString("body")
                        writes.add(Write(path, body))
                        val ready = replyGate?.await(12, TimeUnit.SECONDS) ?: true
                        returnedReply.countDown()
                        when {
                            !ready -> response(504)
                            replyStatus != 200 -> response(replyStatus)
                            else -> response(200, thread(replyTicketId, withReply = true))
                        }
                    }
                    "POST" to "/admin/support/tickets/$firstTicket/close" -> {
                        writes.add(Write(path, JSONObject(request.body.readUtf8()).optString("body")))
                        response(200, thread(firstTicket, status = "closed", withReply = true))
                    }
                    else -> response(404)
                }
            }
        }
        local.start(InetAddress.getByName("127.0.0.1"), 0)
        ApiClient.testBaseUrl = local.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 15_000
        ApiClient.init(ApplicationProvider.getApplicationContext())
        ApiClient.saveToken("synthetic-admin-support-a")
        ApiClient.saveRole("admin")
        entered = true
        compose.setContent {
            if (showScreen.value) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    YuldashTheme { AdminSupportScreen(onBack = {}) }
                }
            }
        }
    }

    @After
    fun cleanup() {
        replyGate?.countDown()
        try {
            if (entered) {
                compose.runOnIdle { showScreen.value = false }
                ApiClient.logout()
                assertTrue("Тестовый выход должен дойти до локальной заглушки", loggedOut.await(5, TimeUnit.SECONDS))
            }
        } finally {
            ApiClient.testTrace = null
            ApiClient.resetForTest()
            ApiClient.testTimeoutMs = null
            server?.shutdown()
        }
    }

    private fun await(condition: () -> Boolean) {
        compose.waitUntil(20_000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            condition()
        }
    }

    private fun hasText(text: String) = compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
    private fun waitText(text: String) = await { hasText(text) }
    private fun field() = compose.onNode(hasSetTextAction())
    private fun draft(): String = compose.onAllNodes(hasSetTextAction()).fetchSemanticsNodes()
        .single().config[SemanticsProperties.EditableText].text

    private fun open(id: Int) {
        waitText(subject(id))
        compose.onNodeWithText(subject(id)).performClick()
        waitText(question(id))
    }

    private fun send(text: String, button: String = "Ответить") {
        field().performTextReplacement(text)
        compose.onNodeWithText(button).performScrollTo().performClick()
        await { writes.size == 1 }
    }

    @Test
    fun replyFailureKeepsTextAndShowsExistingBashkirError() {
        replyStatus = 503
        start(AppLanguage.Ba)
        open(firstTicket)
        send("  Синтетический черновик  ", button = "Яуап биреү")
        waitText("Яуап ебәрелмәне. Текст һаҡланды — селтәрҙе тикшереп ҡабатла.")
        assertEquals("  Синтетический черновик  ", draft())
        assertEquals(listOf(Write("/admin/support/tickets/31/reply", "Синтетический черновик")), writes)
    }

    @Test
    fun uneditedDraftClearsOnlyAfterSuccessAndCloseSendsOneCommand() {
        replyGate = CountDownLatch(1)
        start()
        open(firstTicket)
        send("Исходный черновик")
        assertEquals("Исходный черновик", draft())
        compose.onNodeWithText("Ответить").assertIsNotEnabled()
        replyGate?.countDown()
        waitText(receipt)
        assertEquals("", draft())

        await { listReads.get() == 2 }
        compose.onNodeWithText("Закрыть").performScrollTo().performClick()
        await { writes.size == 2 && listReads.get() == 3 }
        compose.onNodeWithText("Закрыть").assertIsNotEnabled()
        assertEquals(
            listOf(Write("/admin/support/tickets/31/reply", "Исходный черновик"), Write("/admin/support/tickets/31/close", "")),
            writes,
        )
    }

    @Test
    fun successDoesNotClearTextEditedBackToTheSameValue() {
        replyGate = CountDownLatch(1)
        start()
        open(firstTicket)
        send("Черновик номер один")
        field().performTextReplacement("Следующая редакция")
        field().performTextReplacement("Черновик номер один")

        replyGate?.countDown()
        waitText(receipt)
        assertEquals("Черновик номер один", draft())
        assertEquals(listOf(Write("/admin/support/tickets/31/reply", "Черновик номер один")), writes)
    }

    @Test
    fun responseWithOtherTicketIdDoesNotConfirmOrClearDraft() {
        replyTicketId = secondTicket
        start()
        open(firstTicket)
        send("Текст только для первого обращения")
        waitText("Ответ не отправлен. Текст сохранён — проверь сеть и попробуй ещё раз.")
        assertEquals("Текст только для первого обращения", draft())
        compose.onNodeWithText(question(secondTicket)).assertDoesNotExist()
        assertEquals(listOf(Write("/admin/support/tickets/31/reply", "Текст только для первого обращения")), writes)
    }

    @Test
    fun replyCompletingAfterReopenDoesNotReplaceTheNewOpening() {
        val trace = CopyOnWriteArrayList<String>()
        replyGate = CountDownLatch(1)
        start()
        ApiClient.testTrace = { trace.add(it) }
        open(firstTicket)
        send("Старый ответ")
        compose.onNodeWithContentDescription("Назад").performClick()
        open(secondTicket)
        compose.onNodeWithContentDescription("Назад").performClick()
        open(firstTicket)
        field().performTextReplacement("Черновик нового открытия")

        replyGate?.countDown()
        await { trace.any { it.contains("ВЫШЛИ из вызова POST /admin/support/tickets/31/reply успешно") } }
        compose.waitForIdle()
        compose.onNodeWithText(receipt).assertDoesNotExist()
        assertEquals("Черновик нового открытия", draft())
        assertEquals(listOf(Write("/admin/support/tickets/31/reply", "Старый ответ")), writes)
    }

    @Test
    fun replyCompletingAfterAccountChangeDoesNotTouchTheNewDraft() {
        replyGate = CountDownLatch(1)
        start()
        open(firstTicket)
        send("Ответ прежнего администратора")
        compose.runOnIdle { ApiClient.saveToken("synthetic-admin-support-b") }
        open(secondTicket)
        field().performTextReplacement("Ответ нового администратора")

        replyGate?.countDown()
        await { returnedReply.count == 0L }
        compose.waitForIdle()
        compose.onNodeWithText(receipt).assertDoesNotExist()
        assertEquals("Ответ нового администратора", draft())
        assertEquals(listOf(Write("/admin/support/tickets/31/reply", "Ответ прежнего администратора")), writes)
    }
}
