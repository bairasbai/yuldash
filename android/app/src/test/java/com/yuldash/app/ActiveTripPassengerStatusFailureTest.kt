package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.BookingCommandApi
import com.yuldash.app.data.PassengerTripStage
import com.yuldash.app.data.PassengerTripStatusApi
import kotlinx.coroutines.runBlocking
import com.yuldash.app.data.MemoryDiskPreferences
import com.yuldash.app.data.Outbox
import com.yuldash.app.data.TripPassStore
import com.yuldash.app.data.TripPassAuthorityFixture
import com.yuldash.app.data.OfflineTripSnapshots
import okhttp3.mockwebserver.*
import org.json.JSONObject
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.net.InetAddress
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.TimeUnit

/**
 * DESIGN062: actual passenger CTA and controlled HTTP, not the legacy status component.
 * С 17.10.2026 посадку отмечает водитель: до неё у пассажира главной кнопки нет («Водитель отметит
 * посадку»), а первая его собственная отметка — «Доехал» после «в пути».
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ActiveTripPassengerStatusFailureTest {
    @get:Rule val compose = createComposeRule()
    private val context = ApplicationProvider.getApplicationContext<Context>()
    private val mounted = mutableStateOf(false)
    private val posted = CopyOnWriteArrayList<String>()
    private val keys = CopyOnWriteArrayList<String>()
    private val checked = CopyOnWriteArrayList<String>()
    private val requests = CopyOnWriteArrayList<String>()
    private lateinit var server: MockWebServer
    @Volatile private var responseCode = 200
    @Volatile private var bookingStatus = "onboard"
    @Volatile private var tripRole = "passenger"
    @Volatile private var cancelledInTransit = false
    @Volatile private var receiptShowsCancellation = false
    @Volatile private var cancellationRoleReads = 0
    @Volatile private var profileDelayMs = 0L
    @Volatile private var unavailableTripReads = emptySet<String>()

    @Before fun setup() {
        ApiClient.resetForTest()
        BookingCommandApi.init(MemoryDiskPreferences())
        TripPassStore.initStores(MemoryDiskPreferences(), null)
        Outbox.initStores(MemoryDiskPreferences(), null)
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = request.path
                    requests += "${request.method} ${request.requestUrl?.encodedPath}"
                    if (path != null && path in unavailableTripReads) return MockResponse().setResponseCode(503)
                    if (path == "/bookings/42/commands/v1/trip-status") {
                        keys += requireNotNull(request.getHeader("Idempotency-Key"))
                        posted += request.body.readUtf8()
                        return MockResponse().setResponseCode(responseCode).setBody(
                            if (responseCode == 200) """{"id":42,"ride_id":17,"passenger_id":7,"status":"onboard"}""" else """{"detail":{"ru":"Переход отклонён","ba":"Күсеү кире ҡағылды"}}"""
                        )
                    }
                    val body = when (path) {
                        "/me" -> """{"id":7,"created_at":"2026-01-01T00:00:00Z"}"""
                        "/command-intents/${keys.lastOrNull()}" -> {
                            checked += requireNotNull(path)
                            if (receiptShowsCancellation) {
                                bookingStatus = "cancelled"
                                cancelledInTransit = true
                                """{"state":"applied","scope":"booking.trip_status","ref_id":42,"ref_kind":"booking","current":{"id":42,"ride_id":17,"passenger_id":7,"status":"cancelled"},"result_code":null}"""
                            } else {
                                """{"state":"rejected","scope":"booking.trip_status","ref_id":null,"ref_kind":null,"current":null,"result_code":"boarding_undo_open"}"""
                            }
                        }
                        "/bookings/42/role" -> {
                            if (receiptShowsCancellation && bookingStatus == "cancelled" && ++cancellationRoleReads > 1) {
                                return MockResponse().setResponseCode(503)
                            }
                            JSONObject().put("role", tripRole).put("status", bookingStatus).put("driver_phase", "departed")
                                .put("cancelled_in_transit", cancelledInTransit)
                                .put("onboard_at", if (bookingStatus == "onboard") "2031-02-03T09:00:00.123456Z" else JSONObject.NULL).toString()
                        }
                        "/bookings/42/messages" -> """{"items":[]}"""
                        "/bookings/42/boarding-code" -> """{"code":"1234"}"""
                        "/bookings/42/details" -> JSONObject().put("booking_id", 42).put("ride_id", 17).put("role", "passenger").put("status", bookingStatus)
                            .put("cancelled_in_transit", cancelledInTransit)
                            .put("onboard_at", if (bookingStatus == "onboard") "2031-02-03T09:00:00.123456Z" else JSONObject.NULL).toString()
                        else -> return MockResponse().setResponseCode(404).setBody("{}")
                    }
                    return MockResponse().setBody(body).setHeader("Content-Type", "application/json").apply {
                        if (path == "/me") setHeadersDelay(profileDelayMs, TimeUnit.MILLISECONDS)
                    }
                }
            }
            // GET /me uses a single connection attempt. Match the fixture's bind address on every worker.
            start(InetAddress.getByAddress(byteArrayOf(127, 0, 0, 1)), 0)
        }
        TripPassAuthorityFixture.installSession("http://127.0.0.1:${server.port}")
        // Keep the fixture's account-read budget separate from the Compose wait.
        ApiClient.testTimeoutMs = 5_000
    }

    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        TripPassStore.initStores(MemoryDiskPreferences(), null)
        Outbox.initStores(MemoryDiskPreferences(), null)
        server.shutdown()
    }

    private fun open(ready: String = "Доехал", expectedStatus: String = "onboard") {
        runBlocking {
            BookingCommandApi.commandOwner(ApiClient.queueSessionGeneration()).getOrThrow()
            profileDelayMs = 0L
            // The guarded destination obtains role and details before mounting ActiveTripScreen.
            val role = readBookingNavigation(42).live.getOrThrow()
            assertEquals("passenger", role.role)
            assertEquals(expectedStatus, role.status)
            assertEquals(expectedStatus, ApiClient.getBookingDetails(42).getOrThrow().status)
            assertTrue(OfflineTripSnapshots.allowsLive(42))
        }
        mountTrip()
        try {
            waitFor(ready)
        } catch (failure: ComposeTimeoutException) {
            val live = OfflineTripSnapshots.allowsLive(42)
            val savedStatusReadFailed = runCatching {
                compose.onAllNodesWithText("Не удалось прочитать сохранённые отметки.")
                    .fetchSemanticsNodes().isNotEmpty()
            }.getOrNull()
            throw AssertionError("Missing '$ready' on trip opening (live=$live, statusReadFailed=$savedStatusReadFailed, " +
                "requests=${requests.takeLast(16)})", failure)
        }
        compose.onNodeWithText(ready).assertIsDisplayed()
    }

    private fun mountTrip() {
        mounted.value = true
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                ActiveTripScreen(ride = null, contacts = emptyList(), bookingId = 42,
                    onBack = {}, onTripEnd = {}, onSos = {})
            }
        }
    }

    private fun settle() {
        Snapshot.sendApplyNotifications()
        Shadows.shadowOf(Looper.getMainLooper()).idle()
    }

    private fun waitFor(text: String, expectedPosts: Int? = null) {
        compose.waitUntil(15000) {
            settle()
            compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty() && (expectedPosts == null || posted.size == expectedPosts)
        }
    }

    @Test fun conflictingArrivalAllowsANewAttemptAfterDefinitiveRejection() {
        responseCode = 409
        open()
        compose.onNodeWithText("Доехал").performClick()
        waitFor("Переход отклонён", expectedPosts = 1)
        assertEquals(0, Outbox.count(context, 42))
        val availableArrival = hasText("Доехал") and hasClickAction() and isEnabled()
        compose.waitUntil(15000) {
            settle()
            compose.onAllNodes(availableArrival).fetchSemanticsNodes().isNotEmpty()
        }
        responseCode = 200
        compose.onNode(availableArrival).performClick()
        waitFor("Отметка сохранена.", expectedPosts = 2)
        assertEquals(2, keys.distinct().size)
        posted.forEach { assertEquals("arrived", JSONObject(it).getString("status")) }
    }

    @Test fun openingWithLiveAuthorityCanRetryMissingTripDetails() {
        runBlocking {
            BookingCommandApi.commandOwner(ApiClient.queueSessionGeneration()).getOrThrow()
            assertEquals("onboard", readBookingNavigation(42).live.getOrThrow().status)
            assertTrue(OfflineTripSnapshots.allowsLive(42))
        }
        val rolePath = "/bookings/42/role"
        val detailsPath = "/bookings/42/details"
        unavailableTripReads = setOf(rolePath, detailsPath)
        mountTrip()
        waitFor("Повторить загрузку данных", expectedPosts = 0)
        compose.onNodeWithText("Доехал").assertDoesNotExist()
        assertTrue(OfflineTripSnapshots.allowsLive(42))

        unavailableTripReads = setOf(rolePath)
        compose.onNodeWithText("Повторить загрузку данных").assertIsEnabled().performClick()
        waitFor("Доехал", expectedPosts = 0)
        compose.onNodeWithText("Доехал").assertIsDisplayed()
    }

    @Test fun forbiddenArrivalRevokesLiveAndRejectsRetainedRetry() {
        responseCode = 403
        open()
        val retainedArrival = requireNotNull(compose.onNodeWithText("Доехал").fetchSemanticsNode()
            .config[SemanticsActions.OnClick].action)
        compose.onNodeWithText("Доехал").performClick()
        compose.waitUntil(15000) {
            settle()
            posted.size == 1 &&
                !OfflineTripSnapshots.allowsLive(42) &&
                compose.onAllNodesWithText("Доехал").fetchSemanticsNodes().isEmpty()
        }
        compose.onAllNodesWithText("Доехал").assertCountEquals(0)
        compose.onAllNodesWithText("Поездка завершена").assertCountEquals(0)
        assertNull(currentTripPrivateDetails(42))
        assertNull(OfflineTripSnapshots.privatePass(42))
        assertNull(TripPassStore.load(context, 42))
        assertEquals(0, Outbox.count(context, 42))
        responseCode = 200
        compose.runOnIdle { retainedArrival() }
        repeat(20) { settle(); Thread.sleep(50) }
        assertFalse(OfflineTripSnapshots.allowsLive(42))
        assertNull(OfflineTripSnapshots.privatePass(42))
        assertNull(TripPassStore.load(context, 42))
        assertEquals("Отозванная кнопка не отправляет второй POST", 1, posted.size)
        assertEquals("arrived", JSONObject(posted.single()).getString("status"))
        assertEquals(0, Outbox.count(context, 42))
    }
    @Test fun serverOutageOffersSameKeyManualRetry() {
        profileDelayMs = 1500
        responseCode = 503
        open()
        compose.onNodeWithText("Доехал").performClick()
        waitFor("Повторить отправку", expectedPosts = 1)
        compose.onAllNodesWithText("Доехал").assertCountEquals(0)
        responseCode = 200
        compose.onNodeWithText("Повторить отправку").assertIsEnabled().performClick()
        waitFor("Отметка сохранена.", expectedPosts = 2)
        assertEquals(1, keys.distinct().size)
        assertEquals(1, posted.distinct().size)
    }

    @Test fun appliedArrivalReceiptAfterCancellationOpensHelpWithoutAnotherPost() {
        responseCode = 503
        open()
        compose.onNodeWithText("Доехал").performClick()
        waitFor("Проверить результат", expectedPosts = 1)
        receiptShowsCancellation = true
        compose.onNodeWithText("Проверить результат").performClick()

        waitFor("SOS — нужна помощь", expectedPosts = 1)
        assertTrue(OfflineTripSnapshots.terminal(42)?.inTransit == true)
        assertFalse(OfflineTripSnapshots.allowsLive(42))
        assertEquals(listOf("/command-intents/${keys.single()}"), checked.toList())
        assertEquals(listOf("arrived"), posted.map { JSONObject(it).getString("status") })
    }

    @Test fun acceptedArrivalAdvancesThePassengerAction() {
        open()
        compose.onNodeWithText("Доехал").performClick()
        waitFor("Отметка сохранена.", expectedPosts = 1)
        assertEquals(1, posted.size)
        assertEquals("arrived", org.json.JSONObject(posted.single()).getString("status"))
    }

    @Test fun reopenedOrdinaryCancellationLetsPassengerCheckTheSavedRequest() = checkAfterCancellation(false)

    @Test fun reopenedInTransitCancellationKeepsHelpAndPendingRecovery() = checkAfterCancellation(true)

    @Test fun freshDriverRoleRevokesPassengerActionsOnCancelledDetails() =
        checkAfterCancellation(false, replaceRole = true)

    private fun checkAfterCancellation(inTransit: Boolean, replaceRole: Boolean = false) {
        responseCode = 503
        runBlocking {
            assertTrue(PassengerTripStatusApi.submit(42, PassengerTripStage.Done, ApiClient.queueSessionGeneration()).isFailure)
        }
        cancelledInTransit = inTransit
        bookingStatus = "cancelled"
        mounted.value = true
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                BookingScreen(ride = bookingLinkStubRide(42).copy(id = "17"), bookingId = 42, bookingStatus = "cancelled",
                    ads = emptyList(), adStats = emptyMap(), onBack = {}, onMessage = {},
                    onAdImpression = {}, onAdClick = {}, onConfirmRide = { _, _, _, _, _, _, _, _ -> })
            }
        }
        if (inTransit) waitFor("SOS — нужна помощь")
        val scroll = SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.VerticalScrollAxisRange)
        compose.waitUntil(15_000) {
            settle()
            runCatching {
                if (inTransit) compose.onNodeWithText("Проверить результат").performScrollTo()
                else compose.onNode(scroll).performScrollToNode(hasText("Проверить результат"))
                true
            }.getOrDefault(false)
        }
        val action = compose.onNodeWithText("Проверить результат").assertIsEnabled()
        if (replaceRole) {
            val previousClick = requireNotNull(action.fetchSemanticsNode().config[SemanticsActions.OnClick].action)
            tripRole = "driver"
            runBlocking { assertEquals("driver", ApiClient.getTripState(42).getOrThrow().role) }
            compose.waitUntil(15_000) {
                settle()
                compose.onAllNodesWithText("Проверить результат").fetchSemanticsNodes().isEmpty()
            }
            compose.runOnIdle { previousClick() }
            compose.waitForIdle()
            assertTrue(checked.isEmpty())
            assertEquals(1, posted.size)
            return
        }
        action.performClick()
        compose.waitUntil(15_000) {
            settle()
            checked.size == 1 && compose.onAllNodesWithText("Проверить результат").fetchSemanticsNodes().isEmpty()
        }
        assertEquals(listOf("/command-intents/${keys.single()}"), checked.toList())
        assertEquals(listOf("done"), posted.map { JSONObject(it).getString("status") })
    }

    /** Посадку отмечает водитель: подтверждённому пассажиру нажимать нечего — и на сервер ничего не уходит. */
    @Test fun confirmedPassengerWaitsForTheDriverAndPostsNothing() {
        bookingStatus = "confirmed"
        open(ready = "Водитель отметит посадку", expectedStatus = "confirmed")
        compose.onAllNodesWithText("Я сел").assertCountEquals(0)
        compose.onAllNodesWithText("Доехал").assertCountEquals(0)
        repeat(20) { settle(); Thread.sleep(50) }
        assertEquals(emptyList<String>(), posted.toList())
    }
}
