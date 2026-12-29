package com.yuldash.app

import android.os.Build
import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.net.InetAddress
import java.time.Instant
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicInteger

/** Только чистый изолированный эмулятор API 35, debug без закреплённого API. */
@RunWith(AndroidJUnit4::class)
class TaxiLostItemPrivacyInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    @Test fun passengerRuLight() = checkWindow(AppLanguage.Ru, false, false)
    @Test fun passengerRuDark() = checkWindow(AppLanguage.Ru, true, false)
    @Test fun passengerBaLight() = checkWindow(AppLanguage.Ba, false, false)
    @Test fun passengerBaDark() = checkWindow(AppLanguage.Ba, true, false)
    @Test fun driverRuLight() = checkWindow(AppLanguage.Ru, false, true)
    @Test fun driverRuDark() = checkWindow(AppLanguage.Ru, true, true)
    @Test fun driverBaLight() = checkWindow(AppLanguage.Ba, false, true)
    @Test fun driverBaDark() = checkWindow(AppLanguage.Ba, true, true)

    private fun waitFor(label: String) {
        compose.waitUntil(15_000) { compose.onAllNodesWithText(label).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(label).assertIsDisplayed()
    }

    private fun checkWindow(language: AppLanguage, dark: Boolean, driver: Boolean) {
        assertEquals(35, Build.VERSION.SDK_INT)
        assertFalse("Требуется чистая тестовая сессия", ApiClient.isLoggedIn())
        val ru = language == AppLanguage.Ru
        val title = if (driver) {
            if (ru) "Чат с пассажиром" else "Пассажир менән чат"
        } else if (ru) "Чат с водителем" else "Йөрөтөүсе менән чат"
        val hint = if (ru) "Сообщение" else "Хәбәр"
        val send = if (ru) "Отправить" else "Ебәреү"
        val denied = if (ru) "Не удалось загрузить чат" else "Чатты йөкләп булманы"
        val retry = if (ru) "Повторить" else "Ҡабатлау"
        val readOnly = if (ru) "Поездка завершена — чат доступен только для чтения"
            else "Сәфәр тамамланды — чат уҡыу өсөн генә"
        val fixture = ChatFixture(driver)
        val mounted = mutableStateOf(true)
        val token = ApiClient::class.java.getDeclaredField("token").apply { isAccessible = true }
        val oldBase = ApiClient.testBaseUrl
        val oldTimeout = ApiClient.testTimeoutMs
        val oldToken = ApiClient.currentToken()
        MockWebServer().use { server ->
            server.dispatcher = fixture
            server.start(InetAddress.getByName("127.0.0.1"), 0)
            var installed = false
            try {
                val local = "127.0.0.1:${server.port}"
                ApiClient.testBaseUrl = "http://$local"
                ApiClient.testTimeoutMs = 5_000
                assertEquals("http://$local", ApiClient.apiBase())
                assertEquals("ws://$local", ApiClient.wsBase())
                // Только синтетический sub=9 в памяти процесса. Хранилище не меняем.
                token.set(ApiClient, "header.eyJzdWIiOiI5In0.signature")
                assertEquals(9, ApiClient.myUserId() ?: -1)
                assertTrue(ApiClient.isCurrentSession(ApiClient.queueSessionGeneration()))
                compose.setContent {
                    if (mounted.value) CompositionLocalProvider(
                        LocalAppLanguage provides language, LocalNightRide provides dark,
                    ) {
                        YuldashTheme(darkTheme = dark) { InstantChatScreen(91) {} }
                    }
                }
                installed = true
                waitFor(HISTORY)
                compose.onNodeWithText(title).assertIsDisplayed()
                compose.onNodeWithText(hint).assertIsDisplayed()
                compose.onNodeWithText(readOnly).assertDoesNotExist()
                compose.onNode(hasSetTextAction()).performTextInput(QUESTION)
                compose.onNodeWithContentDescription(send).assertIsDisplayed().assertIsEnabled().performClick()
                // Ждём серверную историю, не оптимистичный пузырёк.
                waitFor(ACK)
                assertEquals(listOf(QUESTION), fixture.posts.toList())

                compose.onNode(hasSetTextAction()).performTextInput(DRAFT)
                compose.onNodeWithContentDescription(send).assertIsEnabled()
                fixture.forbidden = true
                compose.onNodeWithContentDescription(send).performClick()
                waitFor(denied)
                assertTrue(fixture.denials.get() > 0)
                compose.onNodeWithText(HISTORY).assertDoesNotExist()
                compose.onNodeWithText(ACK).assertDoesNotExist()
                compose.onNodeWithText(DRAFT).assertDoesNotExist()
                compose.onNode(hasSetTextAction()).assertDoesNotExist()
                compose.onNodeWithContentDescription(send).assertDoesNotExist()
                assertEquals(listOf(QUESTION), fixture.posts.toList())

                // Новый допуск после явного повтора. Срок истекает без нажатий и смены экрана.
                fixture.until = System.currentTimeMillis() + 8_000L
                fixture.forbidden = false
                compose.onNodeWithText(retry).assertIsDisplayed().performClick()
                waitFor(ACK)
                compose.onNodeWithText(title).assertIsDisplayed()
                compose.onNodeWithText(DRAFT).assertDoesNotExist()
                compose.onNode(hasSetTextAction()).performTextInput(DRAFT)
                compose.onNodeWithContentDescription(send).assertIsEnabled()
                // serverDeadlineMs сверяется с часами устройства, delay работает по часам Compose.
                // Не ускоряем delay до фактической границы и не ждём 15-секундного поллинга.
                assertTrue(System.currentTimeMillis() < fixture.until)
                compose.mainClock.autoAdvance = false
                try {
                    compose.waitUntil(12_000) { System.currentTimeMillis() >= fixture.until }
                    compose.mainClock.advanceTimeBy(8_100L)
                } finally {
                    compose.mainClock.autoAdvance = true
                }
                waitFor(readOnly)
                compose.onNodeWithText(ACK).assertIsDisplayed()
                compose.onNodeWithText(DRAFT).assertDoesNotExist()
                compose.onNodeWithText(hint).assertIsDisplayed()
                compose.onNodeWithContentDescription(send).assertIsNotEnabled()
                compose.onNode(hasSetTextAction()).performTextInput(DRAFT)
                compose.onNodeWithText(DRAFT).assertDoesNotExist()
                compose.onNodeWithContentDescription(send).assertIsNotEnabled()
                assertEquals(listOf(QUESTION), fixture.posts.toList())
                assertEquals(0, fixture.unexpected.get())
            } finally {
                try {
                    if (installed) {
                        compose.runOnIdle { mounted.value = false }
                        compose.waitForIdle()
                    }
                } finally {
                    token.set(ApiClient, oldToken)
                    ApiClient.testTimeoutMs = oldTimeout
                    ApiClient.testBaseUrl = oldBase
                }
            }
        }
    }

    private class ChatFixture(private val driver: Boolean) : Dispatcher() {
        @Volatile var forbidden = false
        @Volatile var until = System.currentTimeMillis() + 120_000L
        val posts = CopyOnWriteArrayList<String>()
        val denials = AtomicInteger()
        val unexpected = AtomicInteger()

        override fun dispatch(request: RecordedRequest): MockResponse {
            val response = MockResponse().setHeader("Content-Type", "application/json")
            return when (request.method to request.path) {
                // Локально отклоняем upgrade, чтобы проверять реальный REST-фолбэк.
                "GET" to "/ws/instant/91/chat" -> response.setResponseCode(503).setBody("{}")
                "GET" to "/instant/orders/91" -> if (forbidden) {
                    denials.incrementAndGet()
                    response.setResponseCode(403).setBody("{}")
                } else {
                    response.setBody(JSONObject().put("id", 91).put("status", "done")
                        .put("role", if (driver) "driver" else "passenger")
                        .put("passenger_id", if (driver) 10 else 9)
                        .put("driver_id", if (driver) 9 else 10)
                        .put("lost_item_until", Instant.ofEpochMilli(until).toString()).toString())
                }
                "GET" to "/instant/orders/91/messages" -> {
                    val rows = JSONArray().put(message(1, 10, HISTORY))
                    if (posts.isNotEmpty()) rows.put(message(2, 9, QUESTION)).put(message(3, 10, ACK))
                    response.setBody(rows.toString())
                }
                "POST" to "/instant/orders/91/messages" -> {
                    posts.add(JSONObject(request.body.readUtf8()).getString("text"))
                    response.setBody(message(2, 9, QUESTION).toString())
                }
                else -> {
                    unexpected.incrementAndGet()
                    response.setResponseCode(404).setBody("{}")
                }
            }
        }

        private fun message(id: Int, sender: Int, text: String) =
            JSONObject().put("id", id).put("sender_id", sender).put("text", text)
    }

    private companion object {
        const val HISTORY = "История поездки"
        const val QUESTION = "Ищу ключи"
        const val ACK = "Проверю машину"
        const val DRAFT = "Черновик"
    }
}
