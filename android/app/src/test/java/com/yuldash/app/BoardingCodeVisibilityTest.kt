package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasScrollAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.performClick
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.MemoryDiskPreferences
import com.yuldash.app.data.TripPass
import com.yuldash.app.data.TripPassStore
import com.yuldash.app.data.TripPassAuthorityFixture
import com.yuldash.app.data.OfflineTripSnapshots
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Код посадки на экране «Моя поездка»: когда он нужен и когда тревожная плашка «Код не сохранён
 * на телефоне» вообще уместна. Всё найдено на эмуляторе 14.10.2026:
 *  • у водителя плашка висела всегда — копию кода кладут в офлайн-паспорт пассажира, у водителя
 *    его нет и быть не должно;
 *  • пассажиру плашка тоже мерещилась, если открыть бронь из списка «Поездки», минуя экран брони
 *    (паспорт создаётся там) — класть код было некуда;
 *  • после «Я сел» карточка «Код посадки / Назови код водителю» оставалась над «В пути».
 * С 17.10.2026 посадку отмечает водитель («Сел»): код уходит по его отметке (статус брони
 * с сервера) и возвращается после подтверждения пассажиром запроса на исправление отметки.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class BoardingCodeVisibilityTest {
    @get:Rule val compose = createComposeRule()
    private val context = ApplicationProvider.getApplicationContext<Context>()
    private val plain = MemoryDiskPreferences()
    private val secure = MemoryDiskPreferences()
    private val mounted = mutableStateOf(false)
    private val requests = CopyOnWriteArrayList<String>()
    @Volatile private var role = "passenger"
    @Volatile private var bookingStatus = "confirmed"
    @Volatile private var undoConfirmedByPassenger = false
    @Volatile private var currentCode = "5678"
    private val onboardEpoch = "2031-02-03T09:00:00.123456"
    private val confirmedUndoId = "$onboardEpoch~visibility-passenger-confirmation"
    private lateinit var server: MockWebServer

    @Before fun setup() {
        ApiClient.resetForTest()
        TripPassStore.initStores(plain, secure)
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    requests.add("${request.method} ${request.path}")
                    if (request.method != "GET") return MockResponse().setResponseCode(405)
                    return when (request.path) {
                        "/bookings/42/role" -> json(bookingState())
                        "/bookings/42/messages" -> json("""{"items":[]}""")
                        "/bookings/42/boarding-code" -> json("""{"code":"$currentCode"}""")
                        "/bookings/42/details" -> json(bookingState(details = true))
                        else -> MockResponse().setResponseCode(404).setBody("{}")
                    }
                }
            }
            start()
        }
        TripPassAuthorityFixture.installSession(server.url("/").toString().trimEnd('/'))
        ApiClient.testTimeoutMs = 1000
    }

    private fun json(body: String) = MockResponse().setHeader("Content-Type", "application/json").setBody(body)

    private fun bookingState(details: Boolean = false): String {
        val current = bookingStatus
        val corrected = current == "confirmed" && undoConfirmedByPassenger
        return JSONObject().put("role", role).put("status", current).put("driver_phase", "")
            .put("onboard_at", if (current == "onboard") onboardEpoch else JSONObject.NULL)
            .put("boarding_undo_confirmed_id", if (corrected) confirmedUndoId else JSONObject.NULL)
            .put("boarding_undo_onboard_at", if (corrected) onboardEpoch else JSONObject.NULL)
            .apply { if (details) put("booking_id", 42).put("ride_id", 17).put("from_city", "Город А").put("to_city", "Город Б")
                .put("depart_at", "2031-02-03T09:00:00")
                .put("contact_unlocked", current in setOf("confirmed", "onboard")) }
            .toString()
    }

    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        TripPassStore.initStores(MemoryDiskPreferences(), null)
        server.shutdown()
    }

    @Test fun driverNeverSeesCodeNotSavedWarning() {
        role = "driver"
        openScreen()
        waitForCodeLoaded()
        settle()
        compose.onAllNodesWithText("Код не сохранён на телефоне").assertCountEquals(0)
        compose.onAllNodesWithText("Сохранить код ещё раз").assertCountEquals(0)
    }

    @Test fun passengerWithoutOfflinePassSeesNoWarning() {
        // Бронь открыта из списка «Поездки»: офлайн-паспорта нет, класть код некуда.
        assertEquals(null, TripPassStore.load(context, 42))
        assertFalse(secure.restarted().contains("pass_42"))
        openScreen()
        waitForCodeLoaded()
        settle()
        assertEquals("5678", TripPassStore.load(context, 42)?.boardingCode)
        compose.waitUntil(15000) { settle(); TripPassAuthorityFixture.durable(secure, 42)?.boardingCode == "5678" }
        compose.onAllNodesWithText("Код не сохранён на телефоне").assertCountEquals(0)
    }

    @Test fun passengerWithOfflinePassStillGetsItsCodeSaved() {
        currentCode = "1234"
        runBlocking {
            ApiClient.getBookingDetails(42).getOrThrow()
            assertEquals("1234", ApiClient.getBoardingCode(42).getOrThrow())
        }
        assertTrue(TripPassStore.save(context, requireNotNull(OfflineTripSnapshots.privatePass(42))))
        assertEquals("1234", TripPassAuthorityFixture.durable(secure, 42)?.boardingCode)
        currentCode = "5678"
        OfflineTripSnapshots.forgetDetails(42)
        openScreen()
        waitForCodeLoaded()
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            TripPassStore.load(context, 42)?.boardingCode == "5678"
        }
        compose.onAllNodesWithText("Код не сохранён на телефоне").assertCountEquals(0)
        assertEquals("5678", TripPassAuthorityFixture.durable(secure, 42)?.boardingCode)
    }

    @Test fun codeCardIsShownBeforeBoarding() {
        openScreen()
        waitForCodeLoaded()
        assertFalse(compose.onAllNodesWithText("Назови код водителю перед посадкой").fetchSemanticsNodes().isEmpty())
    }

    @Test fun codeCardIsGoneWhenBookingIsAlreadyOnboard() {
        // Перезапуск приложения посреди поездки: сервер говорит «в пути».
        bookingStatus = "onboard"
        openScreen()
        waitUntilRequested("GET /bookings/42/details")
        settle()
        compose.onAllNodesWithText("Код посадки").assertCountEquals(0)
        compose.onAllNodesWithText("Назови код водителю перед посадкой").assertCountEquals(0)
    }

    @Test fun codeCardLeavesWhenTheDriverMarksBoardingAndReturnsAfterHisUndo() {
        openScreen()
        waitForCodeLoaded()
        // «Водитель отметит посадку» появляется, когда известна роль, — её приносит отдельный опрос
        // /role, а не цепочка «история → код → детали». Ответ опроса может прийти позже деталей:
        // ждём саму надпись (урок PR #163 про «Я сел»).
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodesWithText("Водитель отметит посадку").fetchSemanticsNodes().isNotEmpty()
        }
        // Своего «Я сел» у пассажира нет: посадку отмечает водитель (решение 17.10.2026).
        compose.onAllNodesWithText("Я сел").assertCountEquals(0)
        bookingStatus = "onboard"   // водитель нажал «Сел» — пассажир узнаёт из опроса (~12 с)
        advance(14_000)
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodesWithText("Назови код водителю перед посадкой").fetchSemanticsNodes().isEmpty()
        }
        compose.onAllNodesWithText("Код посадки").assertCountEquals(0)
        compose.onAllNodesWithText("Водитель отметит посадку").assertCountEquals(0)
        // Водитель запросил исправление; пассажир подтвердил, что ещё не сел. Сервер вернул
        // receipt именно исходной посадки: одно нажатие водителя статус не откатывает.
        undoConfirmedByPassenger = true
        bookingStatus = "confirmed"
        advance(14_000)
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodesWithText("Назови код водителю перед посадкой").fetchSemanticsNodes().isNotEmpty()
        }
        assertFalse("пассажир сам посадку не отмечает", requests.any {
            it == "POST /bookings/42/trip-status" || it == "POST /bookings/42/commands/v1/trip-status"
        })
    }

    private fun openScreen() {
        mounted.value = true
        compose.setContent {
            if (mounted.value) {
                CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                    ActiveTripScreen(ride = null, contacts = emptyList(), bookingId = 42,
                        onBack = {}, onTripEnd = {}, onSos = {})
                }
            }
        }
    }

    private fun waitUntilRequested(request: String) {
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            requests.contains(request)
        }
    }

    /** Код пришёл с сервера и нарисован на экране (карточка «Код посадки» с цифрами). */
    private fun waitForCodeLoaded() {
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            OfflineTripSnapshots.currentBoardingCode(42) == "5678"
        }
        compose.onNode(hasScrollAction()).performScrollToNode(hasText("5678"))
        compose.onNodeWithText("5678").assertIsDisplayed()
        waitUntilRequested("GET /bookings/42/details")
    }

    /** Опрос состояния поездки ходит раз в ~12 с — прокручиваем время, а не ждём по-настоящему. */
    private fun advance(millis: Long) = repeat((millis / 100).toInt()) {
        compose.mainClock.advanceTimeBy(100)
        Shadows.shadowOf(Looper.getMainLooper()).idleFor(java.time.Duration.ofMillis(100))
    }

    /** Даём побочным эффектам (запись копии кода на диск) отработать — плашка могла бы появиться только после них. */
    private fun settle() {
        repeat(15) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.waitForIdle()
            Thread.sleep(100)
        }
    }
}
