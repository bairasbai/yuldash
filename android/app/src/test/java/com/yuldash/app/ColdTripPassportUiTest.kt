package com.yuldash.app

import android.app.Application
import android.content.SharedPreferences
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import androidx.lifecycle.ViewModelStoreOwner
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.viewmodel.compose.LocalViewModelStoreOwner
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ColdTripPassport
import com.yuldash.app.data.MemoryDiskPreferences
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.SnapshotDisk
import com.yuldash.app.data.SnapshotPersistence
import com.yuldash.app.data.SnapshotPreferencesDisk
import com.yuldash.app.data.SnapshotWiringFixture
import com.yuldash.app.data.TripPassStore
import com.yuldash.app.ui.theme.YuldashTheme
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import org.junit.Assert.*
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h1600dp")
internal class ColdTripPassportUiTest : SnapshotWiringFixture() {
    // Schedule Compose frames through the test dispatcher after disk I/O.
    @get:Rule val compose = createComposeRule()
    private var passPlain = MemoryDiskPreferences()
    private var passSecure = MemoryDiskPreferences()

    private class TestOwner : LifecycleOwner {
        val registry = LifecycleRegistry(this)
        override val lifecycle: Lifecycle get() = registry
    }

    @Before fun installStores() {
        tripStatus = "confirmed"
        TripPassStore.initStores(passPlain, passSecure)
    }

    private suspend fun saveCold(restart: Boolean = true): ColdTripPassport {
        OfflineTripSnapshots.init(context)
        val details = ApiClient.getBookingDetails(11).getOrThrow()
        if (details.status == "confirmed") ApiClient.getBoardingCode(11).getOrThrow()
        val pass = requireNotNull(OfflineTripSnapshots.privatePass(11))
        assertEquals(SnapshotPersistence.COMMITTED, OfflineTripSnapshots.saveColdPassport(context, pass,
            expectedGeneration = ApiClient.queueSessionGeneration()))
        if (restart) {
            passPlain = passPlain.restarted(); passSecure = passSecure.restarted()
            TripPassStore.initStores(passPlain, passSecure)
            reopenAuthority()
            OfflineTripSnapshots.init(context)
        }
        return requireNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    private fun mount(saved: ColdTripPassport, language: AppLanguage, dark: Boolean, lifecycleOwner: TestOwner) {
        val vm = YuldashViewModel(SavedStateHandle())
        vm.openOfflineTrip(saved.snapshot, 0)
        compose.setContent {
            YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language, LocalLifecycleOwner provides lifecycleOwner) {
                    GuardedActiveTripDestination(vm, ApiClient.queueSessionGeneration(), contacts = emptyList(),
                        terminalHint = null, chatOpen = false, onBack = {}, onTripEnd = {}, onSos = {}, onSupport = {},
                        onTrustedContacts = {}, onTripStopped = {}, onOpenReceipt = {}, currentReceiptBookingId = { 0 })
                }
            }
        }
        compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.RESUMED }
    }

    private fun show(text: String) {
        val target = compose.onNodeWithText(text, useUnmergedTree = true)
        compose.waitUntil(5000) {
            if (runCatching { target.assertIsDisplayed() }.isSuccess) {
                true
            } else {
                runCatching {
                    compose.onNode(SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange))
                        .performScrollToNode(hasText(text))
                    target.assertIsDisplayed()
                }.isSuccess
            }
        }
        target.assertIsDisplayed()
    }

    @Test fun cardDisplaysAllPrivateFields() {
        val saved = runBlocking { saveCold() }
        compose.setContent {
            YuldashTheme(darkTheme = false) {
                CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                    ColdTripPassportCard(saved, isCurrent = { true }, onHide = {})
                }
            }
        }
        show("Паспорт поездки")
        show("QA-plate")
        show("QA RU · current-pin")
        show("Проверь место встречи, когда появится связь.")
        compose.onNodeWithText("Открыть точку на карте").assertDoesNotExist()
        show("4821")
        show("200 ₽ · Наличными")
    }

    @Test fun boardedPassportKeepsRouteAndCarWithoutShowingConsumedCode() {
        tripStatus = "onboard"
        val saved = runBlocking { saveCold() }
        server.shutdown()
        val lifecycleOwner = TestOwner()
        mount(saved, AppLanguage.Ru, true, lifecycleOwner)
        show("Паспорт поездки")
        show("QA-plate")
        compose.onNodeWithText("Код посадки", useUnmergedTree = true).assertDoesNotExist()
        compose.onNodeWithText("4821", useUnmergedTree = true).assertDoesNotExist()
        assertTrue(requests.none { it.path?.endsWith("/boarding-code") == true })
        compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.DESTROYED }
    }

    private fun journey(language: AppLanguage, dark: Boolean) {
        val saved = runBlocking { saveCold() }
        server.shutdown()
        val lifecycleOwner = TestOwner()
        mount(saved, language, dark, lifecycleOwner)
        val calls = requests.size
        show(if (language == AppLanguage.Ba) "Сәфәр паспорты" else "Паспорт поездки")
        show(if (language == AppLanguage.Ba) "QA BA · current-pin" else "QA RU · current-pin")
        show(if (language == AppLanguage.Ba) "Бәйләнеш булғас, осрашыу урынын тикшер."
            else "Проверь место встречи, когда появится связь.")
        compose.onNodeWithText("QA public stop").assertDoesNotExist()
        assertTrue(OfflineTripSnapshots.canDrawCold(saved))
        assertFalse(OfflineTripSnapshots.allowsLive(11))
        assertNull(OfflineTripSnapshots.privatePass(11))
        assertNull(TripPassStore.load(context, 11))
        assertEquals("Cold UI must not issue network or mutation requests", calls, requests.size)
        assertTrue(requests.none { it.method == "POST" })
        compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.DESTROYED }
    }

    @Test fun coldPassportIsReadOnlyInRussianDark() = journey(AppLanguage.Ru, true)

    @Test fun coldPassportIsReadOnlyInBashkirLight() = journey(AppLanguage.Ba, false)

    private fun usePausedPickupResponse(status: String = tripStatus, beforeReply: () -> Unit = {}) {
        handler = { request ->
            if (request.path == "/bookings/11/details") {
                beforeReply()
                val paused = detailsJson(status = status).put("paused_points", org.json.JSONArray(listOf("pickup")))
                    .put("pickup", "Ургаза").put("pickup_stop", "Ургаза").put("dropoff_stop", "Бурибай")
                if (status == "confirmed") paused.remove("onboard_at")
                for (field in listOf("meet_lat", "meet_lng", "meet_note", "meet_landmark_ru", "meet_landmark_ba")) {
                    paused.remove(field)
                }
                MockResponse().setBody(paused.toString())
            } else defaultResponse(request)
        }
    }

    @Test fun coldPassportKeepsPausedPickupOnlyInTheRouteSegment() {
        usePausedPickupResponse()
        val saved = runBlocking { saveCold() }
        server.shutdown()
        val lifecycleOwner = TestOwner()
        mount(saved, AppLanguage.Ba, true, lifecycleOwner)
        show("Юл өлөшө: Ургаза → Бурибай")
        compose.onNodeWithText("Ултырыу: Ургаза").assertDoesNotExist()
        compose.onNodeWithText("Йыйылыу урыны").assertDoesNotExist()
        show("Ултырыу · Өҫтәмә инеү туҡтатылды. Бәйләнеш булғас, осрашыу урынын тикшер.")
        show("4821")
        compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.DESTROYED }
    }

    @Test fun readingThePauseFromTheMapInvalidatesTheOlderColdPassportWithoutAnotherGet() =
        mapPauseInvalidatesOlderPassport(background = false)

    @Test fun aLateCodeCannotResaveTheOlderPassportAfterTheMapConfirmsAPauseInBackground() =
        mapPauseInvalidatesOlderPassport(background = true)

    @Test fun mapRefreshSurvivesUnmountWhileRevocationWaitsForDisk() = runBlocking {
        val owner = owner()
        val disk = SnapshotPreferencesDisk(meta, secure)
        val holdRead = AtomicBoolean(false)
        val readStarted = CountDownLatch(1)
        val releaseRead = CountDownLatch(1)
        OfflineTripSnapshots.installForTest(object : SnapshotDisk by disk {
            override fun read(namespace: String): String? {
                if (holdRead.compareAndSet(true, false)) {
                    readStarted.countDown()
                    check(releaseRead.await(15, TimeUnit.SECONDS))
                }
                return disk.read(namespace)
            }
        }) { clock }
        OfflineTripSnapshots.activate(owner.userId, owner.scope, owner.generation)
        handler = { request ->
            when (request.path) {
                "/bookings/11/details" -> MockResponse().setBody(
                    detailsJson(status = "confirmed").apply { remove("onboard_at") }.toString())
                "/bookings/11/role" -> MockResponse().setBody(
                    roleJson(status = "confirmed").apply { remove("onboard_at") }.toString())
                else -> defaultResponse(request)
            }
        }
        saveCold(restart = false)
        val lifecycleOwner = TestOwner()
        val map = "Маршрут к месту посадки"
        compose.setContent {
            YuldashTheme(darkTheme = false) {
                CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru, LocalLifecycleOwner provides lifecycleOwner) {
                    val parentScope = rememberCoroutineScope()
                    val version by OfflineTripSnapshots.version.collectAsState()
                    if (version.let { OfflineTripSnapshots.allowsLive(11) }) {
                        val details = OfflineTripSnapshots.projection(11)?.details
                        if ("pickup" in details?.pausedMeetingPoints.orEmpty()) {
                            SeasonalDetourNotice("pickup")
                        } else {
                            MeetingMapButton(11, "passenger", 2, "pickup", 55.1, 55.2,
                                label = map, title = "Посадка",
                                onChanged = { parentScope.launch { ApiClient.getBookingDetails(11).getOrThrow() } })
                        }
                    }
                }
            }
        }
        compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.RESUMED }
        show(map)
        val activeResponses = handler
        usePausedPickupResponse(status = "confirmed")
        val pausedResponses = handler
        handler = { request ->
            if (request.path == "/bookings/11/details") pausedResponses(request) else activeResponses(request)
        }
        val readsBefore = requests.count { it.path == "/bookings/11/details" }
        try {
            holdRead.set(true)
            val diskRead = async(Dispatchers.IO) { OfflineTripSnapshots.load(owner, 11) }
            try {
                assertTrue(readStarted.await(5, TimeUnit.SECONDS))
                compose.onNodeWithText(map).performClick()
                compose.waitUntil(5000) { !OfflineTripSnapshots.allowsLive(11) }
                compose.onNodeWithText(map).assertDoesNotExist()
            } finally {
                releaseRead.countDown()
            }
            diskRead.await()
            show("Посадка · Заезд приостановлен. Уточни место в чате.")
            compose.onNodeWithText(map).assertDoesNotExist()
            assertTrue(requests.count { it.path == "/bookings/11/details" } >= readsBefore + 2)
        } finally {
            compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.DESTROYED }
        }
    }

    private fun mapPauseInvalidatesOlderPassport(background: Boolean): Unit = runBlocking {
        saveCold(restart = !background)
        val requested = CountDownLatch(1)
        val reply = CountDownLatch(1)
        usePausedPickupResponse {
            if (background) {
                requested.countDown()
                assertTrue(reply.await(10, TimeUnit.SECONDS))
            }
        }
        val before = requests.count { it.path == "/bookings/11/details" }
        val codeRequested = CountDownLatch(1)
        val codeReply = CountDownLatch(1)
        val pauseResponse = handler
        if (background) {
            ApiClient.testTimeoutMs = 15_000
            handler = { request ->
                when {
                    request.path == "/bookings/11/boarding-code" -> {
                        codeRequested.countDown()
                        check(codeReply.await(15, TimeUnit.SECONDS))
                        defaultResponse(request)
                    }
                    request.path == "/bookings/11/details" &&
                        requests.count { it.path == request.path } > before + 1 -> MockResponse().setResponseCode(503)
                    else -> pauseResponse(request)
                }
            }
        }
        val pendingCode = if (background) async(Dispatchers.IO) { ApiClient.getBoardingCode(11) } else null
        val lifecycleOwner = TestOwner()
        val label = "Проверить карту"
        val rejected = "Не получилось проверить место встречи. Повтори попытку."
        try {
            if (pendingCode != null) assertTrue(codeRequested.await(10, TimeUnit.SECONDS))
            compose.setContent {
                YuldashTheme(darkTheme = false) {
                    CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru, LocalLifecycleOwner provides lifecycleOwner) {
                        MeetingMapButton(11, "passenger", 2, "pickup", 55.1, 55.2,
                            label = label, title = "Посадка")
                    }
                }
            }
            compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.RESUMED }
            compose.onNodeWithText(label).performClick()
            if (background) {
                compose.waitUntil(5000) { requested.count == 0L }
                compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.STARTED }
                compose.onNodeWithText(label).assertDoesNotExist()
                reply.countDown()
                show(label)
                compose.onNodeWithText(rejected).assertDoesNotExist()
            } else {
                show(rejected)
            }
            assertEquals(before + 1, requests.count { it.path == "/bookings/11/details" })
        } finally {
            reply.countDown()
            codeReply.countDown()
        }
        // A successful held code would normally trigger a cold save in the screen's active flow.
        if (pendingCode?.await()?.isSuccess == true) {
            OfflineTripSnapshots.privatePass(11)?.let {
                OfflineTripSnapshots.saveColdPassport(context, it, expectedGeneration = ApiClient.queueSessionGeneration())
            }
        }
        server.shutdown()
        TripPassStore.initStores(passPlain.restarted(), passSecure.restarted())
        reopenAuthority()
        OfflineTripSnapshots.init(context)
        assertNull("The paused map cannot be restored from the previous grant",
            OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    @Test fun backgroundHidesColdPrivatePixelsAndAccessibility() {
        val saved = runBlocking { saveCold() }
        server.shutdown()
        val lifecycleOwner = TestOwner()
        mount(saved, AppLanguage.Ru, true, lifecycleOwner)
        assertTrue(OfflineTripSnapshots.canDrawCold(saved))
        show("4821")
        compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.STARTED }
        compose.waitForIdle()
        val hidden = SemanticsMatcher.keyIsDefined(SemanticsProperties.InvisibleToUser)
        for (marker in listOf("4821", "QA-plate", "current-pin", "+70000000000")) {
            compose.onAllNodes(hasText(marker, substring = true) and !hidden and !hasAnyAncestor(hidden),
                useUnmergedTree = true).assertCountEquals(0)
        }
        compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.DESTROYED }
    }

    @Test fun repeatedDetailsWithSameCodeRewriteColdGrant() {
        OfflineTripSnapshots.init(context)
        val details = runBlocking { ApiClient.getBookingDetails(11).getOrThrow() }
        runBlocking {
            ApiClient.getBoardingCode(11).getOrThrow()
            val pass = requireNotNull(OfflineTripSnapshots.privatePass(11))
            assertEquals(SnapshotPersistence.COMMITTED, OfflineTripSnapshots.saveColdPassport(context, pass,
                expectedGeneration = ApiClient.queueSessionGeneration()))
        }
        val initialCodeRevision = requireNotNull(OfflineTripSnapshots.projection(11)).codeProof?.request?.ticket?.sequence
        val latest = mutableStateOf(details)
        compose.setContent {
            OfflineTripSnapshots.version.collectAsState().value
            val codeRevision = OfflineTripSnapshots.projection(11)?.codeProof?.request?.ticket?.sequence
            rememberActiveTripOfflinePass(11, ApiClient.queueSessionGeneration(), "4821", null, "passenger",
                latest.value, "confirmed", codeRevision) { OfflineTripSnapshots.allowsLive(11) }
        }
        runBlocking {
            val next = ApiClient.getBookingDetails(11).getOrThrow()
            compose.runOnIdle { latest.value = next }
            ApiClient.getBoardingCode(11).getOrThrow()
        }
        compose.waitUntil(5000) {
            val raw = SnapshotPreferencesDisk(meta, secure).read(owner().namespace)
            raw != null && org.json.JSONObject(raw).getJSONObject("records").getJSONObject("11").has("cold_grant")
        }
        val currentCodeRevision = requireNotNull(OfflineTripSnapshots.projection(11)).codeProof?.request?.ticket?.sequence
        assertTrue(currentCodeRevision != null && currentCodeRevision > requireNotNull(initialCodeRevision))
        assertNotNull(runBlocking { OfflineTripSnapshots.loadColdPassport(owner(), 11) })
        compose.waitForIdle()
        val settled = OfflineTripSnapshots.version.value
        compose.waitForIdle()
        assertEquals(settled, OfflineTripSnapshots.version.value)
    }

    @Test fun loadingPrecedesColdPassportContent() {
        val saved = runBlocking { saveCold() }
        server.shutdown()
        val lifecycleOwner = TestOwner()
        compose.mainClock.autoAdvance = false
        try {
            mount(saved, AppLanguage.Ru, false, lifecycleOwner)
            compose.onNode(SemanticsMatcher.keyIsDefined(SemanticsProperties.ProgressBarRangeInfo),
                useUnmergedTree = true).assertExists()
        } finally {
            compose.mainClock.autoAdvance = true
        }
        show("Паспорт поездки")
        compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.DESTROYED }
    }

    @Test fun hideCancelsHeldParentRole() {
        val path = "/bookings/11/role"
        val saved = runBlocking { saveCold() }
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        handler = { request ->
            if (request.path == path) {
                entered.countDown()
                check(release.await(15, TimeUnit.SECONDS))
            }
            defaultResponse(request)
        }
        ApiClient.testTimeoutMs = 15000
        requests.clear()
        val lifecycleOwner = TestOwner()
        try {
            mount(saved, AppLanguage.Ru, false, lifecycleOwner)
            compose.waitUntil(5000) { entered.count == 0L }
            show("4821")
            val button = "Скрыть личные данные"
            show(button)
            compose.onNodeWithText(button).performClick()
            compose.waitUntil(5000) { !passSecure.restarted().contains("pass_11") }
            show("Копия паспорта удалена")
            compose.onAllNodes(hasText("4821"), useUnmergedTree = true).assertCountEquals(0)
            compose.onAllNodes(hasText("QA-plate"), useUnmergedTree = true).assertCountEquals(0)
            assertFalse(OfflineTripSnapshots.allowsLive(11))
            assertNull(OfflineTripSnapshots.projection(11))
            assertNull(runBlocking { OfflineTripSnapshots.loadColdPassport(owner(), 11) })
            release.countDown()
            compose.waitForIdle()
            assertEquals(1, requests.count { it.path == path })
            assertTrue(requests.none { it.path == "/bookings/11/details" })
            assertTrue(requests.none { it.method == "POST" })
            compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.DESTROYED }
            // Manual removal is local. A fresh ordinary read of the same booking still works.
            runBlocking { ApiClient.getBookingDetails(11).getOrThrow() }
            assertNotNull(OfflineTripSnapshots.projection(11))
            assertTrue(TripPassStore.isHidden(11))
        } finally {
            release.countDown()
            ApiClient.testTimeoutMs = 500
        }
    }

    @Test fun deferredHideStaysPrivateAndCanBeRetried() {
        val saved = runBlocking { saveCold() }
        server.shutdown()
        val lifecycleOwner = TestOwner()
        mount(saved, AppLanguage.Ru, false, lifecycleOwner)
        val button = "Скрыть личные данные"
        show(button)
        passSecure.failRemovalOf = "pass_11"
        compose.onNodeWithText(button).performClick()
        val retry = "Повторить удаление"
        compose.waitUntil(5000) {
            compose.onAllNodes(hasText(retry)).fetchSemanticsNodes().isNotEmpty()
        }
        show("Доступ закрыт. Приложение повторит очистку при запуске.")
        assertTrue(passSecure.restarted().contains("pass_11"))
        compose.onAllNodes(hasText("4821"), useUnmergedTree = true).assertCountEquals(0)
        assertNull(runBlocking { OfflineTripSnapshots.loadColdPassport(owner(), 11) })
        compose.runOnIdle { passSecure.failRemovalOf = null }
        show(retry)
        compose.onNodeWithText(retry).assertIsEnabled().performClick()
        val cleared = "Копия паспорта удалена"
        compose.waitUntil(5000) {
            compose.onAllNodes(hasText(cleared)).fetchSemanticsNodes().isNotEmpty()
        }
        assertFalse(passSecure.restarted().contains("pass_11"))
        show(cleared)
        compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.DESTROYED }
    }

    @Test fun savedTripSummaryOffersPassportOnlyWhileItsGrantIsValid() {
        val summary = runBlocking { saveCold(); OfflineTripSnapshots.historicalSummaries().single() }
        val lifecycleOwner = TestOwner()
        var opened = 0
        compose.setContent {
            YuldashTheme(darkTheme = false) {
                CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru, LocalLifecycleOwner provides lifecycleOwner) {
                    HistoricalTripSummaryCard(summary, onRetry = {}, onOpenPassport = { opened = it })
                }
            }
        }
        compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.RESUMED }
        val button = "Открыть сохранённый паспорт"
        compose.waitUntil(5000) { compose.onAllNodes(hasText(button)).fetchSemanticsNodes().isNotEmpty() }
        show(button)
        compose.onAllNodes(hasText("4821"), useUnmergedTree = true).assertCountEquals(0)
        compose.onAllNodes(hasText("QA-plate"), useUnmergedTree = true).assertCountEquals(0)
        compose.onAllNodes(hasText("+70000000000"), useUnmergedTree = true).assertCountEquals(0)
        compose.onNodeWithText(button).performClick()
        compose.waitUntil(5000) { compose.runOnIdle { opened == 11 } }
        assertEquals(TripPassStore.RemovalResult.CLEARED,
            TripPassStore.hideOfflineCopy(context, summary.bookingId, summary.owner))
        compose.waitUntil(5000) { compose.onAllNodes(hasText(button)).fetchSemanticsNodes().isEmpty() }
        show("Проверить статус")
        compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.DESTROYED }
    }

    private data class TripsWindow(val vm: YuldashViewModel, val lifecycle: TestOwner, val owner: ViewModelStoreOwner)

    private fun mountMyTrips(): TripsWindow {
        val lifecycleOwner = TestOwner()
        val owner = object : ViewModelStoreOwner {
            override val viewModelStore = ViewModelStore()
        }
        val vm = ViewModelProvider(owner, object : ViewModelProvider.Factory {
            @Suppress("UNCHECKED_CAST")
            override fun <T : ViewModel> create(modelClass: Class<T>): T = YuldashViewModel(SavedStateHandle()) as T
        })[YuldashViewModel::class.java]
        vm.screen.value = Screen.Home
        vm.startHomeTab.value = HomeTab.Rides
        vm.language.value = AppLanguage.Ru
        compose.setContent {
            YuldashTheme(darkTheme = false) {
                CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru,
                    LocalLifecycleOwner provides lifecycleOwner, LocalViewModelStoreOwner provides owner,
                    LocalPoolingNativeMapEnabled provides false) { YuldashApp() }
            }
        }
        compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.RESUMED }
        return TripsWindow(vm, lifecycleOwner, owner)
    }

    private fun closeTrips(window: TripsWindow) = compose.runOnIdle {
        window.lifecycle.registry.currentState = Lifecycle.State.DESTROYED
        window.owner.viewModelStore.clear()
    }

    @Test fun myTripsOpensTheColdPassportThroughTheProductionNavigation() {
        runBlocking { saveCold() }
        server.shutdown()
        val window = mountMyTrips()
        val button = "Открыть сохранённый паспорт"
        compose.waitUntil(15000) { compose.onAllNodes(hasText(button)).fetchSemanticsNodes().isNotEmpty() }
        show(button)
        compose.onAllNodes(hasText("QA-plate"), useUnmergedTree = true).assertCountEquals(0)
        compose.onNodeWithText(button).performClick()
        val passport = "Паспорт поездки"
        compose.waitUntil(15000) { compose.onAllNodes(hasText(passport)).fetchSemanticsNodes().isNotEmpty() }
        show(passport)
        assertEquals(11, window.vm.activeBookingId.value)
        assertFalse(OfflineTripSnapshots.allowsLive(11))
        closeTrips(window)
    }

    @Test fun aNewBookingDestinationWinsWhilePassportClickWaitsForDisk() {
        runBlocking { saveCold() }
        val holdRead = AtomicBoolean(false)
        val diskEntered = CountDownLatch(1)
        val releaseDisk = CountDownLatch(1)
        val newerStarted = CountDownLatch(1)
        val releaseNewer = CountDownLatch(1)
        val gatedStore = object : SharedPreferences by passSecure {
            override fun getString(key: String?, defValue: String?): String? {
                if (key == "pass_11" && holdRead.compareAndSet(true, false)) {
                    diskEntered.countDown()
                    check(releaseDisk.await(15, TimeUnit.SECONDS))
                }
                return passSecure.getString(key, defValue)
            }
        }
        TripPassStore.initStores(passPlain, gatedStore)
        ApiClient.testTimeoutMs = 15000
        handler = { request ->
            when (request.path) {
                "/bookings/mine" -> MockResponse().setResponseCode(503)
                "/bookings/22/role" -> {
                    newerStarted.countDown()
                    check(releaseNewer.await(15, TimeUnit.SECONDS))
                    MockResponse().setResponseCode(403)
                }
                else -> defaultResponse(request)
            }
        }
        val window = mountMyTrips()
        try {
            val button = "Открыть сохранённый паспорт"
            compose.waitUntil(10000) { compose.onAllNodes(hasText(button)).fetchSemanticsNodes().isNotEmpty() }
            show(button)
            holdRead.set(true)
            compose.onNodeWithText(button).performClick()
            compose.waitUntil(5000) { diskEntered.count == 0L }
            compose.runOnIdle { window.vm.requestBookingDestination(22, ApiClient.myUserId(), completed = false) }
            compose.waitUntil(5000) { newerStarted.count == 0L }
            releaseDisk.countDown()
            compose.waitUntil(5000) { compose.onAllNodes(hasText(button)).fetchSemanticsNodes().isNotEmpty() }
            assertEquals(22, window.vm.pendingBookingNavigation.value?.bookingId)
            assertFalse(requests.any { it.path == "/bookings/11/role" })
        } finally {
            releaseDisk.countDown()
            releaseNewer.countDown()
            closeTrips(window)
            ApiClient.testTimeoutMs = 500
        }
    }

    @Test fun removedGrantShowsUnavailableWithoutPrivateFields() {
        val saved = runBlocking { saveCold() }
        assertEquals(TripPassStore.RemovalResult.CLEARED,
            TripPassStore.requestRemoval(context, 11, expectedGeneration = ApiClient.queueSessionGeneration()))
        server.shutdown()
        val lifecycleOwner = TestOwner()
        val calls = requests.size
        mount(saved, AppLanguage.Ru, false, lifecycleOwner)
        show("Сохранённые данные устарели или недоступны")
        compose.onAllNodes(hasText("4821"), useUnmergedTree = true).assertCountEquals(0)
        compose.onAllNodes(hasText("QA-plate"), useUnmergedTree = true).assertCountEquals(0)
        compose.onAllNodes(hasText("+70000000000"), useUnmergedTree = true).assertCountEquals(0)
        compose.onNodeWithText("Повторить").assertIsEnabled()
        assertFalse(OfflineTripSnapshots.allowsLive(11))
        assertEquals(calls, requests.size)
        compose.runOnIdle { lifecycleOwner.registry.currentState = Lifecycle.State.DESTROYED }
    }
}
