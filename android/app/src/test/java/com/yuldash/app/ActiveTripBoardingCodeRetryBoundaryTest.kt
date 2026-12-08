package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.*
import com.yuldash.app.ui.theme.YuldashTheme
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.*
import org.json.JSONObject
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/** Actual error -> held code retry, with owner/terminal/disposal boundaries. No live backend. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ActiveTripBoardingCodeRetryBoundaryTest {
    @get:Rule val compose = createComposeRule()
    private val context = ApplicationProvider.getApplicationContext<Context>()
    private val mounted = mutableStateOf(false)
    private val owner = object : LifecycleOwner {
        val registry = LifecycleRegistry(this)
        override val lifecycle: Lifecycle get() = registry
    }
    private var plain = MemoryDiskPreferences()
    private var secure = MemoryDiskPreferences()
    private lateinit var cryptoFixture: com.yuldash.app.data.JvmAndroidKeyStoreFixture
    private lateinit var clockFixture: com.yuldash.app.data.OfflinePassportFixture03
    @Volatile private var preparingPass: TripPass? = null
    private val preparationRequests = CopyOnWriteArrayList<String>()
    private val tokenA = TripPassAuthorityFixture.jwt(7)
    private val tokenB = TripPassAuthorityFixture.jwt(8)
    private val requests = CopyOnWriteArrayList<Pair<String, String?>>()
    private val trace = CopyOnWriteArrayList<String>()
    private val codeCalls = AtomicInteger()
    private val held = CountDownLatch(1)
    private val release = CountDownLatch(1)
    private val returned = CountDownLatch(1)
    private lateinit var server: MockWebServer
    @Volatile private var tripStatus = "confirmed"
    @Volatile private var disconnectRole = false
    @Volatile private var lateStatus = 200
    @Volatile private var allowAutomaticCodeRecovery = true
    private var ended = 0
    private var backed = 0

    @Before fun prepare() {
        cryptoFixture = com.yuldash.app.data.JvmAndroidKeyStoreFixture.install()
        clockFixture = com.yuldash.app.data.OfflinePassportFixture03(context).also { it.prepareClock() }
        ApiClient.resetForTest()
        ApiClient.serverUnreachable.value = false
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    preparationResponse(request)?.let { return it }
                    requests += "${request.method} ${request.path}" to request.getHeader("Authorization")
                    if (request.path == "/bookings/42/boarding-code") {
                        val index = codeCalls.incrementAndGet()
                        if (index == 1 || (index > 2 && !allowAutomaticCodeRecovery)) {
                            return MockResponse().setResponseCode(503).setBody("{}")
                        }
                        held.countDown()
                        if (!release.await(30, TimeUnit.SECONDS)) return MockResponse().setResponseCode(503)
                        returned.countDown()
                        return MockResponse().setResponseCode(lateStatus).setBody("""{"code":"5678"}""")
                    }
                    if (request.path == "/bookings/42/role" && disconnectRole) {
                        return MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
                    }
                    val body = when (request.path) {
                        "/bookings/42/messages" -> """{"items":[]}"""
                        "/bookings/42/role" -> """{"role":"passenger","status":"$tripStatus","driver_phase":"departed"}"""
                        "/bookings/42/details" -> """{"booking_id":42,"ride_id":1042,"role":"passenger","status":"confirmed","contact_unlocked":true,"from_city":"Город А","to_city":"Город Б","depart_at":"2031-02-03T09:00:00","price":700,"pay_method":"cash","pay_amount":400}"""
                        "/trips/42/receipt" -> """{"booking_id":42,"ride_id":1042,"role":"passenger","amount":400}"""
                        else -> "{}"
                    }
                    return MockResponse().setBody(body)
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 45000
        ApiClient.testTrace = { trace += it }
        ApiClient.init(context)
        ApiClient.logout()
        awaitSnapshotCleanup()
        ApiClient.saveToken(tokenA)
        TripPassStore.initStores(plain, secure)
        Outbox.initStores(MemoryDiskPreferences(), null)
        preparePositive(pass(42, "1234", "cash", 400))
        assertTrue(TripPassStore.save(context, pass(42, "1234", "cash", 400)))
        preparePositive(pass(99, "other", "sbp", 900))
        assertTrue(TripPassStore.save(context, pass(99, "other", "sbp", 900)))
    }

    @After fun cleanup() {
        release.countDown()
        try {
            compose.runOnIdle {
                mounted.value = false
                if (owner.registry.currentState.isAtLeast(Lifecycle.State.CREATED))
                    owner.registry.currentState = Lifecycle.State.DESTROYED
            }
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            val logoutBearer = ApiClient.currentToken()?.let { "Bearer $it" }
            ApiClient.logout()
            if (logoutBearer != null) waitFor { requests.contains("POST /auth/logout" to logoutBearer) }
            ApiClient.resetForTest()
            ApiClient.testTrace = null
            ApiClient.testTimeoutMs = null
            TripPassStore.initStores(MemoryDiskPreferences(), null)
            Outbox.initStores(MemoryDiskPreferences(), null)
            if (::server.isInitialized) server.shutdown()
        } finally {
            if (::clockFixture.isInitialized) clockFixture.restoreClock()
            if (::cryptoFixture.isInitialized) cryptoFixture.close()
        }
    }

    private fun pass(id: Int, code: String, method: String, amount: Int) = TripPass.fromJson(JSONObject()
        .put("booking_id", id).put("boarding_code", code).put("price", 700)
        .put("from_city", "Город А").put("to_city", "Город Б").put("depart_at", "2031-02-03T09:00:00")
        .put("pay_method", method).put("pay_amount", amount))
    private fun disk(id: Int = 42) = secure.restarted().getString("pass_$id", null)
    // Каждый шаг ожидания — idle главного Looper + доставка снимков (testing.md, правило 5).
    private fun waitFor(condition: () -> Boolean) = compose.waitUntil(15000) {
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        Snapshot.sendApplyNotifications()
        condition()
    }
    private fun observeAfterReleasedResponse() {
        release.countDown()
        assertTrue(returned.await(5, TimeUnit.SECONDS))
        // This is a bounded negative observation after the server response, not a coroutine-join claim.
        val until = System.nanoTime() + TimeUnit.SECONDS.toNanos(2)
        while (System.nanoTime() < until) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            Thread.sleep(10)
        }
        compose.waitForIdle()
    }

    private fun startHeldRetry(language: AppLanguage = AppLanguage.Ru, rapid: Boolean = false) {
        mounted.value = true
        compose.setContent {
            YuldashTheme {
                CompositionLocalProvider(LocalAppLanguage provides language, LocalLifecycleOwner provides owner) {
                    if (mounted.value) ActiveTripScreen(ride = null, contacts = emptyList(), bookingId = 42,
                        onBack = { backed++; mounted.value = false }, onTripEnd = { ended++ }, onSos = {})
                }
            }
        }
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.RESUMED }
        waitFor { trace.any { it.contains("ВЫШЛИ из вызова GET /bookings/42/details успешно") } }
        val ba = language == AppLanguage.Ba
        val error = if (ba) "Кодты йөкләп булманы" else "Не удалось загрузить код"
        // Код посадки — отдельный запрос, не детали брони: его отказ доходит до экрана в своё время (CI PR207).
        waitFor { compose.onAllNodesWithText(error).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(error).performScrollTo().assertIsDisplayed()
        val retry = if (ba) "Кодты яңынан йөкләргә" else "Повторить загрузку кода"
        if (rapid) compose.onNodeWithText(retry).performTouchInput { click(); advanceEventTime(50); click() }
        else compose.onNodeWithText(retry).performClick()
        waitFor { held.count == 0L }
        compose.onNodeWithText(if (ba) "Код йөкләнә" else "Код загружается")
            .performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText(retry).assertCountEquals(0)
        assertEquals("Only the initial refused GET and one held retry", 2, codeCalls.get())
        assertEquals("1234", JSONObject(requireNotNull(disk())).getString("boarding_code"))
    }

    private fun assertNoRepeatedHistoryOrTripPost() {
        assertEquals(2, codeCalls.get())
        assertEquals(1, requests.count { it.first == "GET /bookings/42/messages" })
        assertFalse(requests.any { it.first.startsWith("POST /bookings/") })
    }
    private fun successfulRetry(language: AppLanguage, rapid: Boolean = false, pollWhileHeld: Boolean = false) {
        allowAutomaticCodeRecovery = !pollWhileHeld
        startHeldRetry(language, rapid)
        val sibling = disk(99)
        assertTrue("The initial verified booking includes a complete route",
            OfflineTripSnapshots.projection(42)?.permit?.inputRoute?.valid == true)
        if (pollWhileHeld) runBlocking {
            val polled = ApiClient.getTripState(42).getOrThrow()
            assertEquals("confirmed", polled.status)
            assertEquals("passenger", polled.role)
        }
        release.countDown()
        try {
            waitFor { JSONObject(requireNotNull(disk())).optString("boarding_code") == "5678" }
        } catch (failure: androidx.compose.ui.test.ComposeTimeoutException) {
            val projection = OfflineTripSnapshots.projection(42)
            throw AssertionError("Code retry did not persist. Code reads=" + codeCalls.get() +
                ", details reads=" + requests.count { it.first == "GET /bookings/42/details" } +
                ", fresh code=" + (OfflineTripSnapshots.currentBoardingCode(42) == "5678") +
                ", complete route=" + (projection?.permit?.inputRoute?.valid == true) +
                ", last persistence=" + OfflineTripSnapshots.persistence.value, failure)
        }
        // Диск и экран — разные события: ждём и сам код на экране, а не только запись на диск.
        waitFor { compose.onAllNodesWithText("5678").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("5678").performScrollTo().assertIsDisplayed()
        val saved = JSONObject(requireNotNull(disk()))
        assertEquals("cash", saved.getString("pay_method"))
        assertEquals(400, saved.getInt("pay_amount"))
        assertEquals(sibling, disk(99))
        TripPassStore.initStores(plain.restarted(), secure.restarted())
        assertEquals("5678", TripPassStore.load(context, 42)?.boardingCode)
        assertNoRepeatedHistoryOrTripPost()
    }

    @Test fun heldRetryKeepsOldDiskCodeUntilSuccessRu() = successfulRetry(AppLanguage.Ru)
    @Test fun heldRetryKeepsOldDiskCodeUntilSuccessBa() = successfulRetry(AppLanguage.Ba)
    @Test fun twoRapidPointerTapsProduceOneCodeRetry() = successfulRetry(AppLanguage.Ru, rapid = true)

    @Test fun compatibleRolePollWhileCodeIsPendingStillSavesNewCode() =
        successfulRetry(AppLanguage.Ru, pollWhileHeld = true)

    @Test fun tappedRetryShowsOnlyNewCodeInWarmPassportRu() = retryThenLoseRoleTransport(AppLanguage.Ru)
    @Test fun tappedRetryShowsOnlyNewCodeInWarmPassportBa() = retryThenLoseRoleTransport(AppLanguage.Ba)

    private fun retryThenLoseRoleTransport(language: AppLanguage) {
        startHeldRetry(language)
        val accepted = requireNotNull(OfflineTripSnapshots.projection(42))
        val savedAt = accepted.pass.savedAt
        val detailsPath = "GET /bookings/42/details"
        val rolePath = "GET /bookings/42/role"
        val detailsCount = requests.count { it.first == detailsPath }
        assertTrue(savedAt > 0L)
        // Preparation called the real fixture endpoint; the screen can reuse that accepted DETAILS.
        assertTrue("Setup accepted DETAILS for this booking", preparationRequests.contains(detailsPath))
        assertEquals(42, accepted.details.bookingId)
        assertEquals(1042, accepted.details.rideId)
        assertTrue(OfflineTripSnapshots.privateDetails(accepted.details))
        assertTrue(accepted.permit?.inputRoute?.valid == true)
        release.countDown()
        waitFor { JSONObject(requireNotNull(disk())).optString("boarding_code") == "5678" }
        waitFor { compose.onAllNodesWithText("5678").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("5678").performScrollTo().assertIsDisplayed()
        assertSame(accepted.details, OfflineTripSnapshots.projection(42)?.details)
        assertEquals(savedAt, requireNotNull(TripPassStore.load(context, 42)).savedAt)
        assertEquals(detailsCount, requests.count { it.first == detailsPath })

        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.STARTED }
        disconnectRole = true
        val rolesBefore = requests.count { it.first == rolePath }
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.RESUMED }
        waitFor { requests.count { it.first == rolePath } > rolesBefore }
        val scroll = compose.onNode(SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange))
        val codeRow = "warm-passport-boarding-code"
        waitFor { runCatching { scroll.performScrollToNode(hasTestTag(codeRow)) }.isSuccess }
        fun assertRow(tag: String, label: String, value: String) {
            scroll.performScrollToNode(hasTestTag(tag))
            val within = hasAnyAncestor(hasTestTag(tag))
            compose.onNode(hasText(label) and within, useUnmergedTree = true).assertIsDisplayed()
            compose.onNode(hasText(value) and within, useUnmergedTree = true).assertIsDisplayed()
        }
        val ba = language == AppLanguage.Ba
        val savedLabel = formatDepart(java.time.Instant.ofEpochMilli(savedAt).toString())
        val departLabel = formatDepart(accepted.pass.departAt)
        assertNotEquals(savedLabel, departLabel)
        assertRow("warm-passport-saved-at", if (ba) "Күсермә һаҡланған" else "Снимок сохранён", savedLabel)
        assertRow("warm-passport-departure", if (ba) "Сығыу" else "Выезд", departLabel)
        assertRow(codeRow, if (ba) "Ултырыу коды" else "Код посадки", "5678")
        compose.onAllNodes(hasText("1234") and hasAnyAncestor(hasTestTag(codeRow)),
            useUnmergedTree = true).assertCountEquals(0)
        assertEquals(detailsCount, requests.count { it.first == detailsPath })
        assertNoRepeatedHistoryOrTripPost()
    }

    @Test fun lateSuccessfulRetryCannotReplaceNewAccountSnapshot() = switchAccount(200)
    @Test fun lateRejectedRetryCannotOfferOldScreenAnotherRequestAsNewAccount() = switchAccount(503)
    private fun switchAccount(response: Int) {
        ApiClient.saveToken(tokenA)
        preparePositive(pass(42, "1234", "cash", 400))
        preparePositive(pass(99, "other", "sbp", 900))
        startHeldRetry()
        assertTrue(requests.contains("GET /bookings/42/boarding-code" to "Bearer $tokenA"))
        compose.runOnIdle { ApiClient.logout() }
        awaitSnapshotCleanup()
        compose.runOnIdle { ApiClient.saveToken(tokenB) }
        plain = MemoryDiskPreferences(); secure = MemoryDiskPreferences()
        TripPassStore.initStores(plain, secure)
        preparePositive(pass(42, "B-only", "sbp", 900))
        assertTrue(TripPassStore.save(context, pass(42, "B-only", "sbp", 900)))
        preparePositive(pass(99, "B-other", "cash", 0))
        assertTrue(TripPassStore.save(context, pass(99, "B-other", "cash", 0)))
        val own = disk(); val sibling = disk(99)
        lateStatus = response
        observeAfterReleasedResponse()
        assertEquals(own, disk())
        assertEquals(sibling, disk(99))
        compose.onAllNodesWithText("5678").assertCountEquals(0)
        compose.onAllNodesWithText("Повторить загрузку кода").assertCountEquals(0)
        assertFalse(requests.any { it.first == "GET /bookings/42/boarding-code" && it.second == "Bearer $tokenB" })
        assertNoRepeatedHistoryOrTripPost()
    }

    @Test fun lateRetryAfterRemoteDoneDoesNotRestoreDeletedPassport() = terminal("done")
    @Test fun lateRetryAfterRemoteCancellationDoesNotRestoreDeletedPassport() = terminal("cancelled")
    private fun terminal(value: String) {
        startHeldRetry()
        val sibling = disk(99)
        // Pause/resume the actual lifecycle poll while keeping the independent retry coroutine mounted.
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.STARTED }
        tripStatus = value
        val before = requests.count { it.first == "GET /bookings/42/role" }
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.RESUMED }
        waitFor { requests.count { it.first == "GET /bookings/42/role" } > before && disk() == null &&
            (value != "cancelled" || ended == 1) }
        if (value == "done") compose.onNodeWithText("Поездка завершена").assertIsDisplayed()
        else assertEquals(1, ended)
        observeAfterReleasedResponse()
        assertNull(disk())
        if (value == "cancelled") assertEquals("Late code must not repeat the terminal callback", 1, ended)
        assertEquals(sibling, disk(99))
        TripPassStore.initStores(plain.restarted(), secure.restarted())
        assertNull(TripPassStore.load(context, 42))
        assertEquals("other", TripPassStore.load(context, 99)?.boardingCode)
        compose.onAllNodesWithText("5678").assertCountEquals(0)
        assertNoRepeatedHistoryOrTripPost()
    }

    @Test fun backDisposesHeldRetryWithoutChangingTheDiskSnapshot() {
        startHeldRetry()
        val own = disk(); val sibling = disk(99)
        compose.onNodeWithContentDescription("Назад").performClick()
        assertEquals(1, backed)
        observeAfterReleasedResponse()
        assertEquals(own, disk())
        assertEquals(sibling, disk(99))
        compose.onAllNodesWithText("Моя поездка").assertCountEquals(0)
        assertNoRepeatedHistoryOrTripPost()
    }
    private fun awaitSnapshotCleanup() = runBlocking {
        kotlinx.coroutines.withTimeout(5000) {
            while (!com.yuldash.app.data.OfflineTripSnapshots.ensureResetCommitted()) kotlinx.coroutines.delay(10)
        }
    }

    private fun preparationResponse(request: RecordedRequest): MockResponse? {
        val pass = preparingPass ?: return null
        val prefix = "/bookings/${pass.bookingId}"
        val body = when (request.path) {
            "$prefix/role" -> JSONObject().put("role", "passenger").put("status", "confirmed").put("driver_phase", "departed")
            "$prefix/details" -> pass.toJson().put("ride_id", pass.bookingId + 1000)
                .put("role", "passenger").put("status", "confirmed").put("contact_unlocked", true)
                .put("pay_method", pass.payMethod ?: "negotiate")
            "$prefix/boarding-code" -> JSONObject().put("code", pass.boardingCode)
            else -> return null
        }
        preparationRequests += "${request.method} ${request.path}"
        return MockResponse().setHeader("Content-Type", "application/json").setBody(body.toString())
    }

    private fun preparePositive(pass: TripPass) = runBlocking {
        val start = preparationRequests.size
        check(preparingPass == null)
        preparingPass = pass
        try {
            ApiClient.getTripState(pass.bookingId).getOrThrow()
            val actual = ApiClient.getBookingDetails(pass.bookingId).getOrThrow()
            assertTrue("Setup must obtain its own actual current DETAILS", OfflineTripSnapshots.privateDetails(actual))
            assertEquals(pass.boardingCode, ApiClient.getBoardingCode(pass.bookingId).getOrThrow())
        } finally { preparingPass = null }
        val prefix = "GET /bookings/${pass.bookingId}"
        assertEquals(listOf("$prefix/role", "$prefix/details", "$prefix/boarding-code"),
            preparationRequests.drop(start))
    }

}
