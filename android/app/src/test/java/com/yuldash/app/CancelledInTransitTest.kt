package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import android.os.SystemClock
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.MemoryDiskPreferences
import com.yuldash.app.data.Outbox
import com.yuldash.app.data.TripPass
import com.yuldash.app.data.TripPassDeletion
import com.yuldash.app.data.TripPassStore
import com.yuldash.app.data.TripStateDto
import com.yuldash.app.data.parseBookingDetailsDto
import com.yuldash.app.data.parseBookingMineDto
import com.yuldash.app.data.parseDriverBookingDto
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import com.yuldash.app.data.ChatSocket
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.SnapshotWiringCleanupGuard
import com.yuldash.app.data.TripPassAuthorityFixture
import com.yuldash.app.data.finishOfflineWriteFixture02
import com.yuldash.app.data.poisonOfflinePassportFixture03
import kotlinx.coroutines.Job
import kotlinx.coroutines.ThreadContextElement
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext
import java.net.InetAddress
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowSystemClock
import java.io.File
import java.time.Duration
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Отмена, когда пассажир уже в машине, — честная (решение Александра 23.10.2026), экраны приложения.
 *
 * Было: водитель снял поездку на трассе — экран поездки у пассажира сам закрывался, как при любой
 * отмене, и человек оказывался на карте с «Найти другую поездку». Ни SOS, ни «Застрял на трассе», ни
 * госномера машины, из которой его высадили. Стало: по признаку сервера `cancelled_in_transit` экран
 * остаётся — «Поездку отменили в пути», SOS, «Застрял на трассе», «Сообщить о проблеме» (окно 6 ч),
 * машина и госномер; телефона водителя нет. Обычная отмена закрывает экран ровно как раньше.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class CancelledInTransitTest {
    companion object { private val cleanupGuard = SnapshotWiringCleanupGuard() }
    private val requestJobs = RequestJobs()
    private var contentSet = false
    private var serverStarted = false
    private var sessionInstalled = false
    @get:Rule val compose = createComposeRule(effectContext = requestJobs)
    private val context = ApplicationProvider.getApplicationContext<Context>()
    private val plain = MemoryDiskPreferences()
    private val secure = MemoryDiskPreferences()
    private val mounted = mutableStateOf(false)
    private lateinit var server: MockWebServer
    private val requests = CopyOnWriteArrayList<String>()
    private val trace = CopyOnWriteArrayList<String>()   // ApiClient.testTrace: вызовы сети и кадры экрана поездки
    private val ownTrace: (String) -> Unit = { line -> trace += line; if (line.startsWith("вошли в вызов ")) requestJobs.record() }
    private val preparationRequests = CopyOnWriteArrayList<String>()
    @Volatile private var preparingPassDetails: String? = null
    @Volatile private var preparingEntryRole = false
    private var tripEndCalls = 0
    private var sosCalls = 0
    private var stoppedCalls = 0
    private var leaveOnSos = false
    @Volatile private var role = "passenger"
    // Признак отмены в пути — у каждой ручки свой: проверяем и случай, когда он пришёл только из одной.
    @Volatile private var roleFlag = true
    @Volatile private var detailsFlag = true
    private var inTransit: Boolean
        get() = roleFlag && detailsFlag
        set(value) { roleFlag = value; detailsFlag = value }
    @Volatile private var reportSec = 3600
    @Volatile private var offline = false   // трасса без связи: каждое соединение рвётся
    @Volatile private var roleBody: String? = null   // ответ /role вместо обычного (пустой 200 — сбой прокси или сервера)
    @Volatile private var detailsBody: String? = null
    @Volatile private var carRemainingMs = 3_600_000L
    @Volatile private var detailsGate: CountDownLatch? = null   // детали брони отвечают только после открытия
    @Volatile private var detailsAfterRole = false   // детали отвечают позже первого опроса /role
    @Volatile private var roleAfterDetails = false   // опрос /role отвечает позже первых деталей
    private val roleServed = CountDownLatch(1)
    private val detailsServed = CountDownLatch(1)
    private val responseOrderGate = CountDownLatch(1)
    // Оценка водителя после отмены в пути (решение 24.10.2026): что разрешает сервер и что он ответит на звёзды.
    @Volatile private var canRate = false
    @Volatile private var myStars = 0
    @Volatile private var rateRefusal: String? = null   // текст отказа сервера (409) вместо 200
    private val rated = CopyOnWriteArrayList<String>()

    private fun roleJson() = """{"role":"$role","status":"cancelled","driver_phase":"","peer_id":9,""" +
        """"problem_report_sec":$reportSec,"cancelled_in_transit":$roleFlag}"""

    private fun detailsJson() = """{"booking_id":42,"ride_id":7,"role":"$role","status":"cancelled","contact_unlocked":false,""" +
        """"from_city":"Город А","to_city":"Город Б","driver_name":"Ринат","driver_car":"Лада Веста",""" +
        """"driver_car_color":"серая","driver_plate":"М555ОР102","driver_phone":"","cancelled_in_transit":$detailsFlag,""" +
        """"cancelled_car_remaining_ms":$carRemainingMs,"can_rate":$canRate,"my_stars":$myStars}"""

    @Before fun setup() {
        cleanupGuard.requireHealthy()
        check(ApiClient.testTrace == null)
        TripPassStore.initStores(plain, secure)
        Outbox.initStores(MemoryDiskPreferences(), null)
        InTransitCancels.clearForTest()
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                // Обрыв «в самом начале» MockWebServer берёт только из peek(): из dispatch() он отвечал
                // пустым 200, и «без сети» на деле было «сервер ответил пусто» (CI PR207; ApiClientNetworkTest).
                override fun peek(): MockResponse =
                    if (offline) MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START) else super.peek()
                override fun dispatch(request: RecordedRequest): MockResponse {
                    // A connection established before the link drops can reuse its socket.
                    if (offline) return MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
                    if (request.path?.startsWith("/bookings/42/") == true &&
                        request.getHeader("Authorization") != "Bearer " + TripPassAuthorityFixture.jwt(11)) return MockResponse().setResponseCode(403)
                    if (preparingEntryRole && request.path == "/bookings/42/role") {
                        if (request.method != "GET") return MockResponse().setResponseCode(405)
                        preparationRequests += request.method + " " + request.path
                        return MockResponse().setHeader("Content-Type", "application/json").setBody(cancelledEntryRole09())
                    }
                    preparingPassDetails?.let { details ->
                        val body = when (request.path) { "/bookings/42/details" -> details; "/bookings/42/boarding-code" -> """{"code":"4821"}"""; else -> null }
                        if (body != null) { preparationRequests += request.method + " " + request.path; return MockResponse().setBody(body) }
                    }
                    requests.add("${request.method} ${request.path}")
                    val body = when (request.path) {
                        "/bookings/42/role" -> roleBody ?: run {
                            if (roleAfterDetails) { responseOrderGate.await(10, TimeUnit.SECONDS); Thread.sleep(300) }
                            roleJson().also { roleServed.countDown() }
                                .also { if (detailsAfterRole) responseOrderGate.countDown() }
                        }
                        "/bookings/42/details" -> {
                            detailsGate?.await(10, TimeUnit.SECONDS)
                            if (detailsAfterRole) { responseOrderGate.await(10, TimeUnit.SECONDS); Thread.sleep(300) }
                            (detailsBody ?: detailsJson()).also { detailsServed.countDown() }
                                .also { if (roleAfterDetails) responseOrderGate.countDown() }
                        }
                        "/bookings/42/messages" -> """{"items":[]}"""
                        "/bookings/42/boarding-code" -> """{"code":""}"""
                        "/bookings/42/rate" -> {
                            rated += request.body.readUtf8()
                            rateRefusal?.let { msg ->
                                return MockResponse().setResponseCode(409).setHeader("Content-Type", "application/json")
                                    .setBody("""{"detail":{"ru":"$msg","ba":"$msg"}}""")
                            }
                            """{"ratee_id":9,"rating":4.0,"count":1}"""
                        }
                        else -> return MockResponse().setResponseCode(404).setBody("{}")
                    }
                    return MockResponse().setHeader("Content-Type", "application/json").setBody(body)
                }
            }
            start(InetAddress.getByAddress(byteArrayOf(127, 0, 0, 1)), 0)
        }
        serverStarted = true
        TripPassAuthorityFixture.installSession(server.url("/").newBuilder().host("127.0.0.1").build().toString().trimEnd('/'), 11)
        sessionInstalled = true
        assertEquals(11, OfflineTripSnapshots.currentOwner()?.userId)
        assertTrue(ApiClient.isCurrentSession(ApiClient.queueSessionGeneration()))
        ApiClient.testTrace = ownTrace
    }

    @After fun cleanup() {
        var stage06 = 0
        try {
            cleanupGuard.requireHealthy()
            detailsGate?.countDown()
            stage06 = 1
            if (contentSet) {
                compose.runOnIdle { mounted.value = false }
                settle()
                compose.waitForIdle()
            }
            responseOrderGate.countDown()
            requestJobs.awaitCompleted(if (serverStarted) server.port else null) { compose.mainClock.advanceTimeByFrame() }
            stage06 = 2
            if (sessionInstalled) {
                ApiClient.logout()
            }
            stage06 = 3
            finishOfflineWriteFixture02(cleanupGuard) {
                check(ApiClient.testTrace == null || ApiClient.testTrace === ownTrace)
                if (serverStarted) {
                    stage06 = 4
                    server.shutdown()
                    stage06 = 5
                }
                ApiClient.resetForTest()
                ApiClient.testTimeoutMs = null
                TripPassStore.initStores(MemoryDiskPreferences(), null)
                Outbox.initStores(MemoryDiskPreferences(), null)
                InTransitCancels.clearForTest()
            }
        } catch (failure: Throwable) {
            runCatching {
                println(cancelledCleanupObservation06(this, stage06))
            }
            poisonOfflinePassportFixture03(cleanupGuard, failure)
        } finally {
            if (ApiClient.testTrace === ownTrace) {
                ApiClient.testTrace = null
            }
        }
    }

    /** Observes real API jobs; no Job/dispatcher replacement and no shared-client shutdown. */
    private class RequestJobs : ThreadContextElement<Job?>, AbstractCoroutineContextElement(Key) {
        companion object Key : CoroutineContext.Key<RequestJobs>
        private val current = ThreadLocal<Job?>()
        private val started = CopyOnWriteArrayList<Job>()
        @Volatile private var missingParent = false
        override fun updateThreadContext(context: CoroutineContext): Job? = current.get().also { current.set(context[Job]) }
        override fun restoreThreadContext(context: CoroutineContext, oldState: Job?) { current.set(oldState) }
        fun record() { current.get()?.let { started += it; val caller = it.parent; if (caller == null) missingParent = true else started += caller } }
        fun awaitCompleted(port: Int?, advanceFrame: () -> Unit) = runBlocking { withTimeout(5_000) {
            check(!missingParent) { "Owned caller completion unavailable" }
            val lazyClient = ChatSocket::class.java.getDeclaredField("client\$delegate").apply { isAccessible = true }.get(null) as Lazy<*>
            val client = lazyClient.takeIf { it.isInitialized() }?.value as? okhttp3.OkHttpClient
            while (started.any { !it.isCompleted } || (client?.dispatcher?.let { it.runningCalls() + it.queuedCalls() }.orEmpty()
                    .any { it.request().url.host == "127.0.0.1" && it.request().url.port == port })) {
                Snapshot.sendApplyNotifications()
                advanceFrame()
                Shadows.shadowOf(Looper.getMainLooper()).idle()
                delay(10)
            }
        } }
    }

    // Ожидание простых переменных (счётчики, диск) — idle Looper + доставка снимков (testing.md, правило 5).
    private fun settle() {
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        Snapshot.sendApplyNotifications()
    }

    private fun waitFor(what: String, condition: () -> Boolean) {
        try {
            compose.waitUntil(15_000) { settle(); condition() }
        } catch (e: ComposeTimeoutException) {
            throw AssertionError("$what: запросы=${requests.toList()}, tripEnd=$tripEndCalls, stopped=$stoppedCalls, " +
                "память=[${InTransitCancels.describeForTest()}], сессия=${ApiClient.queueSessionGeneration()}, " +
                "след=${trace.takeLast(30)}, экран=${screenTree()}", e)
        }
    }

    // Что нарисовано на самом деле (все корни, в том числе окна): без этого сбой в CI не разобрать.
    private fun screenTree(): String = runCatching {
        "подсказка=${InTransitCancels.hint(42, ApiClient.queueSessionGeneration())} | " +
            compose.onAllNodes(isRoot(), useUnmergedTree = true).printToString(maxDepth = 60).replace("\n", " | ").take(6000)
    }.getOrElse { "не снять: ${it.message}" }

    private fun waitForText(text: String) = waitFor("нет «$text»") {
        compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
    }

    /** Positive DETAILS/CODE preparation is always before the original fault boundary. */
    private fun preparePassThroughHttp(): TripPass =
        prepareCancelledPass09(plain, secure, preparationRequests) { preparingPassDetails = it }
    private fun savePreparedPass(pass: TripPass) {
        val before = preparationRequests.size
        assertTrue(TripPassStore.save(context, pass))
        assertEquals(before, preparationRequests.size)
        assertEquals(pass.toJson().toString(), secure.restarted().getString("pass_42", null))
    }
    private fun savePass() = savePreparedPass(preparePassThroughHttp())

    private fun fixtureCar(car: String, plate: String) = InTransitCar(car, plate, SystemClock.elapsedRealtime() + carRemainingMs)

    private fun openTrip(language: AppLanguage = AppLanguage.Ru, hint: ActiveTripTerminalHint? = null,
        lifecycleOwner: LifecycleOwner? = null) {
        mounted.value = true
        contentSet = true
        compose.setContent {
            if (mounted.value) {
                CompositionLocalProvider(LocalAppLanguage provides language,
                    LocalLifecycleOwner provides (lifecycleOwner ?: LocalLifecycleOwner.current)) {
                    // Без поездки и координат городов настоящий MapKit не поднимается.
                    ActiveTripScreen(ride = null, contacts = emptyList(), bookingId = 42, terminalHint = hint,
                        onBack = {}, onTripEnd = { tripEndCalls++; mounted.value = false },
                        onSos = { sosCalls++; if (leaveOnSos) mounted.value = false },   // уход на экран SOS
                        onTripStopped = { stoppedCalls++ })
                }
            }
        }
    }

    // ── Экран поездки ──

    @Test fun `отменили в пути — экран не закрывается сам и ведёт к помощи`() {
        savePass()
        openTrip()
        waitForText("Поездку отменили в пути")
        // Паспорт с телефоном водителя всё равно удаляется — остаются машина и номер.
        waitFor("паспорт не удалён") { !secure.restarted().contains("pass_42") }
        waitForText("серая Лада Веста")
        repeat(20) { settle() }
        compose.waitForIdle()
        assertEquals("экран отмены в пути закрылся сам", 0, tripEndCalls)
        assertTrue(mounted.value)
        compose.onNodeWithText("Поездку отменили в пути").assertIsDisplayed()
        compose.onNodeWithText("серая Лада Веста").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("М555ОР102").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText("+79990001122", substring = true).assertCountEquals(0)
        compose.onAllNodesWithText("Найти другую поездку").assertCountEquals(0)
        compose.onNodeWithText("SOS — нужна помощь").performScrollTo().performClick()
        assertEquals(1, sosCalls)
        compose.onNodeWithText("Закрыть").performScrollTo().performClick()
        waitFor("«Закрыть» не закрыл") { tripEndCalls == 1 }
        assertFalse(mounted.value)
    }

    @Test fun `обычная отмена закрывает экран как раньше`() {
        val prepared = preparePassThroughHttp()
        inTransit = false
        savePreparedPass(prepared)
        openTrip()
        waitFor("обычная отмена не закрыла экран") { tripEndCalls > 0 }
        compose.waitForIdle()
        assertEquals(1, tripEndCalls)
        assertFalse(mounted.value)
        assertFalse(secure.restarted().contains("pass_42"))
        assertEquals("экрана помощи не было — гасить поездку отдельно незачем", 0, stoppedCalls)
    }

    @Test fun `водителю отмена в пути закрывает экран как раньше — он отменил сам`() {
        role = "driver"
        openTrip()
        waitFor("экран водителя не закрылся") { tripEndCalls > 0 }
        assertEquals(1, tripEndCalls)
        assertEquals(0, stoppedCalls)
    }

    @Test fun `по пушу — сразу экран помощи, Застрял на трассе и Сообщить о проблеме`() {
        assertEquals(11, OfflineTripSnapshots.currentOwner()?.userId)   // «Застрял» и разбор живут только во входе
        openTrip(hint = knownTerminalTripHint(42, "cancelled", "passenger", inTransit = true))
        compose.onNodeWithText("Поездку отменили в пути").assertIsDisplayed()
        // Паспорта нет — машину и номер экран дочитывает из деталей брони сам.
        waitForText("М555ОР102")
        assertTrue(requests.contains("GET /bookings/42/details"))
        compose.onNodeWithText("Застрял на трассе").performScrollTo().assertIsDisplayed()
        waitForText("Сообщить о проблеме")   // окно разбора и водитель — из ответа /role
        compose.onNodeWithText("Сообщить о проблеме").performScrollTo().performClick()
        waitForText("Нагрубили")   // тип не подставлен: что случилось, знает человек
        assertEquals(0, tripEndCalls)
    }

    @Test fun `окно разбора закрыто — Сообщить о проблеме нет`() {
        reportSec = 0
        assertEquals(11, OfflineTripSnapshots.currentOwner()?.userId)
        openTrip(hint = knownTerminalTripHint(42, "cancelled", "passenger", inTransit = true))
        waitForText("М555ОР102")
        waitFor("не спросили /role") { requests.contains("GET /bookings/42/role") }
        repeat(10) { settle() }
        compose.onAllNodesWithText("Сообщить о проблеме").assertCountEquals(0)
        compose.onNodeWithText("Застрял на трассе").performScrollTo().assertIsDisplayed()
    }

    @Test fun `по-башкирски — тот же экран`() {
        openTrip(AppLanguage.Ba, knownTerminalTripHint(42, "cancelled", "passenger", inTransit = true))
        compose.onNodeWithText("Сәфәр юлда кире алынды").assertIsDisplayed()
        compose.onNodeWithText("SOS — ярҙам кәрәк").performScrollTo().assertIsDisplayed()
        waitForText("М555ОР102")
        compose.onNodeWithText("Машина һәм дәүләт номеры").assertIsDisplayed()
        compose.onNodeWithText("Ябырға").performScrollTo().assertIsDisplayed()
    }

    // ── «Детали поездки», куда ведёт пуш ──

    private fun openBooking(language: AppLanguage = AppLanguage.Ru) {
        mounted.value = true; contentSet = true
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides language) {
                BookingScreen(
                    ride = Ride(id = "7", from = "Город А", to = "Город Б", time = "завтра, 09:00", driver = "Ринат",
                        car = "Лада Веста", price = 500, seats = 1, rating = 4.9, verified = true, boosted = false),
                    bookingId = 42, ads = emptyList(), adStats = emptyMap(), onBack = {}, onMessage = {},
                    onAdImpression = {}, onAdClick = {}, bookingStatus = "cancelled", onSos = { sosCalls++ },
                    onConfirmRide = { _, _, _, _, _, _, _, _ -> fail("история брони не создаёт бронь") },
                )
            }
        }
    }

    @Test fun `детали брони — вместо «Найти другую поездку» путь к помощи`() {
        openBooking()
        waitForText("Поездку отменили в пути")
        compose.onAllNodesWithText("Найти другую поездку").assertCountEquals(0)
        compose.onAllNodesWithText("Бронь отменена").assertCountEquals(0)
        compose.onNodeWithText("серая Лада Веста").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("М555ОР102").performScrollTo().assertIsDisplayed()
        waitFor("не дочитали водителя и окно разбора") { requests.contains("GET /bookings/42/role") }
        compose.onNodeWithText("SOS — нужна помощь").performScrollTo().performClick()
        assertEquals(1, sosCalls)
    }

    @Test fun `детали брони по-башкирски`() {
        openBooking(AppLanguage.Ba)
        waitForText("Сәфәр юлда кире алынды")
        compose.onAllNodesWithText("Башҡа сәфәр табыу").assertCountEquals(0)
        compose.onNodeWithText("SOS — ярҙам кәрәк").performScrollTo().assertIsDisplayed()
    }

    @Test fun openBookingDetailsUseTheNewAcceptedVehicleData() {
        val first = runBlocking { ApiClient.getBookingDetails(42).getOrThrow() }
        assertTrue(OfflineTripSnapshots.freshDetails(first))
        val displayed = mutableStateOf(first)
        mounted.value = true
        contentSet = true
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                bookingCancelledOverride(displayed.value, "cancelled", false, { sosCalls++ }, {})
            }
        }
        waitForText(first.driverPlate)
        compose.onNodeWithText(first.driverPlate).performScrollTo().assertIsDisplayed()

        detailsBody = JSONObject(detailsJson())
            .put("driver_car", "")
            .put("driver_car_color", "")
            .put("driver_plate", "")
            .toString()
        val second = runBlocking { ApiClient.getBookingDetails(42).getOrThrow() }
        assertTrue(OfflineTripSnapshots.currentAcceptedDetails(second))
        assertEquals(first.bookingId, second.bookingId)
        compose.runOnIdle { displayed.value = second }

        compose.onAllNodesWithText(first.driverPlate).assertCountEquals(0)
        compose.onAllNodesWithText("серая Лада Веста").assertCountEquals(0)
        compose.onNodeWithText("SOS — нужна помощь").performScrollTo().assertIsDisplayed().performClick()
        assertEquals(1, sosCalls)
    }

    @Test fun `обычная отмена в деталях брони — «Найти другую поездку», как раньше`() {
        inTransit = false
        openBooking()
        // Сначала свежие детали с сервера, потом проверка: «Найти другую поездку» видно и до них.
        waitFor("детали не загрузились") {
            requests.contains("GET /bookings/42/details") &&
                compose.onAllNodesWithText("Обновляем подтверждение поездки").fetchSemanticsNodes().isEmpty()
        }
        waitForText("Найти другую поездку")
        compose.onAllNodesWithText("Поездку отменили в пути").assertCountEquals(0)
        assertFalse("обычной отмене /role не нужен", requests.contains("GET /bookings/42/role"))
    }

    // ── Куда ведёт пуш, признак и разбор ответов ──

    @Test fun `пуш пассажиру об отмене в пути ведёт на экран поездки, остальное — как было`() {
        assertEquals(Screen.ActiveTrip, bookingLinkScreen("passenger", "cancelled", completed = false, cancelledInTransit = true))
        assertEquals(Screen.Booking, bookingLinkScreen("passenger", "cancelled", completed = false))
        assertEquals("водителю — кабинет, как раньше", Screen.DriverCabinet,
            bookingLinkScreen("driver", "cancelled", completed = false, cancelledInTransit = true))
        val vm = YuldashViewModel(androidx.lifecycle.SavedStateHandle())
        assertEquals(Screen.ActiveTrip, vm.applyBookingLink(42, "passenger", "cancelled", completed = false, cancelledInTransit = true))
        assertNull("живое гео по отменённой брони не включаем", vm.activeTrip.value)
        assertEquals(42, vm.activeBookingId.value)
        assertTrue(knownTerminalTripHint(42, "cancelled", "passenger", inTransit = true)!!.inTransit)
        assertFalse("признак — только у отменённой", knownTerminalTripHint(42, "done", "passenger", inTransit = true)!!.inTransit)
    }

    @Test fun `признак — только со слова сервера и только у пассажира`() {
        val state = CancelledInTransitState(false)
        assertFalse(state.keepsScreen("passenger"))
        state.accept(TripStateDto("passenger", "cancelled", "", peerId = 9, problemReportSec = 60, cancelledInTransit = false))
        assertFalse("обычная отмена — экран закрывается", state.keepsScreen("passenger"))
        state.accept(TripStateDto("passenger", "cancelled", "", peerId = 9, problemReportSec = 60, cancelledInTransit = true))
        assertTrue(state.keepsScreen("passenger"))
        assertFalse(state.keepsScreen("driver"))
        assertFalse(state.keepsScreen(""))
        assertEquals(9, state.driverId)
        assertEquals(60, state.reportSec)
        val pass = TripPass.fromJson(JSONObject().put("booking_id", 42).put("driver_car", "серая Лада Веста")
            .put("driver_plate", "М555ОР102").put("driver_phone", "+79990001122").put("driver_name", "Ринат"))
        state.keep(pass)
        assertEquals("Ринат", state.driverName)
        assertNull(state.car)
    }

    @Test fun `ответы сервера — признак разбирается, старый сервер даёт false`() {
        val started = SystemClock.elapsedRealtime()
        val details = parseBookingDetailsDto(JSONObject(detailsJson()), started)
        assertTrue(details.cancelledInTransit)
        assertTrue(showsCancelledInTransit(details))
        assertEquals(InTransitCar("серая Лада Веста", "М555ОР102", started + carRemainingMs), inTransitCarOf(details))
        assertFalse(parseBookingDetailsDto(JSONObject("""{"booking_id":42,"status":"cancelled"}""")).cancelledInTransit)
        assertFalse("водителю экрана нет", showsCancelledInTransit(details.copy(role = "driver")))
        assertTrue(parseBookingMineDto(JSONObject("""{"id":42,"status":"cancelled","cancelled_in_transit":true}""")).cancelledInTransit)
        assertFalse(parseBookingMineDto(JSONObject("""{"id":42,"status":"cancelled"}""")).cancelledInTransit)
        assertEquals(7, parseDriverBookingDto(JSONObject("""{"booking_id":42,"ride_id":7,"status":"onboard"}""")).rideId)
        assertEquals("старый сервер без ride_id", 0, parseDriverBookingDto(JSONObject("""{"booking_id":42}""")).rideId)
    }

    @Test fun cancellationCarUsesRequestStartAndExpiresAtExactElapsedDeadline() {
        val started = SystemClock.elapsedRealtime()
        val body = JSONObject(detailsJson()).put("cancelled_car_remaining_ms", 100)
        val details = parseBookingDetailsDto(body, started)
        assertEquals(started + 100L, details.cancelledCarUntilElapsedMs)
        ShadowSystemClock.advanceBy(Duration.ofMillis(99))
        val cached = inTransitCarOf(details)
        assertTrue(cached.visible())
        ShadowSystemClock.advanceBy(Duration.ofMillis(1))
        assertEquals(started + 100L, SystemClock.elapsedRealtime())
        assertFalse(cached.visible())
        assertFalse(inTransitCarOf(details).known)

        for (invalid in listOf(JSONObject.NULL, 0, -1, "100", 1.5, Long.MAX_VALUE)) {
            val parsed = parseBookingDetailsDto(body.put("cancelled_car_remaining_ms", invalid), started + 1L)
            assertNull(parsed.cancelledCarUntilElapsedMs)
            assertFalse(inTransitCarOf(parsed).known)
        }
        body.remove("cancelled_car_remaining_ms")
        assertFalse(inTransitCarOf(parseBookingDetailsDto(body, SystemClock.elapsedRealtime())).known)
    }

    // ── Приёмка PR207: поездка гаснет сразу, экран помощи переживает уход и сеть, признак из одной ручки ──

    @Test fun `экран помощи сразу гасит живое гео и маршрут, но сам остаётся`() {
        savePass()
        openTrip()
        waitForText("Поездку отменили в пути")
        waitFor("поездку не остановили") { stoppedCalls == 1 }
        repeat(10) { settle() }
        assertEquals("ровно один раз", 1, stoppedCalls)
        assertEquals("экран помощи не закрылся", 0, tripEndCalls)
        // Приложение по этому сигналу гасит activeTrip: сервис живого гео и маршрут на главной карте.
        val app = File("src/main/java/com/yuldash/app/YuldashApp.kt").readText()
        assertTrue("YuldashApp не гасит поездку", app.contains("onTripStopped = { activeTrip = null }"))
    }

    private fun sosAndBackWithoutNetwork(lostNotification: Boolean) {
        savePass()
        leaveOnSos = true
        openTrip()
        // Сначала экран помощи, потом госномер на нём: госномер виден и в паспорте живой поездки,
        // и SOS, нажатый до экрана помощи, проверял бы не то.
        waitForText("Поездку отменили в пути")
        waitForText("М555ОР102")
        compose.onNodeWithText("SOS — нужна помощь").performScrollTo().performClick()
        waitFor("не ушли на SOS") {
            !mounted.value && compose.onAllNodesWithText("Поездку отменили в пути").fetchSemanticsNodes().isEmpty()
        }
        offline = true   // паспорт уже удалён, сервер недоступен — помнит только этот вход
        requests += "— возврат —"; trace += "— возврат (stopped=$stoppedCalls) —"
        val back = {
            compose.runOnIdle { mounted.value = true }
            waitForText("Поездку отменили в пути")
            waitForText("М555ОР102")
        }
        if (lostNotification) withLostGlobalSnapshotNotification(back) else back()
        compose.onNodeWithText("SOS — нужна помощь").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText("Обновляем данные поездки").assertCountEquals(0)
        assertEquals(1, sosCalls)
        assertEquals(0, tripEndCalls)
    }

    @Test fun `SOS и назад без сети — экран помощи и госномер на месте`() = sosAndBackWithoutNetwork(false)

    @Test fun `SOS и назад без сети — и когда сигнал снимка потерялся`() = sosAndBackWithoutNetwork(true)

    @Test fun expiredCancellationCarStaysHiddenWithoutNetworkAfterResumeAndReturnFromSos() {
        val owner = object : LifecycleOwner {
            val registry = LifecycleRegistry(this)
            override val lifecycle: Lifecycle get() = registry
        }
        carRemainingMs = 60_000L
        savePass()
        leaveOnSos = true
        openTrip(lifecycleOwner = owner)
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.RESUMED }
        waitForText("М555ОР102")
        val deadline = requireNotNull(OfflineTripSnapshots.projection(42)?.details?.cancelledCarUntilElapsedMs)
        compose.onNodeWithText("М555ОР102").performScrollTo().assertIsDisplayed()
        val detailsBeforeOffline = requests.count { it == "GET /bookings/42/details" }
        offline = true
        compose.runOnIdle {
            owner.registry.currentState = Lifecycle.State.STARTED
            val left = deadline - SystemClock.elapsedRealtime()
            assertTrue(left > 0)
            ShadowSystemClock.advanceBy(Duration.ofMillis(left))
            owner.registry.currentState = Lifecycle.State.RESUMED
        }
        waitForText("Машина и госномер недоступны")
        compose.onAllNodesWithText("М555ОР102").assertCountEquals(0)
        compose.onAllNodesWithText("серая Лада Веста").assertCountEquals(0)
        compose.onNodeWithText("SOS — нужна помощь").performScrollTo().performClick()
        waitFor("не ушли на SOS") { !mounted.value }
        compose.runOnIdle { mounted.value = true }
        waitForText("Поездку отменили в пути")
        compose.onAllNodesWithText("М555ОР102").assertCountEquals(0)
        compose.onAllNodesWithText("серая Лада Веста").assertCountEquals(0)
        assertEquals(detailsBeforeOffline, requests.count { it == "GET /bookings/42/details" })
        assertEquals(1, sosCalls)
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.DESTROYED }
    }

    @Test fun `ответ сервера без роли не убирает экран помощи`() {
        // Пустой 200 на опрос (сбой прокси или сервера) стирал роль пассажира — и с ней экран помощи (CI PR207).
        roleBody = "{}"
        openTrip(hint = knownTerminalTripHint(42, "cancelled", "passenger", inTransit = true))
        waitForText("Поездку отменили в пути")
        waitFor("опрос /role не вернулся") { trace.any { it.contains("ВЫШЛИ из вызова GET /bookings/42/role") } }
        repeat(10) { settle() }
        compose.waitForIdle()
        compose.onNodeWithText("Поездку отменили в пути").assertIsDisplayed()
        compose.onAllNodesWithText("Поездка отменена").assertCountEquals(0)
        assertEquals(0, tripEndCalls)
    }

    @Test fun `чужой вход не видит запомненную отмену в пути`() {
        val owner = ApiClient.queueSessionGeneration()
        InTransitCancels.record(42, owner, fixtureCar("серая Лада Веста", "М555ОР102"), "Ринат")
        assertEquals(knownTerminalTripHint(42, "cancelled", "passenger", inTransit = true), InTransitCancels.hint(42, owner))
        assertNull("другой вход", InTransitCancels.hint(42, owner + 1))
        assertNull("запись прошлого входа стёрта", InTransitCancels.hint(42, owner))
        val state = CancelledInTransitState(false)
        InTransitCancels.restoreInto(42, owner, state)
        assertFalse(state.cancelled)
        assertNull(state.car)
    }

    @Test fun `выход из аккаунта стирает запомненную отмену в пути`() {
        InTransitCancels.record(42, ApiClient.queueSessionGeneration(), fixtureCar("серая Лада Веста", "М555ОР102"), "Ринат")
        ApiClient.logout()
        // Смотрим саму память, а не hint(): hint() со свежим входом стёр бы чужую запись и без выхода.
        assertEquals("", InTransitCancels.describeForTest())
    }

    @Test fun `признак только в деталях брони — экран помощи всё равно остаётся`() {
        assertFalse(contentSet)
        assertFalse(mounted.value)
        prepareCancelledDetailsFirstEntry09(context, plain, secure, preparationRequests, cleanupGuard,
            ::preparePassThroughHttp, ::savePreparedPass) { preparingEntryRole = it }
        roleFlag = false   // опрос /role о пути молчит
        roleAfterDetails = true   // детали брони (экран читает их сам, пока поездка жива) пришли первыми
        openTrip()
        waitForText("Поездку отменили в пути")
        waitForText("М555ОР102")
        // Ответ опроса применён (водитель и окно разбора — только из /role), и экран всё ещё здесь.
        waitForText("Сообщить о проблеме")
        repeat(10) { settle() }
        assertEquals("опрос без признака закрыл экран помощи", 0, tripEndCalls)
    }

    @Test fun `признак только в опросе — экран помощи, машина из деталей`() {
        detailsFlag = false   // детали о пути молчат, но машину и номер отдают
        detailsAfterRole = true
        openTrip()
        waitForText("Поездку отменили в пути")
        waitForText("М555ОР102")
        repeat(10) { settle() }
        assertEquals("экран помощи закрылся", 0, tripEndCalls)
    }

    @Test fun `паспорт не удалился — «Закрыть» убирает окно, экран помощи остаётся`() {
        val prepared = preparePassThroughHttp()
        plain.failWriteOf = TripPassDeletion.KEY
        assertEquals(TripPassDeletion.KEY, plain.failWriteOf)
        savePreparedPass(prepared)
        openTrip()
        assertEquals(TripPassDeletion.KEY, plain.failWriteOf)
        waitForText("Не удалось удалить сохранённую поездку")
        compose.onNode(hasText("Закрыть") and hasAnyAncestor(isDialog())).performClick()
        waitFor("окно не закрылось") {
            compose.onAllNodesWithText("Не удалось удалить сохранённую поездку").fetchSemanticsNodes().isEmpty()
        }
        repeat(10) { settle() }
        assertEquals("ушли с экрана помощи", 0, tripEndCalls)
        compose.onNodeWithText("Поездку отменили в пути").assertIsDisplayed()
    }

    // ── Оценка водителя после отмены в пути (решение Александра 24.10.2026) ──

    @Test fun `оценка водителя на экране помощи — звёзды, отправка, «Твоя оценка»`() {
        canRate = true
        openTrip(hint = knownTerminalTripHint(42, "cancelled", "passenger", inTransit = true))
        waitForText("Оценить водителя")
        compose.onNodeWithText("Как ехалось до отмены? Оценка поможет другим выбрать водителя.").performScrollTo().assertIsDisplayed()
        // Помощь — выше звёзд: SOS и «Застрял на трассе» никуда не делись.
        compose.onNodeWithText("SOS — нужна помощь").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("4 из 5").performScrollTo().performClick()
        waitForText("Спасибо! Оценка учтена.")
        assertEquals(1, rated.size)
        assertEquals(4, JSONObject(rated.single()).getInt("stars"))
        compose.onNodeWithText("Твоя оценка: 4 из 5").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText("Оценить водителя").assertCountEquals(0)
        assertEquals(0, tripEndCalls)
    }

    @Test fun `оценить нельзя — блока звёзд нет`() {
        canRate = false
        openTrip(hint = knownTerminalTripHint(42, "cancelled", "passenger", inTransit = true))
        waitForText("М555ОР102")
        repeat(10) { settle() }
        compose.onAllNodesWithText("Оценить водителя").assertCountEquals(0)
        compose.onAllNodesWithText("Твоя оценка", substring = true).assertCountEquals(0)
    }

    @Test fun `уже оценил — «Твоя оценка», без звёзд`() {
        canRate = true; myStars = 3
        openTrip(hint = knownTerminalTripHint(42, "cancelled", "passenger", inTransit = true))
        waitForText("Твоя оценка: 3 из 5")
        compose.onAllNodesWithText("Оценить водителя").assertCountEquals(0)
        compose.onAllNodesWithText("Спасибо! Оценка учтена.").assertCountEquals(0)
    }

    @Test fun `сервер отказал — текст сервера, звёзды остаются`() {
        canRate = true; rateRefusal = "Эту поездку оценить уже нельзя"
        openTrip(hint = knownTerminalTripHint(42, "cancelled", "passenger", inTransit = true))
        waitForText("Оценить водителя")
        compose.onNodeWithContentDescription("2 из 5").performScrollTo().performClick()
        waitFor("отказ не показан") { org.robolectric.shadows.ShadowToast.getTextOfLatestToast() == "Эту поездку оценить уже нельзя" }
        compose.onNodeWithText("Оценить водителя").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText("Твоя оценка", substring = true).assertCountEquals(0)
    }

    @Test fun `машина известна из паспорта — детали брони всё равно дочитаны ради оценки`() {
        canRate = true
        savePass()
        openTrip()
        waitForText("Поездку отменили в пути")
        waitForText("Оценить водителя")
        assertTrue(requests.contains("GET /bookings/42/details"))
    }

    @Test fun cancelledDetailsWithoutVehicleStopShowingTheCachedPlate() {
        canRate = true
        val pass = preparePassThroughHttp()
        savePreparedPass(pass)
        val cancelledRole = runBlocking { ApiClient.getTripState(42).getOrThrow() }
        assertEquals("passenger", cancelledRole.role)
        assertEquals("cancelled", cancelledRole.status)
        assertTrue(OfflineTripSnapshots.terminal(42)?.inTransit == true)
        InTransitCancels.record(42, ApiClient.queueSessionGeneration(), fixtureCar(pass.driverCar, pass.driverPlate), pass.driverName)
        detailsBody = JSONObject(detailsJson())
            .put("driver_car", "")
            .put("driver_car_color", "")
            .put("driver_plate", "")
            .toString()
        val response = CountDownLatch(1)
        detailsGate = response
        leaveOnSos = true
        openTrip()
        waitForText("Поездку отменили в пути")
        waitForText(pass.driverPlate)
        assertEquals(1L, detailsServed.count)
        response.countDown()
        waitForText("Оценить водителя")  // Состояние получено из нового ответа деталей отменённой брони.
        compose.onAllNodesWithText(pass.driverPlate).assertCountEquals(0)

        compose.onNodeWithText("SOS — нужна помощь").performScrollTo().performClick()
        waitFor("не ушли на SOS") { !mounted.value }
        offline = true
        compose.runOnIdle { mounted.value = true }
        waitForText("Поездку отменили в пути")
        compose.onAllNodesWithText(pass.driverPlate).assertCountEquals(0)
    }

    @Test fun terminalDetailsOverrideTheOldPassportAndProcessMemory() {
        val owner = ApiClient.queueSessionGeneration()
        val details = parseBookingDetailsDto(JSONObject(detailsJson()), SystemClock.elapsedRealtime())
        val previous = inTransitCarOf(details)
        val pass = TripPass.fromJson(JSONObject().put("booking_id", 42)
            .put("driver_car", previous.car).put("driver_plate", previous.plate))
        InTransitCancels.record(42, owner, previous, details.driverName)

        val state = CancelledInTransitState(false)
        InTransitCancels.restoreInto(42, owner, state)
        assertEquals(previous, state.car)
        state.accept(details.copy(driverCar = "", driverCarColor = "", driverPlate = ""))
        state.keep(pass)
        state.accept(details.copy(status = "confirmed"))
        InTransitCancels.record(42, owner, state.car, state.driverName)

        val reopened = CancelledInTransitState(false)
        InTransitCancels.restoreInto(42, owner, reopened)
        assertTrue(reopened.keepsScreen("passenger"))
        assertEquals(InTransitCar("", ""), reopened.car)
    }

    @Test fun `оценка по-башкирски`() {
        canRate = true
        openTrip(AppLanguage.Ba, knownTerminalTripHint(42, "cancelled", "passenger", inTransit = true))
        waitForText("Йөрөтөүсене баһалау")
        compose.onNodeWithText("Кире алынғансы нисек барҙың? Баһаң башҡаларға йөрөтөүсе һайларға ярҙам итер.")
            .performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("5-тән 5").performScrollTo().performClick()
        waitForText("Рәхмәт! Баһа иҫәпкә алынды.")
        compose.onNodeWithText("Һинең баһаң: 5-тән 5").performScrollTo().assertIsDisplayed()
    }

    @Test fun `оценка из истории — «Детали поездки» отменённой в пути брони`() {
        canRate = true
        openBooking()
        waitForText("Поездку отменили в пути")
        waitForText("Оценить водителя")
        compose.onNodeWithContentDescription("5 из 5").performScrollTo().performClick()
        waitForText("Твоя оценка: 5 из 5")
        assertEquals(1, rated.size)
    }

    @Test fun `разбор деталей — оценка из ответа, старый сервер даёт false и 0`() {
        canRate = true; myStars = 4
        val d = parseBookingDetailsDto(JSONObject(detailsJson()))
        assertTrue(d.canRate)
        assertEquals(4, d.myStars)
        val old = parseBookingDetailsDto(JSONObject("""{"booking_id":42,"status":"cancelled"}"""))
        assertFalse(old.canRate)
        assertEquals(0, old.myStars)
        // Детали живой поездки «можно ли оценить» не решают: оценка — только по деталям отменённой брони.
        val state = CancelledInTransitState(true)
        state.accept(d.copy(status = "onboard", canRate = true))
        assertNull(state.canRate)
        state.accept(d)
        assertEquals(true, state.canRate)
        assertEquals(4, state.myStars)
    }

    @Test fun `детали отменённой брони ещё грузятся — загрузка, а не «Найти другую поездку»`() {
        val gate = CountDownLatch(1)
        detailsGate = gate
        openBooking()
        waitFor("детали не запрошены") { requests.contains("GET /bookings/42/details") }
        repeat(5) { settle() }
        compose.onNodeWithTag("cancelledBookingLoading").assertIsDisplayed()
        compose.onAllNodesWithText("Найти другую поездку").assertCountEquals(0)
        gate.countDown()
        waitForText("Поездку отменили в пути")
        compose.onAllNodesWithText("Найти другую поездку").assertCountEquals(0)
    }
}
