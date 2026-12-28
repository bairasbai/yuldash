package com.yuldash.app

import android.app.Application
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.toInstantOrderSnapshot
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class InstantChatAccessTest {
    @get:Rule val compose = createComposeRule()
    private val server = MockWebServer()
    private val shown = mutableStateOf(false)
    private val posts = CopyOnWriteArrayList<String>()
    private val deadline = "2090-01-01T00:00:00.123456"
    private val held = CountDownLatch(1)
    private val release = CountDownLatch(1)
    @Volatile private var holdRead = false
    @Volatile private var details = order().toString()

    private fun order(driver: Boolean = false) = JSONObject().put("id", 91).put("status", "done")
        .put("role", if (driver) "driver" else "passenger").put("driver_id", if (driver) 9 else 10)
        .put("lost_item_until", deadline)

    @Before fun setup() {
        ApiClient.resetForTest()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val response = MockResponse().setHeader("Content-Type", "application/json")
                when (request.path) {
                    "/instant/orders/91" -> {
                        val body = details
                        if (holdRead) {
                            holdRead = false
                            held.countDown()
                            release.await(10, TimeUnit.SECONDS)
                        }
                        return response.setBody(body)
                    }
                    "/instant/orders/91/messages" -> {
                        if (request.method == "POST") {
                            posts.add(JSONObject(request.body.readUtf8()).getString("text"))
                            return response.setBody("""{"id":2,"sender_id":9,"text":"Ищу ключи"}""")
                        }
                        return response.setBody("""[{"id":1,"sender_id":10,"text":"История поездки"}]""")
                    }
                    "/instant/orders/91/shares" -> return response.setBody("""[
                        {"id":1,"contact_id":7,"expires_at":"2028-02-29T12:34:56.789+05:00"},
                        {"id":2,"contact_id":8},{"id":3,"contact_id":9,"expires_at":"bad"}
                    ]""")
                    "/instant/orders/91/share" -> return response.setBody(
                        """{"id":4,"contact_id":8,"expires_at":"2028-02-29T07:34:56.789"}""")
                }
                // Не поднимаем WS: тестируем отправку через штатный REST-фолбэк.
                return response.setResponseCode(503).setBody("{}")
            }
        }
        server.start()
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 15_000
        ApiClient.init(ApplicationProvider.getApplicationContext<Application>())
        ApiClient.saveToken("header.eyJzdWIiOiI5In0.signature")
    }

    @After fun cleanup() {
        release.countDown()
        compose.runOnIdle { shown.value = false }
        compose.waitForIdle()
        ApiClient::class.java.getDeclaredMethod("clearLocalSession").apply { isAccessible = true }.invoke(ApiClient)
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    @Test fun parsesShareDeadlineOnCreateAndReadWithoutExtendingInvalidDates() = runBlocking {
        val expected = Instant.parse("2028-02-29T07:34:56.789Z").toEpochMilli()
        assertEquals(expected, ApiClient.shareInstantTrip(91, 8).getOrThrow()?.expiresAtMs)
        assertEquals(listOf(expected, null, 0L), ApiClient.getInstantShares(91).getOrThrow().map { it.expiresAtMs })
    }

    @Test fun lostItemDeadlineIsExclusiveAndDoesNotApplyToCancellation() {
        val end = Instant.parse("2090-01-01T00:00:00.123Z").toEpochMilli()
        for (driver in listOf(false, true)) {
            val dto = order(driver).toInstantOrderSnapshot()
            val grant = requireNotNull(dto.chatAccess(91, 9))
            assertTrue(grant.writable(end - 1))
            assertFalse(grant.writable(end))
            assertFalse(grant.writable(end + 1))
            assertFalse(requireNotNull(dto.copy(status = "cancelled").chatAccess(91, 9)).writable(end - 1))
            assertTrue(requireNotNull(dto.copy(status = "accepted").chatAccess(91, 9)).writable(end + 1))
            for (bad in listOf(null, "", "2090-02-30T12:00:00", "2090-01-01T10:00:00+bad")) {
                assertFalse(requireNotNull(dto.copy(lostItemUntil = bad).chatAccess(91, 9)).writable(1L))
            }
            assertNull(dto.chatAccess(92, 9))
        }
        assertNull(order(true).toInstantOrderSnapshot().chatAccess(91, 10))
        assertFalse(requireNotNull(order().toInstantOrderSnapshot().copy(driverId = null).chatAccess(91, 9)).writable(1L))
    }

    private fun waitFor(predicate: () -> Boolean) {
        compose.waitUntil(15_000) {
            compose.mainClock.advanceTimeBy(100)
            predicate()
        }
    }

    private fun visible(text: String) = compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
    private fun send() = compose.onNodeWithContentDescription("Отправить")
    private fun mount() {
        shown.value = true
        compose.setContent { if (shown.value) InstantChatScreen(91) {} }
        waitFor { visible("История поездки") }
    }

    private fun enter() {
        compose.onNode(hasSetTextAction()).performTextInput("Ищу ключи")
        send().assertIsEnabled()
    }

    @Test fun passengerCanSendDuringLostItemWindow() {
        mount()
        enter()
        send().performClick()
        waitFor { posts.isNotEmpty() }
        assertEquals(listOf("Ищу ключи"), posts.toList())
    }

    @Test fun driverCanSendWhenOtherPartyOpensWindowWhileReadingHistory() {
        details = order(true).put("lost_item_until", JSONObject.NULL).toString()
        mount()
        send().assertIsNotEnabled()
        details = order(true).toString()
        compose.mainClock.advanceTimeBy(15_100)
        waitFor { !visible("Поездка завершена — чат доступен только для чтения") }
        enter()
        send().performClick()
        waitFor { posts.isNotEmpty() }
        assertEquals(listOf("Ищу ключи"), posts.toList())
    }

    @Test fun missingDeadlineOnPreflightKeepsHistoryButDoesNotPost() {
        mount()
        enter()
        details = order().put("lost_item_until", JSONObject.NULL).toString()
        send().performClick()
        waitFor { visible("Поездка завершена — чат доступен только для чтения") }
        compose.onNodeWithText("История поездки").assertExists()
        send().assertIsNotEnabled()
        assertTrue(posts.isEmpty())
    }

    @Test fun delayedPreflightAndRetainedTapCannotFollowReplacementLogin() {
        mount()
        enter()
        val retained = send().fetchSemanticsNode().config[SemanticsActions.OnClick].action!!
        holdRead = true
        send().performClick()
        waitFor { held.count == 0L }
        compose.runOnIdle {
            ApiClient.saveToken("header.eyJzdWIiOiI5In0.signature")
            retained()
        }
        release.countDown()
        waitFor { !visible("История поездки") }
        compose.mainClock.advanceTimeBy(1_000)
        assertTrue(posts.isEmpty())
    }
}
