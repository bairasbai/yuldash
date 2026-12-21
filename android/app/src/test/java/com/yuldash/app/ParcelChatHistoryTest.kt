package com.yuldash.app

import android.app.Application
import android.content.Context
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.MessageDto
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.net.InetAddress
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ParcelChatHistoryTest {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(true)
    private val arrivedHistory = CountDownLatch(1)
    private val releaseHistory = CountDownLatch(1)
    private val authenticated = LinkedBlockingQueue<WebSocket>()
    private val sent = LinkedBlockingQueue<JSONObject>()
    private val requests = CopyOnWriteArrayList<String>()
    private val unexpected = CopyOnWriteArrayList<String>()
    private lateinit var server: MockWebServer
    @Volatile private var holdFirstRead = false
    @Volatile private var terminal = false

    // Synthetic JWT subject 11. MockWebServer is the only endpoint.
    private val token = "fixture.eyJzdWIiOiIxMSJ9.local"

    @Before fun setup() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = request.requestUrl!!.encodedPath
                    requests += "${request.method} $path"
                    if (path == "/ws/parcel/81/chat" && request.method == "GET") {
                        return if (terminal) json("{}", 403) else upgrade()
                    }
                    if (request.getHeader("Authorization") != "Bearer $token") {
                        unexpected += "unrecognized account for $path"
                        return json("{}", 401)
                    }
                    if (path == "/parcels/81/messages" && request.method == "GET") {
                        arrivedHistory.countDown()
                        if (holdFirstRead && !releaseHistory.await(12, TimeUnit.SECONDS)) {
                            unexpected += "history was not released"
                            return json("{}", 503)
                        }
                        return json("""{"items":[{"id":20,"sender_id":22,"text":"Учебная история"}]}""")
                    }
                    if (path == "/parcels/mine" && request.method == "GET") {
                        val status = if (terminal) "delivered" else "accepted"
                        return json("""{"items":[{"id":81,"status":"$status"}]}""")
                    }
                    unexpected += "${request.method} $path"
                    return json("{}", 404)
                }
            }
            start(InetAddress.getByName("127.0.0.1"), 0)
        }
        ApiClient.resetForTest()
        val loopback = "http://127.0.0.1:${server.port}"
        ApiClient.testBaseUrl = loopback
        ApiClient.testTimeoutMs = 15_000
        ApiClient.init(context)
        assertEquals(loopback, ApiClient.apiBase())
        assertEquals("ws://127.0.0.1:${server.port}", ApiClient.wsBase())
        ApiClient.saveToken(token)
        assertEquals(11, ApiClient.myUserId())
    }

    @After fun cleanup() {
        releaseHistory.countDown()
        try {
            compose.runOnIdle { mounted.value = false }
            compose.waitForIdle()
        } finally {
            try { if (::server.isInitialized) server.shutdown() }
            finally { ApiClient.resetForTest() }
        }
        assertTrue("Unexpected synthetic requests: $unexpected", unexpected.isEmpty())
    }

    @Test fun historyKeepsSocketFrameAndUnconfirmedMessage() {
        holdFirstRead = true
        open()
        assertTrue("Initial history was requested", arrivedHistory.await(5, TimeUnit.SECONDS))
        val socket = requireNotNull(authenticated.poll(5, TimeUnit.SECONDS)) { "Local socket did not authenticate" }
        frame(socket, 21, "Учебный живой кадр", 22)
        frame(socket, 21, "Учебный живой кадр", 22)
        awaitText("Учебный живой кадр")
        compose.onNode(hasSetTextAction()).performTextInput("Учебное исходящее")
        compose.onNodeWithContentDescription("Отправить").performClick()
        val queued = requireNotNull(sent.poll(5, TimeUnit.SECONDS)) { "Expected the mock socket send" }
        assertEquals("Учебное исходящее", queued.getString("text"))
        assertTrue(queued.getInt("temp_id") < 0)
        awaitText("Учебное исходящее")

        releaseHistory.countDown()
        awaitText("Учебная история")
        compose.onAllNodesWithText("Учебный живой кадр").assertCountEquals(1)
        compose.onAllNodesWithText("Учебное исходящее").assertCountEquals(1)
        frame(socket, 22, "Учебное исходящее", 11)
        compose.waitForIdle()
        compose.onAllNodesWithText("Учебное исходящее").assertCountEquals(1)
        assertEquals(1, requests.count { it == "GET /parcels/81/messages" })
        assertTrue(requests.none { it.startsWith("POST") })
    }

    @Test fun completedParcelShowsHistoryWithSendingDisabled() {
        terminal = true
        open("delivered")
        awaitText("Учебная история")
        compose.onNodeWithText("Доставка закрыта — переписка осталась только для чтения").assertIsDisplayed()
        compose.onNodeWithContentDescription("Отправить").assertIsNotEnabled()
        assertEquals(1, requests.count { it == "GET /parcels/81/messages" })
        assertTrue(requests.none { it.startsWith("POST") })
    }

    private fun open(status: String = "accepted") {
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                YuldashTheme { ParcelChatScreen(81, true, status, onBack = {}) }
            }
        }
    }

    private fun awaitText(value: String) = compose.waitUntil(timeoutMillis = 6000) {
        compose.onAllNodesWithText(value).fetchSemanticsNodes().isNotEmpty()
    }

    private fun upgrade() = MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
        override fun onMessage(webSocket: WebSocket, text: String) {
            val frame = JSONObject(text)
            when (frame.optString("type")) {
                "auth" -> {
                    if (frame.optString("token") == token) authenticated.offer(webSocket)
                    else unexpected += "invalid socket account"
                }
                "message" -> sent.offer(frame)
                else -> { unexpected += "unexpected socket frame" }
            }
        }
        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(code, null)
        }
    })

    private fun frame(socket: WebSocket, id: Int, text: String, sender: Int) {
        assertTrue(socket.send(JSONObject().put("type", "message").put("id", id)
            .put("text", text).put("sender_id", sender).toString()))
    }

    private fun json(body: String, code: Int = 200) = MockResponse()
        .setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)
}

class ParcelChatHistoryStateTest {
    @Test fun serverSnapshotAndNewFramesUseIdOrderAndNoDuplicates() {
        val history = ParcelChatHistory()
        val read = requireNotNull(history.beginRead(false))
        history.acceptSocket(message(11), userId = 11)
        history.acceptSocket(message(11), userId = 11)
        val pending = history.enqueue("Учебный черновик", userId = 11)
        assertEquals(false, history.finishRead(read, listOf(message(10), message(12))))
        assertEquals(listOf(10, 11, 12, pending), history.ids())

        val next = requireNotNull(history.beginRead(false))
        history.acceptSocket(message(10), userId = 11)
        history.finishRead(next, listOf(message(12)))
        history.acceptSocket(message(11), userId = 11)
        assertEquals(listOf(12, pending), history.ids())
    }

    @Test fun historicalAndDuplicateEchoDoNotResolveAnotherPendingMessage() {
        val history = ParcelChatHistory()
        val firstRead = requireNotNull(history.beginRead(false))
        history.finishRead(firstRead, listOf(message(20, "Тот же текст", 11)))
        val first = history.enqueue("Тот же текст", userId = 11).also(history::markSocket)
        val second = history.enqueue("Тот же текст", userId = 11).also(history::markSocket)
        history.acceptSocket(message(20, "Тот же текст", 11), userId = 11)
        assertEquals(listOf(20, first, second), history.ids())
        history.acceptSocket(message(21, "Тот же текст", 11), userId = 11)
        history.acceptSocket(message(21, "Тот же текст", 11), userId = 11)
        assertEquals(listOf(20, 21, second), history.ids())
        assertEquals("Тот же текст", history.rejectSocket(second))
        assertEquals(null, history.rejectSocket(second))
        assertEquals(listOf(20, 21), history.ids())
    }

    @Test fun restConfirmationRetiresOnlyItsOwnPendingAfterASuccessfulLaterRead() {
        val history = ParcelChatHistory()
        val readBeforePost = requireNotNull(history.beginRead(false))
        val post = history.enqueue("Учебный REST", userId = 11)
        val queued = history.enqueue("Учебный сокет", userId = 11).also(history::markSocket)
        history.markRestConfirmed(post)
        assertEquals(null, history.beginRead(true))
        assertEquals(null, history.beginRead(true))
        assertEquals(true, history.finishRead(readBeforePost, listOf(message(20))))
        assertEquals(listOf(20, post, queued), history.ids())

        val failed = requireNotNull(history.beginRead(false))
        assertEquals(false, history.finishRead(failed, null))
        assertEquals(listOf(20, post, queued), history.ids())
        val retry = requireNotNull(history.beginRead(false))
        history.finishRead(retry, listOf(message(20), message(21, "Учебный REST", 11)))
        assertEquals(listOf(20, 21, queued), history.ids())
    }

    @Test fun ambiguousSocketAndRestWithSameTextKeepTheOtherPending() {
        val history = ParcelChatHistory()
        val socket = history.enqueue("Одинаковый текст", userId = 11).also(history::markSocket)
        val rest = history.enqueue("Одинаковый текст", userId = 11)
        history.acceptSocket(message(30, "Одинаковый текст", 11), userId = 11)
        assertEquals(listOf(30, socket, rest), history.ids())
        assertEquals(null, history.rejectSocket(rest))
        history.markRestConfirmed(rest)
        val read = requireNotNull(history.beginRead(false))
        history.finishRead(read, listOf(message(30, "Одинаковый текст", 11)))
        assertEquals(listOf(30, socket), history.ids())
    }

    @Test fun firstSocketFrameAlreadyKnownFromRestDoesNotAcknowledgeAnotherPending() {
        val history = ParcelChatHistory()
        val socket = history.enqueue("Одинаковый текст", userId = 11).also(history::markSocket)
        val rest = history.enqueue("Одинаковый текст", userId = 11)
        history.markRestConfirmed(rest)
        val read = requireNotNull(history.beginRead(false))
        history.finishRead(read, listOf(message(30, "Одинаковый текст", 11)))
        assertEquals(listOf(30, socket), history.ids())

        history.acceptSocket(message(30, "Одинаковый текст", 11), userId = 11)
        assertEquals(listOf(30, socket), history.ids())
        history.acceptSocket(message(31, "Одинаковый текст", 11), userId = 11)
        assertEquals(listOf(30, 31), history.ids())
    }

    @Test fun disposedReadDoesNotPublishToTheNextRead() {
        val history = ParcelChatHistory()
        val disposed = requireNotNull(history.beginRead(false))
        history.clearRead()
        val current = requireNotNull(history.beginRead(false))
        assertEquals(null, history.finishRead(disposed, listOf(message(90))))
        history.finishRead(current, listOf(message(91)))
        assertEquals(listOf(91), history.ids())
    }

    private fun message(id: Int, text: String = "Учебное сообщение", sender: Int = 22) = MessageDto(id, text, sender)

    private fun ParcelChatHistory.ids() = messages.map { it.id }
}
