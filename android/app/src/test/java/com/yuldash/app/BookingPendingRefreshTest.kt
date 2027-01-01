package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.TripPassAuthorityFixture
import com.yuldash.app.data.MemoryDiskPreferences
import com.yuldash.app.data.TripPassStore
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.withTimeout
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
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
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Приёмка 18.10.2026, находка 2: пассажир ждёт на экране «Детали поездки», водитель подтверждает —
 * а экран так и пишет «Ждём ответа водителя», пока не придёт пуш (пуши на телефоне ещё не проверены).
 * Пока бронь ждёт, экран сам тихо перечитывает детали.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class BookingPendingRefreshTest {
    @get:Rule val compose = createComposeRule()
    private val context = ApplicationProvider.getApplicationContext<Context>()
    private val mounted = mutableStateOf(false)
    private val owner = object : LifecycleOwner {
        val registry = LifecycleRegistry(this)
        override val lifecycle: Lifecycle get() = registry
    }
    private lateinit var server: MockWebServer
    private val requests = CopyOnWriteArrayList<String>()
    private val authenticationRequests = CopyOnWriteArrayList<String>()
    private val tokenA = TripPassAuthorityFixture.jwt(7)
    @Volatile private var serverStatus = "pending"
    @Volatile private var withComposition = false
    @Volatile private var detailsDenied = false
    @Volatile private var customPickup = false
    @Volatile private var pickupPaused = false
    private val phone = "+7 900 111-22-33"
    private val statuses = CopyOnWriteArrayList<String>()   // что экран сообщил наверх (YuldashApp.selectedBookingStatus)

    private fun awaitApiBackgroundCompletion()=runBlocking {
        // Observe only the test-owned API coroutine job, never auth/key fields.
        val scope=ApiClient::class.java.getDeclaredField("bg").apply {isAccessible=true}.get(ApiClient) as CoroutineScope
        val parent=requireNotNull(scope.coroutineContext[Job])
        try {
            withTimeout(10_000) {
                while(true) {
                    val children=parent.children.toList()
                    if(children.isEmpty()) break
                    children.forEach {it.join()}
                }
            }
        } catch(failure:TimeoutCancellationException) {
            throw AssertionError("Fixture API jobs still running; local origin/server retained. Abort this isolated run.",failure)
        }
    }
    private fun awaitSnapshotCleanup() = runBlocking {
        withTimeout(5_000) {
            while (!OfflineTripSnapshots.ensureResetCommitted()) delay(10)
        }
    }

    private fun startAuthenticatedFixture() {
        ApiClient.init(context)
        ApiClient.logout()
        awaitSnapshotCleanup()
        ApiClient.saveToken(tokenA)
        val actual = requireNotNull(OfflineTripSnapshots.currentOwner())
        assertEquals(7, actual.userId)
        assertEquals(ApiClient.queueSessionGeneration(), actual.generation)
        assertTrue(OfflineTripSnapshots.cacheEnabled(actual))
    }

    @Before fun setup() {
        awaitApiBackgroundCompletion();awaitSnapshotCleanup()
        ApiClient.resetForTest()
        owner.registry.currentState = Lifecycle.State.RESUMED
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    if (request.path in setOf("/auth/logout", "/push/unregister")) {
                        authenticationRequests.add(request.method + " " + request.path)
                        return MockResponse().setHeader("Content-Type", "application/json").setBody("{}")
                    }
                    requests.add("${request.method} ${request.path}")
                    if (request.getHeader("Authorization") != "Bearer " + tokenA)
                        return MockResponse().setResponseCode(403).setBody("{}")
                    val body = when (request.path) {
                        "/bookings/42/details" -> {
                            if (detailsDenied) return MockResponse().setResponseCode(403).setBody("{}")
                            details()
                        }
                        "/bookings/42/boarding-code" -> """{"code":"4821"}"""
                        else -> return MockResponse().setResponseCode(404).setBody("{}")
                    }
                    return MockResponse().setHeader("Content-Type", "application/json").setBody(body)
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 1000
        startAuthenticatedFixture()
        TripPassStore.initStores(MemoryDiskPreferences(), MemoryDiskPreferences())
        assertFalse("Login itself must not invent a live trip", OfflineTripSnapshots.allowsLive(42))
        assertNull(OfflineTripSnapshots.privatePass(42))
    }

    @After fun cleanup() {
        if (!::server.isInitialized) { awaitApiBackgroundCompletion(); awaitSnapshotCleanup(); return }
        compose.runOnIdle { mounted.value = false }
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        owner.registry.currentState = Lifecycle.State.DESTROYED
        ApiClient.logout()
        awaitApiBackgroundCompletion()
        awaitSnapshotCleanup()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        TripPassStore.initStores(MemoryDiskPreferences(), null)
        server.shutdown()
    }

    private fun details(): String {
        val open = serverStatus == "confirmed"
        return JSONObject().put("booking_id", 42).put("ride_id", 17).put("role", "passenger")
            .put("status", serverStatus).put("contact_unlocked", open)
            .put("from_city", "Город А").put("to_city", "Город Б").put("depart_at", "2031-02-03T09:00:00")
            .put("driver_name", "Айдар").put("driver_car", "Lada Vesta").put("price", 700)
            .put("seats", if (withComposition) 2 else 1)
            .apply { if (withComposition) put("traveler_count", 1).put("baggage_seats", 1) }
            .apply {
                if (customPickup) {
                    put("ride_has_stops", true).put("pickup_stop", "Ургаза").put("dropoff_stop", "Бурибай")
                    if (pickupPaused) put("paused_points", org.json.JSONArray(listOf("pickup")))
                    else put("meet_lat", 52.1).put("meet_lng", 58.2).put("meet_landmark_ru", "Тестовые ворота")
                }
            }
            .put("driver_phone", if (open) phone else "").put("pickup", if (open) "Остановка «Школа»" else "")
            .toString()
    }

    private fun render(status: String) {
        mounted.value = true
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru, LocalLifecycleOwner provides owner) {
                BookingScreen(
                    ride = Ride(id = "17", from = "Город А", to = "Город Б", time = "завтра, 09:00",
                        driver = "Айдар", car = "Lada Vesta", price = 700, seats = 1,
                        rating = 4.9, verified = true, boosted = false),
                    bookingId = 42, ads = emptyList(), adStats = emptyMap(), onBack = {},
                    onMessage = {}, onAdImpression = {}, onAdClick = {}, bookingStatus = status,
                    onBookingStatusChange = { statuses += it },
                    onConfirmRide = { _, _, _, _, _, _, _, _ -> },
                )
            }
        }
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            requests.contains("GET /bookings/42/details") &&
                compose.onAllNodesWithText("Обновляем подтверждение поездки").fetchSemanticsNodes().isEmpty()
        }
    }

    private fun detailsCalls() = requests.count { it == "GET /bookings/42/details" }

    @Test fun waitingPassengerSeesConfirmationWithoutPush() {
        render("pending")
        compose.onNodeWithText("Ждём ответа водителя").assertIsDisplayed()
        compose.onAllNodesWithText(phone).assertCountEquals(0)

        serverStatus = "confirmed"   // водитель нажал «Подтвердить», пуш до телефона не дошёл
        pump(15_000)
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            statuses.lastOrNull() == "confirmed" && TripPassStore.load(context, 42)?.driverPhone == phone
        }
        compose.onNode(hasScrollAction()).performScrollToNode(hasText(phone))
        compose.onNodeWithText(phone).assertIsDisplayed()
        compose.onAllNodesWithText("Ждём ответа водителя").assertCountEquals(0)
        compose.onNodeWithText("Открыть поездку").assertIsDisplayed()
        assertEquals("Наверх уходит свежий статус — по нему открывается «Моя поездка»", "confirmed", statuses.last())
        // Подтвердили — паспорт для трассы без связи пишется, как при обычном открытии.
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            TripPassStore.load(context, 42)?.driverPhone == phone
        }
        // Подтвердили — больше не опрашиваем.
        val after = detailsCalls()
        pump(40_000)
        assertEquals(after, detailsCalls())
    }

    @Test fun pendingCompositionIsVisibleWithoutPrivatePermissionAndDisappearsOnDenial() {
        withComposition = true
        owner.registry.currentState = Lifecycle.State.CREATED
        render("pending")
        compose.waitUntil(15_000) { statuses.lastOrNull() == "pending" }

        val details = requireNotNull(OfflineTripSnapshots.projection(42)).details
        assertTrue(OfflineTripSnapshots.freshDetails(details))
        assertFalse(OfflineTripSnapshots.currentAcceptedDetails(details))
        assertTrue(OfflineTripSnapshots.currentPendingPassengerDetails(details))
        assertFalse(OfflineTripSnapshots.privateDetails(details))
        assertFalse(OfflineTripSnapshots.allowsLive(42))
        compose.onNode(hasScrollAction()).performScrollToNode(hasText("Места для багажа · 1"))
        compose.onNodeWithText("Пассажиры · 1").assertIsDisplayed()
        compose.onNodeWithText("Места для багажа · 1").assertIsDisplayed()

        OfflineTripSnapshots.gate.invalidate(requireNotNull(OfflineTripSnapshots.gate.ticket()), 42)
        assertTrue(OfflineTripSnapshots.freshDetails(details))
        assertFalse(OfflineTripSnapshots.currentPendingPassengerDetails(details))
        detailsDenied = true
        val denial = runBlocking { ApiClient.getBookingDetails(42).exceptionOrNull() }
        assertEquals(403, (denial as? ApiException)?.status)
        assertFalse(OfflineTripSnapshots.freshDetails(details))
        assertNull(OfflineTripSnapshots.projection(42))
        compose.waitUntil(15_000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodesWithText("Места для багажа · 1").fetchSemanticsNodes().isEmpty()
        }
        compose.onAllNodesWithText("Пассажиры · 1").assertCountEquals(0)
    }

    @Test fun confirmedBookingIsNotPolled() {
        serverStatus = "confirmed"
        render("confirmed")
        pump(40_000)
        assertEquals(1, detailsCalls())
    }

    @Test fun confirmedBookingWithMeetingRefreshesPauseWithoutReopening() {
        serverStatus = "confirmed"
        customPickup = true
        render("confirmed")
        compose.waitUntil(15000) { TripPassStore.load(context, 42)?.boardingCode == "4821" }
        val before = detailsCalls()
        pump(15_000)
        assertTrue(detailsCalls() > before)
        assertEquals("4821", TripPassStore.load(context, 42)?.boardingCode)

        pickupPaused = true
        pump(15_000)
        compose.waitUntil(15000) { TripPassStore.load(context, 42)?.pausedMeetingPoints == setOf("pickup") }
        val notice = "Посадка · Заезд приостановлен. Уточни место в чате."
        compose.onNode(hasScrollAction()).performScrollToNode(hasText(notice))
        compose.onNodeWithText(notice).assertIsDisplayed()
        compose.onAllNodesWithText("Посадка: Ургаза").assertCountEquals(0)
        assertEquals("Ургаза", TripPassStore.load(context, 42)?.pickupStop)
        assertEquals(700, TripPassStore.load(context, 42)?.price)
    }

    @Test fun waitingBookingIsNotPolledInBackgroundAndResumesWhenVisible() {
        render("pending")
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.CREATED }
        val before = detailsCalls()
        serverStatus = "confirmed"
        pump(40_000)
        assertEquals("Свёрнутый экран не опрашивает сервер", before, detailsCalls())
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.RESUMED }
        pump(15_000)
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            statuses.lastOrNull() == "confirmed"
        }
    }

    @Test fun waitingBookingDoesNotPollAfterSessionChanges() {
        render("pending")
        compose.runOnIdle { ApiClient.saveToken("local-account-B") }
        val before = detailsCalls()
        serverStatus = "confirmed"
        pump(40_000)
        assertEquals("Старая бронь не запрашивается под новым входом", before, detailsCalls())
        assertFalse(statuses.contains("confirmed"))
    }

    // У Compose и Android разные часы: delay в repeatOnLifecycle требует продвижения обоих.
    private fun pump(millis: Long) {
        repeat((millis / 100).toInt()) {
            compose.mainClock.advanceTimeBy(100)
            Shadows.shadowOf(Looper.getMainLooper()).idleFor(java.time.Duration.ofMillis(100))
            Thread.sleep(5)
        }
        compose.waitForIdle()
    }
}
