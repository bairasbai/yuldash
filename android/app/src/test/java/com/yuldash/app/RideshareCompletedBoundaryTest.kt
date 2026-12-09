package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.*
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.mockwebserver.*
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.Collections
import java.util.IdentityHashMap
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicReference
import kotlin.coroutines.Continuation
import kotlin.coroutines.resume
import kotlin.coroutines.suspendCoroutine

/** Real Compose callbacks; deliberately non-cancellable dependency models a result racing disposal. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RideshareCompletedBoundaryTest {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(true)
    private val booking = mutableStateOf(42)
    private val calls = mutableListOf<Pair<String, Int>>()
    private var closes = 0
    private var receipts = 0
    private var supports = 0
    private var held: String? = null
    private var pending: Continuation<Result<Unit>>? = null
    private var scope: CoroutineScope? = null
    private var actionJob: Job? = null
    private val tokenA = "header.eyJzdWIiOiIxMSJ9.signature"
    private val tokenB = "header.eyJzdWIiOiIzMyJ9.signature"

    private lateinit var server: MockWebServer
    private val requests = CopyOnWriteArrayList<Pair<String, String?>>()
    private val fixtureFailures = CopyOnWriteArrayList<String>()
    private val ownedJobs = CopyOnWriteArrayList<Job>()
    @Volatile private var httpReceipt: TripReceiptDto? = null
    @Volatile private var bankStatusEnabled = false
    @Volatile private var bankCheckoutEnabled = false
    @Volatile private var bankCommandAccepted = false
    @Volatile private var bankCommandKey: String? = null
    private var contentMounted = false

    private fun awaitBackgroundCompletion() = runBlocking {
        val apiScope = ApiClient::class.java.getDeclaredField("bg").apply { isAccessible = true }.get(ApiClient) as CoroutineScope
        val storageScope = OfflineTripSnapshots::class.java.getDeclaredField("jobs").apply { isAccessible = true }.get(OfflineTripSnapshots) as CoroutineScope
        try {
            withTimeout(10_000) {
                while (true) {
                    val children = listOf(apiScope, storageScope).flatMap { requireNotNull(it.coroutineContext[Job]).children.toList() }
                    if (children.isEmpty()) break
                    children.forEach { it.join() }
                }
            }
        } catch (failure: TimeoutCancellationException) {
            throw AssertionError("Fixture background jobs still running; local origin/server retained. Abort this isolated run.", failure)
        }
    }
    private fun awaitSnapshotCleanup() = runBlocking {
        withTimeout(5_000) { while (!OfflineTripSnapshots.ensureResetCommitted()) delay(10) }
    }
    private fun awaitOwnedCompletion() {
        if (!contentMounted) return
        try {
            compose.waitUntil(10_000) {
                compose.mainClock.advanceTimeBy(100)
                Shadows.shadowOf(Looper.getMainLooper()).idle()
                ownedJobs.all { it.isCompleted }
            }
        } catch (failure: ComposeTimeoutException) {
            throw AssertionError("Fixture foreground jobs still running; local origin/server retained. Abort this isolated run.", failure)
        }
    }
    private suspend fun loadHistory(id: Int): Result<TripReceiptDto> {
        currentCoroutineContext()[Job]?.let(ownedJobs::add)
        return ApiClient.getTripReceipt(id).onSuccess { httpReceipt = it }
    }
    private fun awaitHistory(id: Int) {
        compose.waitUntil(12_000) {
            compose.mainClock.advanceTimeBy(100)
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            httpReceipt?.let { it.bookingId == id && OfflineTripSnapshots.allowsHistory(it) } == true &&
                compose.onAllNodesWithTag("rideshareStar4").fetchSemanticsNodes().isNotEmpty()
        }
        assertTrue("Actual current receipt HISTORY required", httpReceipt?.let(OfflineTripSnapshots::allowsHistory) == true)
        assertTrue("Actual authenticated receipt GET required", requests.any { it.first == "GET /trips/$id/receipt" && it.second == "Bearer $tokenA" })
    }
    @Before fun prepare() {
        awaitBackgroundCompletion(); awaitSnapshotCleanup()
        ApiClient.resetForTest()
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val key = "${request.method} ${request.path}"
                    val bearer = request.getHeader("Authorization")
                    requests += key to bearer
                    if (key == "GET /me" && bearer == "Bearer $tokenA") {
                        return MockResponse().setBody("""{"id":11,"created_at":"2026-01-01T00:00:00Z"}""")
                    }
                    if (bankCheckoutEnabled && bearer == "Bearer $tokenA") {
                        if (key == "GET /bookings/42/card-payment/terms") {
                            val json = if (bankCommandAccepted) """{"action":null}""" else
                                """{"action":"start","confirmation":{"amount_kop":45000,"paid_revision":1,"card_revision":1,"recipient_version":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","driver_consent_at":"2026-11-21T04:00:00Z","retry_after_payment_id":null}}"""
                            return MockResponse().setHeader("Content-Type", "application/json").setBody(json)
                        }
                        if (key == "POST /bookings/42/commands/v1/card-confirm") {
                            bankCommandKey = request.getHeader("Idempotency-Key")
                            val body = org.json.JSONObject(request.body.readUtf8())
                            if (bankCommandKey?.startsWith("cmd1_") != true || body.optInt("amount_kop") != 45000) {
                                fixtureFailures += "Wrong card confirmation payload or key"
                            }
                            return MockResponse().setResponseCode(503).setBody("{}")
                        }
                        if (bankCommandKey != null && key == "GET /command-intents/$bankCommandKey") {
                            return MockResponse().setBody(if (bankCommandAccepted)
                                """{"state":"applied","scope":"booking.card_confirm","ref_id":42,"current":{"accepted":true}}"""
                            else """{"state":"unseen","scope":null}""")
                        }
                    }
                    if (request.method == "GET" && request.path in setOf("/bookings/42/card-payment", "/bookings/43/card-payment") && bearer == "Bearer $tokenA") {
                        val status = if (bankStatusEnabled || bankCommandAccepted) "waiting_bank" else "unavailable"
                        return MockResponse().setHeader("Content-Type", "application/json")
                            .setBody("""{"currency":"RUB","payment_status":"$status","amount_kop":45000,"paid_kop":0,"refund_status":"not_started","refunded_kop":0,"refund_coverage":"none"}""")
                    }
                    val traveler = Regex("^/bookings/(42|43)/completed-traveler$").matchEntire(request.path.orEmpty())
                    if (request.method == "GET" && traveler != null && bearer == "Bearer $tokenA") {
                        return MockResponse().setBody("""{"booking_id":${traveler.groupValues[1]},"role":"passenger"}""")
                    }
                    val match = Regex("^/trips/(42|43)/receipt$").matchEntire(request.path.orEmpty())
                    if (request.method != "GET" || match == null || bearer != "Bearer $tokenA") {
                        fixtureFailures += "Unexpected local request $key"
                        return MockResponse().setResponseCode(403).setBody("{}")
                    }
                    val id = match.groupValues[1].toInt()
                    return MockResponse().setHeader("Content-Type", "application/json").setBody("""{"booking_id":$id,"ride_id":9,"role":"passenger","from_city":"Уфа","to_city":"Бирск","depart_at":"2026-10-07T10:00:00","seats":1,"amount":400,"pay_method":"cash","paid":${!bankStatusEnabled && !bankCheckoutEnabled},"card_payment_obligation":$bankStatusEnabled,"driver_name":"Водитель","driver_verified":true,"counterparty_name":"Водитель","my_stars":0,"my_rating_tags":""}""")
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 60_000
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        awaitSnapshotCleanup()
        ApiClient.saveToken(tokenA)
        assertEquals(11, OfflineTripSnapshots.currentOwner()?.userId)
        assertFalse("Initial login must not invent live authority", OfflineTripSnapshots.allowsLive(42))
    }
    @After fun cleanup() {
        if (!::server.isInitialized) { awaitBackgroundCompletion(); awaitSnapshotCleanup(); return }
        pending?.resume(Result.success(Unit)); pending = null
        if (contentMounted) compose.runOnIdle { mounted.value = false }
        awaitOwnedCompletion(); awaitBackgroundCompletion(); awaitSnapshotCleanup()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
        assertTrue("Unexpected fixture requests: $fixtureFailures", fixtureFailures.isEmpty())
    }
    private suspend fun action(kind: String, id: Int): Result<Unit> {
        currentCoroutineContext()[Job]?.let(ownedJobs::add)
        calls += kind to id
        return if (held == kind && id == 42) suspendCoroutine { pending = it } else Result.success(Unit)
    }
    private fun mount() {
        contentMounted = true
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                RideshareCompletedScreen(booking.value, null, "passenger", "cash", 400,
                    onClose = { closes++ }, onOpenReceipt = { receipts++ }, onSupport = { supports++ },
                    loadReceipt = ::loadHistory,
                    rateBooking = { id, stars, _, _ -> assertEquals(4, stars); action("rating", id) },
                    loadThanks = { Result.success(TipInfoDto("Водитель", false, null)) },
                    sendThanks = { action("thanks", it) }, openLostItem = { action("lost", it) })
            }
        }
        awaitHistory(booking.value)
        compose.waitForIdle()
        compose.onNodeWithTag("rideshareStar4").assertIsEnabled().performScrollTo().performClick()
    }
    private fun node(kind: String): SemanticsNodeInteraction {
        val matcher = when (kind) {
            "thanks" -> hasText("Сказать «Рәхмәт»")
            "lost" -> hasTestTag("rideshareLostItem")
            "receipt" -> hasText("Квитанция")
            "support" -> hasText("Нужна помощь?")
            else -> null
        }
        if (matcher != null) compose.onNodeWithTag("rideshareCompletedList").performScrollToNode(matcher)
        return when (kind) {
        "rating" -> compose.onNodeWithTag("rideshareRatingSubmit")
        "thanks" -> compose.onNodeWithText("Сказать «Рәхмәт»")
        "lost" -> compose.onNodeWithTag("rideshareLostItem")
        "receipt" -> compose.onNodeWithText("Квитанция")
        "support" -> compose.onNodeWithText("Нужна помощь?")
        else -> error(kind)
        }
    }
    private fun click(kind: String): () -> Boolean {
        val n = node(kind)
        return n.fetchSemanticsNode().config[SemanticsActions.OnClick].action!!
    }
    private fun boundary(kind: String) {
        compose.runOnIdle {
            when (kind) {
                "unmount" -> mounted.value = false
                "booking" -> booking.value = 43
                "session" -> ApiClient.saveToken(tokenB)
                else -> error(kind)
            }
        }
        compose.waitForIdle()
        if (kind == "booking") awaitHistory(booking.value)
    }
    private fun retained(kind: String, end: String) {
        mount(); val old = click(kind)
        boundary(end)
        val before = Triple(closes, receipts, supports)
        compose.runOnIdle { old() }
        compose.waitForIdle()
        assertEquals("Disposed navigation callback was invoked", before, Triple(closes, receipts, supports))
        assertTrue("Old action reached dependency: $calls", calls.isEmpty())
        if (end == "booking") {
            // New booking still accepts its own receipt action.
            node("receipt").performScrollTo().performClick()
            assertEquals(before.second + 1, receipts)
        }
    }
    private fun late(kind: String, end: String, failure: Boolean = false) {
        held = kind; mount()
        val old = click(kind)
        scope = CompletedBoundaryProbe.captures(old, CoroutineScope::class.java).single()
        val beforeJobs = scope!!.coroutineContext[Job]!!.children.toSet()
        node(kind).performClick()
        compose.waitUntil(5000) { pending != null }
        actionJob = scope!!.coroutineContext[Job]!!.children.single { it !in beforeJobs }
        boundary(end)
        // Inspect abandoned state too: merely hiding its screen does not prove the callback was rejected.
        val states = CompletedBoundaryProbe.captures(old, MutableState::class.java).associateWith { it.value }
        pending!!.resume(if (failure) Result.failure(IllegalStateException("late-private-error")) else Result.success(Unit))
        pending = null
        compose.waitUntil(5000) { Shadows.shadowOf(Looper.getMainLooper()).idle(); actionJob!!.isCompleted }
        compose.waitForIdle()
        assertEquals("Late result wrote to disposed state", states, states.keys.associateWith { it.value })
        assertEquals(listOf(kind to 42), calls)
        if (end == "booking") {
            compose.onNodeWithText("late-private-error", substring = true).assertDoesNotExist()
            compose.onNodeWithTag("rideshareStar4").performScrollTo().performClick()
            node(kind).performClick()
            compose.waitUntil(5000) { calls.contains(kind to 43) }
        }
    }
    @Test fun bankStatusLoadsAfterReceiptAndRefreshReadsTheSameBooking() {
        bankStatusEnabled = true
        mount()
        fun bankReads() = requests.count { it.first == "GET /bookings/42/card-payment" && it.second == "Bearer $tokenA" }
        compose.waitUntil(12_000) { bankReads() == 1 }
        val list = compose.onNodeWithTag("rideshareCompletedList")
        list.performScrollToNode(hasText("Оплата картой"))
        val waiting = hasText("Ждём подтверждения банка")
        compose.waitUntil(12_000) {
            compose.mainClock.advanceTimeBy(100)
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodes(waiting).fetchSemanticsNodes().isNotEmpty()
        }
        list.performScrollToNode(waiting)
        compose.onNode(waiting).assertIsDisplayed()
        val refresh = hasText("Обновить статус")
        list.performScrollToNode(refresh)
        compose.onNode(refresh).performClick()
        compose.waitUntil(5_000) { bankReads() == 2 }
    }

    @Test fun lostCardConfirmationRemainsPendingWhenCompletionReopens() {
        bankCheckoutEnabled = true
        mount()
        val list = compose.onNodeWithTag("rideshareCompletedList")
        fun findWhenReady(label: String, actionable: Boolean = false): SemanticsNodeInteraction {
            val text = hasText(label, substring = true)
            val target = if (actionable) text and isEnabled() else text
            compose.waitUntil(12_000) {
                compose.mainClock.advanceTimeBy(100)
                Shadows.shadowOf(Looper.getMainLooper()).idle()
                try {
                    list.performScrollToNode(target)
                    true
                } catch (_: AssertionError) {
                    false
                }
            }
            return compose.onNode(target).assertIsDisplayed()
        }
        fun posts() = requests.count { it.first == "POST /bookings/42/commands/v1/card-confirm" }
        findWhenReady("Оплатить картой", actionable = true).performClick()
        findWhenReady("Сумма к оплате")
        findWhenReady("Подтвердить оплату", actionable = true).performClick()
        findWhenReady("Проверяем, принято ли подтверждение.")
        // Pending UI follows the local reservation, before the HTTP request arrives.
        // Observe the same command's reconciliation after the fixture's lost POST response.
        compose.waitUntil(12_000) {
            compose.mainClock.advanceTimeBy(100)
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            bankCommandKey?.let { key ->
                requests.any { it.first == "GET /command-intents/$key" && it.second == "Bearer $tokenA" }
            } == true
        }
        assertEquals(1, posts())
        compose.runOnIdle { mounted.value = false }
        compose.waitForIdle()
        compose.runOnIdle { mounted.value = true }
        findWhenReady("Проверяем, принято ли подтверждение.")
        assertEquals(1, posts())
        val verify = findWhenReady("Проверить оплату", actionable = true)
        bankCommandAccepted = true
        verify.performClick()
        findWhenReady("Ждём подтверждения банка")
        compose.waitUntil(12_000) {
            compose.mainClock.advanceTimeBy(100)
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            runBlocking {
                val owner = BookingCommandApi.commandOwner(ApiClient.queueSessionGeneration()).getOrThrow()
                RideshareCardCheckoutApi.read(owner, 42).getOrThrow() == null
            }
        }
        assertEquals(1, posts())
    }

    @Test fun verifiedPaymentFencesAnOlderDisplayRead() {
        val receipt = runBlocking { ApiClient.getTripReceipt(42).getOrThrow() }
        val generation = ApiClient.queueSessionGeneration()
        val older = RideshareCardPayment(RideshareBankStatus.Unavailable, null, 0,
            RideshareBankStatus.NotStarted, 0, "none", null, null, null)
        val verified = older.copy(payment = RideshareBankStatus.WaitingBank, amountKop = 45_000)
        val oldRead = AtomicReference<Continuation<Result<RideshareCardPayment>>>()
        val activeRead = AtomicReference<Job>()
        val visible = AtomicReference<CardPaymentRead>()
        contentMounted = true
        compose.setContent {
            if (mounted.value) {
                val bank = rememberRideshareCardPayment(receipt, generation, readPayment = { id, expected ->
                    assertEquals(42, id)
                    assertEquals(generation, expected)
                    val job = requireNotNull(currentCoroutineContext()[Job])
                    ownedJobs.add(job)
                    activeRead.set(job)
                    suspendCoroutine { oldRead.set(it) }
                }) { true }
                SideEffect { visible.set(bank) }
            }
        }
        try {
            compose.waitUntil(5_000) { oldRead.get() != null }
            compose.runOnIdle { assertTrue(requireNotNull(visible.get()).acceptObserved(verified)) }
            requireNotNull(oldRead.getAndSet(null)).resume(Result.success(older))
            compose.waitUntil(5_000) {
                compose.mainClock.advanceTimeBy(100)
                Shadows.shadowOf(Looper.getMainLooper()).idle()
                activeRead.get()?.isCompleted == true
            }
            compose.runOnIdle {
                val current = requireNotNull(visible.get())
                assertEquals(verified, current.payment)
                assertTrue(current.replacesDirectPayment(false))
            }
        } finally {
            oldRead.getAndSet(null)?.resume(Result.success(older))
        }
    }

    @Test fun ordinaryCompletedActionsRemainAvailable() {
        mount()
        node("receipt").performScrollTo().performClick(); assertEquals(1, receipts)
        node("support").performScrollTo().performClick(); assertEquals(1, supports)
        node("thanks").performScrollTo().performClick()
        node("lost").performScrollTo().performClick()
        node("rating").performClick()
        assertEquals(listOf("thanks" to 42, "lost" to 42, "rating" to 42), calls)
        node("rating").performClick(); assertEquals(1, closes)
    }
    @Test fun retainedReceiptAfterUnmount() = retained("receipt", "unmount")
    @Test fun retainedReceiptAfterBookingChange() = retained("receipt", "booking")
    @Test fun retainedReceiptAfterSessionChange() = retained("receipt", "session")
    @Test fun retainedSupportAfterUnmount() = retained("support", "unmount")
    @Test fun retainedSupportAfterBookingChange() = retained("support", "booking")
    @Test fun retainedSupportAfterSessionChange() = retained("support", "session")
    @Test fun retainedRatingAfterUnmount() = retained("rating", "unmount")
    @Test fun retainedRatingAfterBookingChange() = retained("rating", "booking")
    @Test fun retainedRatingAfterSessionChange() = retained("rating", "session")
    @Test fun retainedThanksAfterUnmount() = retained("thanks", "unmount")
    @Test fun retainedThanksAfterBookingChange() = retained("thanks", "booking")
    @Test fun retainedThanksAfterSessionChange() = retained("thanks", "session")
    @Test fun retainedLostItemAfterUnmount() = retained("lost", "unmount")
    @Test fun retainedLostItemAfterBookingChange() = retained("lost", "booking")
    @Test fun retainedLostItemAfterSessionChange() = retained("lost", "session")
    @Test fun lateRatingAfterUnmount() = late("rating", "unmount")
    @Test fun lateRatingAfterBookingChange() = late("rating", "booking")
    @Test fun lateRatingErrorAfterSessionChange() = late("rating", "session", true)
    @Test fun lateThanksAfterUnmount() = late("thanks", "unmount")
    @Test fun lateThanksAfterBookingChange() = late("thanks", "booking")
    @Test fun lateThanksErrorAfterSessionChange() = late("thanks", "session", true)
    @Test fun lateLostItemAfterUnmount() = late("lost", "unmount")
    @Test fun lateLostItemAfterBookingChange() = late("lost", "booking")
    @Test fun lateLostItemErrorAfterSessionChange() = late("lost", "session", true)
}

internal object CompletedBoundaryProbe {
    fun <T> captures(root: Any, type: Class<T>): List<T> {
        val seen = Collections.newSetFromMap(IdentityHashMap<Any, Boolean>())
        val found = mutableListOf<T>()
        fun visit(value: Any?, depth: Int) {
            if (value == null || depth > 10 || !seen.add(value)) return
            if (type.isInstance(value)) { found += type.cast(value); return }
            if (value is MutableState<*>) { visit(value.value, depth + 1); return }
            if (value !is kotlin.Function<*> && !value.javaClass.name.contains("Clickable")) return
            generateSequence(value.javaClass as Class<*>?) { it.superclass }.flatMap { it.declaredFields.asSequence() }
                .filterNot { java.lang.reflect.Modifier.isStatic(it.modifiers) }
                .filter { value is kotlin.Function<*> || it.name in listOf("onClick", "onLongClick") }
                .forEach { it.isAccessible = true; visit(it.get(value), depth + 1) }
        }
        visit(root, 0)
        return found
    }
}
