package com.yuldash.app

import android.app.Application
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.width
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.MemoryDiskPreferences
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.Outbox
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Посадку отмечает ВОДИТЕЛЬ (решение Александра 17.10.2026). Настоящие компоненты карточки и
 * экрана поездки, настоящий сетевой слой (BoardingApi → ApiClient), сервер — подставной.
 *
 *  • водитель: «Сел» рядом с «Не пришёл» → «Пассажир в машине» и «Исправить посадку · 5:00»;
 *    «Отменить» возвращает «Сел»; отказ сервера — его словами;
 *  • «Не пришёл» (решение 18.10.2026): до срока от сервера (`no_show_at`) кнопка неактивна, под ней
 *    спокойная подпись; после — кнопка, а нажатие сперва спрашивает «Точно не пришёл?»:
 *    «Да, не пришёл» зовёт сервер, «Подождать» — нет; отказ `no_show_too_early` — его словами,
 *    и срок из отказа снова закрывает кнопку; «Сел» при наступлении срока не двигается;
 *  • поездка с остановками (18.10.2026): до «Подъезжаю» на месте «Не пришёл» — «Подъезжаю» и подпись
 *    «Сначала нажми «Подъезжаю»»; нажатие шлёт `driver-status` «arriving», ответ несёт новый срок;
 *  • пассажир: «Водитель отметит посадку» и «Сообщить о проблеме» (разбор с водителем брони).
 *
 * Правило `v2`, как у остальных сетевых тестов Compose: корутина продолжается на главном потоке,
 * как в приложении (там `rememberCoroutineScope` — на главном диспетчере). Старое правило
 * продолжало её на потоке сети, и тост после ответа сервера падал «Can't toast… Looper» (CI PR174).
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class DriverBoardingControlsTest {
    @get:Rule val compose = createComposeRule()
    private val calls = CopyOnWriteArrayList<String>()
    private val noShowKeys = CopyOnWriteArrayList<String>()
    private val arrivingKeys = CopyOnWriteArrayList<String>()
    private lateinit var server: MockWebServer
    @Volatile private var markReply: MockResponse = json("""{"ok":true,"status":"onboard","boarding_undo_sec":300}""")
    @Volatile private var undoReply: MockResponse = json("""{"ok":true,"status":"onboard","boarding_undo_sec":0,"boarding_undo_pending":true,"boarding_undo_request_id":"request-1","boarding_undo_wait_sec":120}""")
    @Volatile private var noShowReply: MockResponse = json("""{"id":42,"ride_id":4,"passenger_id":7,"status":"cancelled","no_show":true}""")

    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Application>())
        ShadowToast.reset()
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val line = "${request.method} ${request.path} ${request.body.readUtf8()}"
                    calls += line
                    return when (request.path) {
                        "/bookings/42/driver-status" -> {
                            if (line.contains("\"status\":\"arriving\"")) arrivingKeys += request.getHeader("Idempotency-Key").orEmpty()
                            markReply
                        }
                        "/bookings/42/boarded/undo" -> undoReply
                        "/me" -> json("""{"id":11,"created_at":"2026-01-01T00:00:00Z"}""")
                        "/bookings/42/commands/v1/no-show" -> {
                            noShowKeys += request.getHeader("Idempotency-Key").orEmpty()
                            noShowReply
                        }
                        "/bookings/42/role" -> json("""{"role":"driver","status":"cancelled"}""")
                        else -> if (request.path?.startsWith("/command-intents/") == true) {
                            val code = JSONObject(requireNotNull(noShowReply.getBody()).readUtf8())
                                .getJSONObject("detail").getString("code")
                            json(JSONObject().put("state", "rejected").put("scope", "booking.no_show")
                                .put("result_code", code).toString())
                        } else json("{}", 404)
                    }
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 2000
        ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.signature")
        OfflineTripSnapshots.activate(11, null, ApiClient.queueSessionGeneration())
    }

    @After fun cleanup() {
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        Outbox.initStores(MemoryDiskPreferences(), null)
        server.shutdown()
    }

    private fun waitFor(text: String, substring: Boolean = false) = compose.waitUntil(15_000) {
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        Snapshot.sendApplyNotifications()
        compose.onAllNodesWithText(text, substring = substring).fetchSemanticsNodes().isNotEmpty()
    }

    private fun card(
        status: String = "confirmed", undoSec: Int = 0, language: AppLanguage = AppLanguage.Ru,
        noShowAt: String? = null, needsArriving: Boolean = false, arrivingOpensAt: String? = null,
        meetingVersion: Int? = null,
    ) = compose.setContent {
        CompositionLocalProvider(LocalAppLanguage provides language) {
            DriverBoardingControls(bookingId = 42, bookingStatus = status, boardingUndoSec = undoSec,
                passengerId = 7, passengerName = "Айгуль", noShowAt = noShowAt, noShowNeedsArriving = needsArriving,
                arrivingOpensAt = arrivingOpensAt, meetingVersion = meetingVersion)
        }
    }

    private fun waitForToast() = compose.waitUntil(15_000) {
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        ShadowToast.getTextOfLatestToast() != null
    }

    /** Границы «Сел» в корне, в пикселях. */
    private fun boardedBounds() = compose.onNodeWithTag("driverBoardedButton").fetchSemanticsNode().boundsInRoot

    /** Момент `no_show_at` относительно «сейчас» в том виде, как его присылает сервер (UTC без «Z»). */
    private fun opensIn(offsetMs: Long): String =
        java.time.format.DateTimeFormatter.ISO_LOCAL_DATE_TIME.format(
            java.time.LocalDateTime.ofInstant(
                java.time.Instant.ofEpochMilli(System.currentTimeMillis() + offsetMs), java.time.ZoneOffset.UTC,
            ).withNano(0),
        )

    @Test fun driverMarksBoardingAndSeesTheUndoWindow() {
        card()
        compose.onNodeWithText("Сел").assertIsDisplayed()
        compose.onNodeWithText("Не пришёл").assertIsDisplayed()
        compose.onNodeWithText("Сел").performClick()
        waitFor("Пассажир в машине")
        assertEquals(1, calls.count { it.startsWith("POST /bookings/42/driver-status") })
        assertTrue(calls.single().endsWith("""{"status":"boarded"}"""))
        compose.onAllNodesWithText("Исправить посадку ·", substring = true).assertCountEquals(1)
        compose.onAllNodesWithText("Не пришёл").assertCountEquals(0)
        // Пока можно отменить, разбор не предлагаем.
        compose.onAllNodesWithText("Сообщить о проблеме").assertCountEquals(0)
    }

    @Test fun undoRequestKeepsThePassengerOnboardUntilTheirAnswer() {
        card(status = "onboard", undoSec = 120)
        // Точные «м:сс» проверяет undoClockCountsServerSeconds: часы теста могут уйти на секунду.
        compose.onNodeWithText("Исправить посадку · ", substring = true).assertIsDisplayed()
        compose.onNodeWithText("Исправить посадку · ", substring = true).performClick()
        waitFor("Ждём подтверждения пассажира")
        assertEquals(listOf("POST /bookings/42/boarded/undo {}"), calls.toList())
        compose.onAllNodesWithText("Не пришёл").assertCountEquals(0)
        compose.onNodeWithText("Пассажир в машине").assertIsDisplayed()
    }

    @Test fun lateUndoShowsTheServerWordsAndOpensTheDispute() {
        undoReply = json("""{"detail":{"ru":"Отменить посадку можно в первые 5 минут.","ba":"Тәүге 5 минутта ғына."}}""", 409)
        card(status = "onboard", undoSec = 300)
        compose.onNodeWithText("Исправить посадку · ", substring = true).performClick()
        waitFor("Сообщить о проблеме")
        assertEquals("Отменить посадку можно в первые 5 минут.", ShadowToast.getTextOfLatestToast())
        compose.onAllNodesWithText("Исправить посадку ·", substring = true).assertCountEquals(0)
        compose.onNodeWithText("Пассажир в машине").assertIsDisplayed()
    }

    @Test fun refusedMarkKeepsTheCardAndExplainsWhy() {
        markReply = json("""{"detail":{"ru":"Посадку можно отметить за 30 минут до выезда — не раньше","ba":"Ултырыуҙы сығыуға 30 минут ҡалғас ҡына билдәләп була"}}""", 409)
        card()
        compose.onNodeWithText("Сел").performClick()
        compose.waitUntil(15_000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            ShadowToast.getTextOfLatestToast() != null
        }
        assertEquals("Посадку можно отметить за 30 минут до выезда — не раньше", ShadowToast.getTextOfLatestToast())
        compose.onNodeWithText("Сел").assertIsDisplayed()
        compose.onNodeWithText("Не пришёл").assertIsDisplayed()
    }

    @Test fun noShowReplacesBothButtonsWithTheNote() {
        card()
        compose.onNodeWithText("Не пришёл").performClick()
        compose.onNodeWithText("Да, не пришёл").performClick()
        waitFor("Отмечена неявка", substring = true)
        compose.onAllNodesWithText("Сел").assertCountEquals(0)
        assertEquals(1, calls.count { it.startsWith("POST /bookings/42/commands/v1/no-show") })
    }

    @Test fun noShowUsesTheSameKeyWhenRecoveredWithoutThePassengerRow() {
        val passengerRowVisible = mutableStateOf(true)
        val recoveredReply = noShowReply
        noShowReply = MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
        compose.setContent {
            val owner = ApiClient.queueSessionGeneration()
            val decisions = rememberDriverDecisionRecovery(owner) {}
            Column {
                if (passengerRowVisible.value) DriverBoardingControls(
                    bookingId = 42, bookingStatus = "confirmed", boardingUndoSec = 0,
                    bookingDecisionBlocked = { decisions.blocked(42) }, onNoShow = decisions.noShow,
                )
                decisions.recovery?.invoke()
            }
        }
        compose.waitUntil(15_000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            Snapshot.sendApplyNotifications()
            compose.onAllNodesWithText("Не пришёл").fetchSemanticsNodes().singleOrNull()
                ?.let { it.config.getOrNull(SemanticsProperties.Disabled) == null } == true
        }
        compose.onNodeWithText("Не пришёл").performClick()
        compose.onNodeWithText("Да, не пришёл").performClick()
        waitFor("Отметка о неявке №42")
        compose.onNodeWithText("Не пришёл").assertIsNotEnabled()
        compose.onNodeWithText("Сел").assertIsNotEnabled()
        val firstKey = noShowKeys.single()
        assertTrue(firstKey.startsWith("cmd1_"))

        compose.runOnIdle { passengerRowVisible.value = false }
        compose.onAllNodesWithText("Не пришёл").assertCountEquals(0)
        noShowReply = recoveredReply
        compose.onNodeWithText("Повторить тот же запрос").performClick()
        waitFor("Отмечена неявка", substring = true)
        // Success can be shown while the disabled retry is still refreshing its command.
        compose.waitUntil(15_000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            Snapshot.sendApplyNotifications()
            compose.onAllNodesWithText("Повторить тот же запрос").fetchSemanticsNodes().isEmpty()
        }
        assertEquals(listOf(firstKey, firstKey), noShowKeys.toList())
        assertEquals(2, calls.count { it == "POST /bookings/42/commands/v1/no-show " })
        assertEquals(1, calls.count { it.startsWith("GET /bookings/42/role") })
        compose.onAllNodesWithText("Повторить тот же запрос").assertCountEquals(0)
    }

    /** Второй телефон водителя уже отметил «Сел»: «Не пришёл» отвечает 409 — карточка берёт у сервера,
     *  сколько секунд ещё можно отменить, и показывает «Отменить», а не сразу разбор (приёмка PR174). */
    @Test fun noShowOnABoardedPassengerOffersUndoWithTheServerSeconds() {
        noShowReply = json("""{"detail":{"ru":"Пассажир уже отмечен в машине — неявку не отметить.","ba":"Пассажир машинала тип билдәләнгән инде.","code":"passenger_onboard","boarding_undo_sec":120}}""", 409)
        card()
        compose.onNodeWithText("Не пришёл").performClick()
        compose.onNodeWithText("Да, не пришёл").performClick()
        waitFor("Пассажир в машине")
        compose.onAllNodesWithText("Исправить посадку ·", substring = true).assertCountEquals(1)
        compose.onAllNodesWithText("Сообщить о проблеме").assertCountEquals(0)
    }

    // ── «Не пришёл» через ожидание и с вопросом «Точно?» (решение 18.10.2026) ──

    /** Выезд через два часа: до срока «Не пришёл» на своём месте, но неактивна, под ней — когда станет
     *  можно. Касание ничего не открывает и сервер не зовёт. */
    @Test fun beforeTheWaitTheNoShowButtonIsLockedAndTheNoteSaysWhen() {
        card(noShowAt = opensIn(2 * 60 * 60_000L))
        compose.onNodeWithText("Не пришёл — можно отметить с", substring = true).assertIsDisplayed()
        compose.onNodeWithText("Не пришёл").assertIsNotEnabled()
        compose.onNodeWithText("Не пришёл").performClick()
        compose.onAllNodesWithText("Точно не пришёл?").assertCountEquals(0)
        // «Сел» при этом работает: посадку отмечают, когда человек подошёл, а не по часам.
        compose.onNodeWithText("Сел").assertIsEnabled()
        assertTrue(calls.isEmpty())
    }

    @Test fun afterTheWaitTheNoShowButtonIsBackAndTheNoteIsGone() {
        card(noShowAt = opensIn(-60_000L))
        compose.onNodeWithText("Не пришёл").assertIsEnabled()
        compose.onAllNodesWithText("Не пришёл — можно отметить с", substring = true).assertCountEquals(0)
        compose.onNodeWithText("Сел").assertIsDisplayed()
    }

    /**
     * Приёмка PR182: срок наступил — «Сел» не перемигивает и не сжимается. Раньше смена «подпись →
     * кнопка» анимировала весь ряд вместе с «Сел»: посреди смены их было два, а ширина прыгала с полной
     * до половины. Теперь место «Не пришёл» занято с первого кадра — меняется только оно.
     */
    @Test fun boardedButtonStaysPutWhenTheWaitIsOver() {
        var at by mutableStateOf<String?>(opensIn(2 * 60 * 60_000L))
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                DriverBoardingControls(bookingId = 42, bookingStatus = "confirmed", boardingUndoSec = 0,
                    passengerId = 7, passengerName = "Айгуль", noShowAt = at)
            }
        }
        compose.onNodeWithText("Не пришёл").assertIsNotEnabled()
        val before = boardedBounds()
        assertTrue("«Сел» — половина ряда, а не вся ширина", before.width > 0f)

        // Середина смены: «Сел» один, на том же месте и той же ширины.
        compose.mainClock.autoAdvance = false
        at = opensIn(-60_000L)
        Snapshot.sendApplyNotifications()
        compose.mainClock.advanceTimeByFrame()
        compose.mainClock.advanceTimeBy(CanonMotion.QUICK_MS.toLong() / 2)
        compose.onAllNodesWithTag("driverBoardedButton").assertCountEquals(1)
        compose.onAllNodesWithText("Сел").assertCountEquals(1)
        assertEquals(before, boardedBounds())

        // Смена закончилась: кнопка ожила, подписи нет, «Сел» там же.
        compose.mainClock.autoAdvance = true
        compose.waitForIdle()
        compose.onNodeWithText("Не пришёл").assertIsEnabled()
        compose.onAllNodesWithText("Не пришёл — можно отметить с", substring = true).assertCountEquals(0)
        assertEquals(before, boardedBounds())
    }

    /** «Сел» той же ширины и до «Подъезжаю» на поездке с остановками: место справа занято так же. */
    @Test fun boardedButtonIsTheSameWidthBeforeArrivingAndAfterTheWait() {
        var needs by mutableStateOf(true)
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                DriverBoardingControls(bookingId = 42, bookingStatus = "confirmed", boardingUndoSec = 0,
                    passengerId = 7, passengerName = "Айгуль",
                    noShowAt = if (needs) null else opensIn(-60_000L), noShowNeedsArriving = needs)
            }
        }
        compose.onNodeWithText("Подъезжаю").assertIsDisplayed()
        val arriving = boardedBounds()
        needs = false
        compose.waitForIdle()
        compose.onNodeWithText("Не пришёл").assertIsEnabled()
        assertEquals(arriving, boardedBounds())
    }

    // ── Поездка с остановками: сначала «Подъезжаю» (решение 18.10.2026) ──

    /** Пассажир ждёт на остановке: неявки нет, пока он не получил «Водитель подъезжает». */
    @Test fun rideWithStopsOffersArrivingInsteadOfNoShow() {
        card(needsArriving = true)
        compose.onNodeWithText("Подъезжаю").assertIsEnabled()
        compose.onNodeWithText("Сначала нажми «Подъезжаю» — пассажир получит уведомление").assertIsDisplayed()
        compose.onAllNodesWithText("Не пришёл").assertCountEquals(0)
        compose.onNodeWithText("Сел").assertIsEnabled()
        assertTrue(calls.isEmpty())
    }

    /** «Подъезжаю» с карточки: тот же `driver-status`, что на экране поездки, и сразу новый срок —
     *  «Не пришёл» на месте, неактивна, подпись «можно отметить с …». */
    @Test fun arrivingFromTheCardSendsTheStatusAndShowsTheNewWait() {
        val opens = opensIn(15 * 60_000L)
        markReply = json("""{"ok":true,"driver_phase":"arriving","no_show_at":"$opens","no_show_wait_sec":900,"no_show_needs_arriving":false}""")
        card(needsArriving = true)
        val before = boardedBounds()
        compose.onNodeWithText("Подъезжаю").performClick()
        waitFor("Не пришёл — можно отметить с", substring = true)
        assertEquals(listOf("""POST /bookings/42/driver-status {"status":"arriving"}"""), calls.toList())
        compose.waitForIdle()
        compose.onNodeWithText("Не пришёл").assertIsNotEnabled()
        compose.onAllNodesWithText("Подъезжаю").assertCountEquals(0)
        compose.onAllNodesWithText("Сначала нажми «Подъезжаю»", substring = true).assertCountEquals(0)
        assertEquals("Пассажир уведомлён", ShadowToast.getTextOfLatestToast())
        assertEquals(before, boardedBounds())
    }

    @Test fun lostCabinetArrivalReplyReusesTheKeyAndMeetingVersionAfterRestart() {
        val context = ApplicationProvider.getApplicationContext<Application>()
        val plain = MemoryDiskPreferences()
        val secure = MemoryDiskPreferences()
        Outbox.initStores(plain, secure)
        markReply = MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
        card(needsArriving = true, meetingVersion = 7)
        compose.onNodeWithText("Подъезжаю").performClick()
        waitForToast()
        assertEquals("Нет сети — отправим позже", ShadowToast.getTextOfLatestToast())
        assertEquals(1, Outbox.count(context, 42))
        val key = arrivingKeys.single()
        assertTrue(key.isNotBlank())
        compose.onAllNodesWithText("Не пришёл").assertCountEquals(0)

        Outbox.initStores(plain.restarted(), secure.restarted())
        markReply = json("""{"ok":true,"status":"confirmed","driver_phase":"","paused_points":["pickup"]}""")
        assertTrue(runBlocking { Outbox.flush(context) })
        assertEquals(listOf(key, key), arrivingKeys.toList())
        val arrivals = calls.filter { it.startsWith("POST /bookings/42/driver-status") }
        assertEquals(List(2) { 7 }, arrivals.map { JSONObject(it.substringAfter("/driver-status ")).getInt("meeting_version") })
        assertEquals(0, Outbox.count(context, 42))
    }

    /** Сервер ответил «сначала Подъезжаю» (строка списка устарела) — карточка возвращает «Подъезжаю». */
    @Test fun needsArrivingRefusalBringsTheArrivingButtonBack() {
        noShowReply = json(
            """{"detail":{"ru":"Сначала нажми «Подъезжаю» — пассажир получит уведомление. Неявку можно отметить через 15 минут после этого.","ba":"Башта «Яҡынлашам»ға баҫ.","code":"no_show_needs_arriving","no_show_at":null}}""",
            409,
        )
        card(noShowAt = opensIn(-60_000L))
        compose.onNodeWithText("Не пришёл").performClick()
        compose.onNodeWithText("Да, не пришёл").performClick()
        waitFor("Подъезжаю")
        compose.waitForIdle()
        compose.onNodeWithText("Сначала нажми «Подъезжаю» — пассажир получит уведомление").assertIsDisplayed()
        compose.onAllNodesWithText("Не пришёл").assertCountEquals(0)
        compose.onAllNodesWithText("Отмечена неявка", substring = true).assertCountEquals(0)
    }

    /** Приёмка PR184: «Подъезжаю» — не раньше чем за 30 минут до выезда. До этого кнопка на месте, но
     *  неактивна, а подпись говорит, с какого момента её можно нажать. Сервер не зовём. */
    @Test fun arrivingIsLockedUntilThirtyMinutesBeforeDeparture() {
        card(needsArriving = true, arrivingOpensAt = opensIn(2 * 60 * 60_000L))
        compose.onNodeWithText("Подъезжаю").assertIsNotEnabled()
        compose.onNodeWithText("«Подъезжаю» можно нажать с", substring = true).assertIsDisplayed()
        compose.onAllNodesWithText("Сначала нажми «Подъезжаю»", substring = true).assertCountEquals(0)
        compose.onNodeWithText("Подъезжаю").performClick()
        compose.onNodeWithText("Сел").assertIsEnabled()
        assertTrue("до срока «Подъезжаю» не уходит: $calls", calls.isEmpty())
    }

    /** Срок «Подъезжаю» уже прошёл — кнопка активна, подпись прежняя. */
    @Test fun arrivingOpensAtItsMoment() {
        card(needsArriving = true, arrivingOpensAt = opensIn(-60_000L))
        compose.onNodeWithText("Подъезжаю").assertIsEnabled()
        compose.onNodeWithText("Сначала нажми «Подъезжаю» — пассажир получит уведомление").assertIsDisplayed()
    }

    /** Часы телефона спешат: карточка решила, что уже можно, а сервер ответил «рано» — его словами, и кнопка
     *  снова неактивна по секундам сервера. */
    @Test fun arrivingTooEarlyRefusalLocksTheButtonAgain() {
        markReply = json(
            """{"detail":{"ru":"Рано: «Подъезжаю» можно нажать за 30 минут до выезда — пассажир выйдет к машине вовремя.","ba":"Иртә.","code":"arriving_too_early","arriving_opens_at":"${opensIn(-30_000L)}","arriving_wait_sec":600}}""",
            409,
        )
        card(needsArriving = true, arrivingOpensAt = opensIn(-60_000L))
        compose.onNodeWithText("Подъезжаю").performClick()
        waitForToast()
        assertEquals(
            "Рано: «Подъезжаю» можно нажать за 30 минут до выезда — пассажир выйдет к машине вовремя.",
            ShadowToast.getTextOfLatestToast(),
        )
        waitFor("«Подъезжаю» можно нажать с", substring = true)
        compose.onNodeWithText("Подъезжаю").assertIsNotEnabled()
        compose.onAllNodesWithText("Не пришёл").assertCountEquals(0)
    }

    /**
     * Приёмка PR184: на экране 360dp половина ряда — 148dp (список 16 + 16, карточка 12 + 12, зазор 8:
     * (360 − 32 − 24 − 8) / 2). С иконкой и полями AppButton «Подъезжаю» не влезала и переносилась посреди
     * слова. Теперь одна строка без обрезки на обоих языках, высота — как у «Сел».
     */
    private fun arrivingFitsTheCard(language: AppLanguage, label: String, largeText: Boolean = false) {
        val cardWidth = if (largeText) 264.dp else 304.dp
        val fontScale = if (largeText) 1.35f else 1f
        compose.setContent {
            CompositionLocalProvider(
                LocalAppLanguage provides language,
                LocalDensity provides Density(LocalDensity.current.density, fontScale),
            ) {
                androidx.compose.foundation.layout.Box(androidx.compose.ui.Modifier.width(cardWidth)) {
                    DriverBoardingControls(bookingId = 42, bookingStatus = "confirmed", boardingUndoSec = 0,
                        passengerId = 7, passengerName = "Айгуль", noShowNeedsArriving = true)
                }
            }
        }
        val node = compose.onNodeWithText(label, useUnmergedTree = true).fetchSemanticsNode()
        val layouts = mutableListOf<androidx.compose.ui.text.TextLayoutResult>()
        node.config[androidx.compose.ui.semantics.SemanticsActions.GetTextLayoutResult].action?.invoke(layouts)
        val layout = layouts.single()
        // Не `hasVisualOverflow`: он сравнивает ширину узла с шириной абзаца, а центрованный абзац
        // в одну строку размечается на всю доступную ширину — флаг загорается и тогда, когда слово
        // целиком на месте (CI PR184). Человеку важно другое: слово не обрезано многоточием и буквы
        // помещаются в кнопку. Это и проверяем; размеры — в сообщении, чтобы падение было понятным.
        val glyphs = layout.getLineRight(0) - layout.getLineLeft(0)
        val sizes = "size=${layout.size}; glyphs=$glyphs; paragraph=${layout.multiParagraph.width}; " +
            "constraints=${layout.layoutInput.constraints}"
        assertEquals("«$label» — одной строкой; $sizes", 1, layout.lineCount)
        assertTrue("«$label» не обрезана многоточием; $sizes", !layout.isLineEllipsized(0))
        // С местом, которое кнопка отдаёт надписи (а не с шириной самого узла — та округляется и на
        // CI вышла 95 при буквах 96.0: «Яҡынлашам» на месте, ошибка в долю точки).
        assertTrue("«$label» помещается в кнопку; $sizes",
            glyphs <= layout.layoutInput.constraints.maxWidth + 0.5f)
        val arriving = compose.onNodeWithTag("driverArrivingButton").fetchSemanticsNode().boundsInRoot
        val boarded = boardedBounds()
        assertEquals("кнопки одинаковой ширины", boarded.width, arriving.width, 0.5f)
        if (largeText) {
            assertEquals("кнопки выровнены по началу", boarded.left, arriving.left, 0.5f)
            assertTrue("«Сел» находится выше «$label»", boarded.bottom < arriving.top)
        } else {
            assertEquals("обе кнопки остаются в ряду", boarded.top, arriving.top, 0.5f)
            assertEquals("высота «$label» = высота «Сел»", boarded.height, arriving.height, 0.5f)
        }
    }

    @Test fun arrivingFitsHalfOfA360dpCardInRussian() = arrivingFitsTheCard(AppLanguage.Ru, "Подъезжаю")

    @Test fun arrivingFitsHalfOfA360dpCardInBashkir() = arrivingFitsTheCard(AppLanguage.Ba, "Яҡынлашам")

    @Test fun largeRussianArrivingLabelFitsTheNarrowCard() = arrivingFitsTheCard(AppLanguage.Ru, "Подъезжаю", largeText = true)

    @Test fun largeBashkirArrivingLabelFitsTheNarrowCard() = arrivingFitsTheCard(AppLanguage.Ba, "Яҡынлашам", largeText = true)

    @Test fun bashkirArrivingForTheDriver() {
        card(language = AppLanguage.Ba, needsArriving = true)
        compose.onNodeWithText("Яҡынлашам").assertIsEnabled()
        compose.onNodeWithText("Башта «Яҡынлашам»ға баҫ — пассажир хәбәр алыр").assertIsDisplayed()
        compose.onNodeWithText("Ултырҙы").assertIsDisplayed()
    }

    @Test fun tapOpensTheQuestionAndSendsNothingYet() {
        card(noShowAt = opensIn(-60_000L))
        compose.onNodeWithText("Не пришёл").performClick()
        compose.onNodeWithText("Точно не пришёл?").assertIsDisplayed()
        compose.onNodeWithText("Бронь снимется, место вернётся в продажу.", substring = true).assertIsDisplayed()
        compose.onNodeWithText("Да, не пришёл").assertIsDisplayed()
        compose.onNodeWithText("Подождать").assertIsDisplayed()
        assertTrue("с первого касания неявка не уходит: $calls", calls.isEmpty())
    }

    @Test fun waitingClosesTheQuestionAndLeavesTheBookingAlone() {
        card(noShowAt = opensIn(-60_000L))
        compose.onNodeWithText("Не пришёл").performClick()
        compose.onNodeWithText("Подождать").performClick()
        compose.waitUntil(15_000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            Snapshot.sendApplyNotifications()
            compose.onAllNodesWithText("Точно не пришёл?").fetchSemanticsNodes().isEmpty()
        }
        compose.onNodeWithText("Не пришёл").assertIsDisplayed()
        compose.onNodeWithText("Сел").assertIsDisplayed()
        assertTrue("«Подождать» ничего не отправляет: $calls", calls.isEmpty())
    }

    @Test fun yesSendsTheNoShowExactlyOnce() {
        card(noShowAt = opensIn(-60_000L))
        compose.onNodeWithText("Не пришёл").performClick()
        compose.onNodeWithText("Да, не пришёл").performClick()
        waitFor("Отмечена неявка", substring = true)
        assertEquals(1, calls.count { it.startsWith("POST /bookings/42/commands/v1/no-show") })
    }

    /** Строка списка устарела («Подъезжаю» нажали с другого телефона): сервер говорит «рано» — человек
     *  читает его слова, а срок из отказа снова закрывает кнопку и возвращает подпись (приёмка PR182). */
    @Test fun tooEarlyAnswerShowsTheServerWordsAndLocksTheButtonAgain() {
        noShowReply = json(
            """{"detail":{"ru":"Пока рано: пассажир ещё может подойти. Неявку можно отметить через 15 минут после «Подъезжаю».","ba":"Әле иртә.","code":"no_show_too_early","no_show_wait_sec":600,"no_show_at":"${opensIn(10 * 60_000L)}"}}""",
            409,
        )
        card(noShowAt = opensIn(-60_000L))
        compose.onNodeWithText("Не пришёл").performClick()
        compose.onNodeWithText("Да, не пришёл").performClick()
        waitForToast()
        assertEquals(
            "Пока рано: пассажир ещё может подойти. Неявку можно отметить через 15 минут после «Подъезжаю».",
            ShadowToast.getTextOfLatestToast(),
        )
        waitFor("Не пришёл — можно отметить с", substring = true)
        compose.onAllNodesWithText("Точно не пришёл?").assertCountEquals(0)
        compose.onNodeWithText("Сел").assertIsDisplayed()
        compose.onNodeWithText("Не пришёл").assertIsNotEnabled()
        compose.onAllNodesWithText("Отмечена неявка", substring = true).assertCountEquals(0)
    }

    /** Часы телефона спешат: по `no_show_at` срок уже прошёл, а сервер говорит «ещё 10 минут». Карточка
     *  ждёт по секундам сервера (`no_show_wait_sec`) и не показывает кнопку, на которую ответили «рано». */
    @Test fun tooEarlyWithAFastPhoneClockWaitsByTheServerSeconds() {
        noShowReply = json(
            """{"detail":{"ru":"Пока рано: пассажир ещё может подойти. Неявку можно отметить через 15 минут после времени выезда.","ba":"Әле иртә.","code":"no_show_too_early","no_show_wait_sec":600,"no_show_at":"${opensIn(-30_000L)}"}}""",
            409,
        )
        card(noShowAt = opensIn(-60_000L))
        compose.onNodeWithText("Не пришёл").performClick()
        compose.onNodeWithText("Да, не пришёл").performClick()
        waitForToast()
        waitFor("Не пришёл — можно отметить с", substring = true)
        compose.onNodeWithText("Не пришёл").assertIsNotEnabled()
    }

    @Test fun bashkirNoteAndQuestionForTheDriver() {
        card(language = AppLanguage.Ba, noShowAt = opensIn(2 * 60 * 60_000L))
        compose.onNodeWithText("Килмәне — ", substring = true).assertIsDisplayed()
        compose.onNodeWithText("Килмәне").assertIsNotEnabled()
    }

    @Test fun bashkirQuestionAfterTheWait() {
        card(language = AppLanguage.Ba, noShowAt = opensIn(-60_000L))
        compose.onNodeWithText("Килмәне").performClick()
        compose.onNodeWithText("Ысынлап та килмәнеме?").assertIsDisplayed()
        compose.onNodeWithText("Эйе, килмәне").assertIsDisplayed()
        compose.onNodeWithText("Көтөргә").assertIsDisplayed()
        assertTrue(calls.isEmpty())
    }

    @Test fun bashkirLabelsForTheDriver() {
        card(language = AppLanguage.Ba)
        compose.onNodeWithText("Ултырҙы").assertIsDisplayed()
        compose.onNodeWithText("Килмәне").assertIsDisplayed()
    }

    @Test fun undoClockCountsServerSeconds() {
        assertEquals("5:00", boardingUndoClock(300))
        assertEquals("4:59", boardingUndoClock(299))
        assertEquals("0:07", boardingUndoClock(7))
        assertEquals("0:00", boardingUndoClock(-3))
    }

    @Test fun passengerWaitsForTheDriverAndCanReportAProblem() {
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                PassengerBoardingWait(bookingId = 42, driverId = 9, driverName = "Ринат")
            }
        }
        compose.onNodeWithText("Водитель отметит посадку").assertIsDisplayed()
        compose.onAllNodesWithText("Я сел").assertCountEquals(0)
        compose.onNodeWithText("Сообщить о проблеме").performClick()
        waitFor("Открыть разбор")
    }

    @Test fun passengerOnOldServerHasNoDisputeButton() {
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ba) {
                PassengerBoardingWait(bookingId = 42, driverId = 0, driverName = "")
            }
        }
        compose.onNodeWithText("Йөрөтөүсе ултырыуҙы билдәләр").assertIsDisplayed()
        compose.onAllNodesWithText("Проблема тураһында хәбәр итергә").assertCountEquals(0)
    }

    @Test fun tripScreenSlotFollowsRoleAndStatus() {
        val noop: (com.yuldash.app.data.BoardingResult) -> Unit = {}
        assertTrue(activeTripBoardingSlot("passenger", "confirmed", 42, 9, "Ринат", 0, noop) != null)
        assertTrue(activeTripBoardingSlot("driver", "onboard", 42, 7, "", 120, noop) != null)
        assertTrue(activeTripBoardingSlot("driver", "confirmed", 42, 7, "", 0, noop) == null)
        // «В пути» пассажиру — «Водитель отметил посадку. Не садился — сообщи о проблеме» (приёмка PR174).
        assertTrue(activeTripBoardingSlot("passenger", "onboard", 42, 9, "Ринат", 0, noop) != null)
        assertTrue("без брони — демо, посадки нет", activeTripBoardingSlot("passenger", "confirmed", null, 0, "", 0, noop) == null)
    }
}
