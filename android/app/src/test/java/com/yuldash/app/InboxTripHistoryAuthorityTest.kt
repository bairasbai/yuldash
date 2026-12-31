package com.yuldash.app

import android.app.Application
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.SnapshotWiringFixture
import com.yuldash.app.data.TripPassStore
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
internal class InboxTripHistoryAuthorityTest : SnapshotWiringFixture() {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(false)
    private val messageText = "Участник сохранил сообщение"

    private fun settle() {
        compose.mainClock.advanceTimeBy(50)
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        Snapshot.sendApplyNotifications()
    }

    private fun awaitText(text: String) {
        compose.waitUntil(15_000) {
            settle()
            compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText(text).assertIsDisplayed()
    }

    private fun inbox(saved: SavedStateHandle = SavedStateHandle()) = YuldashViewModel(saved).apply {
        screen.value = Screen.Home
        navigateLocally {
            activeBookingId.value = 11
            selectedRide.value = bookingLinkStubRide(11)
            markInboxTripChat(11)
            screen.value = Screen.TripChat
        }
    }

    private fun mount(vm: YuldashViewModel, emergencyHelp: (() -> Unit)? = null, lifecycleOwner: LifecycleOwner? = null) {
        compose.mainClock.autoAdvance = true
        val session = ApiClient.queueSessionGeneration()
        mounted.value = true
        compose.setContent {
            CompositionLocalProvider(
                LocalAppLanguage provides AppLanguage.Ru,
                LocalLifecycleOwner provides (lifecycleOwner ?: LocalLifecycleOwner.current),
            ) {
                if (mounted.value) GuardedActiveTripDestination(
                    vm, session, emptyList(), null, vm.screen.value.tripChatView(),
                    onBack = { vm.screen.value = Screen.Home }, onTripEnd = {}, onSos = {}, onSupport = {},
                    onTrustedContacts = {}, onTripStopped = {}, onOpenReceipt = {}, currentReceiptBookingId = { 0 },
                    onUnverifiedSos = emergencyHelp,
                )
            }
        }
    }

    private fun history() = MockResponse().setBody(
        """{"messages":[{"id":16,"sender_id":8,"text":"$messageText"}],"has_more":false}"""
    )

    private fun historyReads() = requests.count { it.path?.startsWith("/bookings/11/message-page?") == true }

    @After fun unmountInbox() {
        compose.runOnIdle { mounted.value = false }
        compose.waitForIdle()
        InTransitCancels.clearForTest()
    }

    @Test fun doneInboxWaitsForFreshRoleThenOpensHistoryAndTheDetailsRoute() = runBlocking {
        ApiClient.testTimeoutMs = 45_000
        val roleRequested = CountDownLatch(1)
        val releaseRole = CountDownLatch(1)
        handler = { request -> when (request.path?.substringBefore('?')) {
            "/bookings/11/details" -> MockResponse().setBody(detailsJson(role = "driver", status = "done").toString())
            "/bookings/11/role" -> {
                roleRequested.countDown()
                check(releaseRole.await(30, TimeUnit.SECONDS))
                MockResponse().setBody(roleJson(role = "driver", status = "done").toString())
            }
            "/bookings/11/completed-contact" -> MockResponse().setBody(
                """{"booking_id":11,"role":"driver","can_send_message":true,"completed_contact_remaining_ms":90000}"""
            )
            "/bookings/11/message-page" -> history()
            "/trips/11/receipt" -> MockResponse().setBody(receiptJson().put("role", "driver").toString())
            else -> defaultResponse(request)
        } }
        ApiClient.getBookingDetails(11).getOrThrow()
        assertEquals("done", OfflineTripSnapshots.terminal(11)?.status)
        val vm = inbox()
        try {
            mount(vm)
            compose.waitUntil(15_000) { settle(); roleRequested.count == 0L }
            compose.onNodeWithText("Чат поездки").assertDoesNotExist()
            compose.onNodeWithText("Поездка завершена").assertDoesNotExist()
            assertEquals(0, historyReads())
            assertFalse(requests.any { it.path?.contains("/completed-contact") == true })
        } finally {
            releaseRole.countDown()
        }
        awaitText(messageText)
        awaitText("Сообщение")
        assertTrue(requests.any { it.path == "/bookings/11/completed-contact" })
        compose.onNodeWithText("Детали поездки").performClick()
        awaitText("Поездка завершена")
        assertEquals(Screen.ActiveTrip, vm.screen.value)
        assertFalse(vm.isInboxTripChat(11, vm.privateNavigationRevision))
    }

    @Test fun cancelledInboxRestoresReadOnlyHistoryAndRetainsHelpAfterRideCancellation() = runBlocking {
        warm()
        ApiClient.testTimeoutMs = 5_000
        handler = { request -> when (request.path?.substringBefore('?')) {
            "/bookings/11/role" -> MockResponse().setBody(roleJson(status = "cancelled").put("cancelled_in_transit", true).toString())
            "/bookings/11/details" -> MockResponse().setBody(detailsJson(status = "cancelled").put("cancelled_in_transit", true).toString())
            "/bookings/11/message-page" -> history()
            else -> defaultResponse(request)
        } }
        val saved = SavedStateHandle()
        inbox(saved)
        val vm = YuldashViewModel(saved)
        val session = ApiClient.queueSessionGeneration()
        restoreBookingSnapshotOrStub(vm, 11, Screen.TripChat, session, this) {}
        assertEquals(Screen.TripChat, vm.screen.value)
        assertTrue(vm.isInboxTripChat(11, vm.privateNavigationRevision))
        mount(vm)
        awaitText(messageText)
        awaitText("Переписка доступна для чтения.")
        compose.onNodeWithText("Отправить").assertDoesNotExist()
        assertFalse(requests.any { it.path?.contains("/completed-contact") == true })
        assertNull(TripPassStore.load(context, 11))
        assertNull(OfflineTripSnapshots.load(owner(), 11))
        compose.onNodeWithText("Детали поездки").performClick()
        awaitText("Поездку отменили в пути")
        assertEquals(Screen.ActiveTrip, vm.screen.value)
    }

    @Test fun freshDetails403DiscardsTheInboxArchiveBeforeReadingMessages() = runBlocking {
        ApiClient.testTimeoutMs = 5_000
        tripStatus = "done"
        ApiClient.getBookingDetails(11).getOrThrow()
        assertEquals("done", OfflineTripSnapshots.terminal(11)?.status)
        requests.clear()
        handler = { request -> when (request.path) {
            "/bookings/11/details" -> MockResponse().setResponseCode(403).setBody("{}")
            else -> defaultResponse(request)
        } }
        mount(inbox())
        compose.waitUntil(15_000) {
            settle()
            requests.any { it.path == "/bookings/11/details" } && OfflineTripSnapshots.terminal(11) == null
        }
        awaitText("Моя поездка")
        compose.onNodeWithText("Чат поездки").assertDoesNotExist()
        assertEquals(0, historyReads())
        assertFalse(requests.any { it.path?.contains("/completed-contact") == true })
    }

    @Test fun terminalRoleRetiresThePassportAndKeepsRoadsideHelpDuringDetailsFailure() = runBlocking {
        warm()
        ApiClient.testTimeoutMs = 5_000
        handler = { request -> when (request.path) {
            "/bookings/11/role" -> MockResponse().setBody(roleJson(status = "cancelled").put("cancelled_in_transit", true).toString())
            "/bookings/11/details" -> MockResponse().setResponseCode(500).setBody("{}")
            else -> defaultResponse(request)
        } }
        val vm = inbox()
        mount(vm)
        awaitText("Детали поездки")
        assertNull(TripPassStore.load(context, 11))
        assertNull(OfflineTripSnapshots.load(owner(), 11))
        assertEquals(0, historyReads())
        compose.onNodeWithText("Детали поездки").performClick()
        awaitText("Поездку отменили в пути")
        assertEquals(Screen.ActiveTrip, vm.screen.value)
    }

    @Test fun archive403KeepsEmergencyHelpAcrossResumeAndRejectsAnOldDetailsClick() {
        ApiClient.testTimeoutMs = 45_000
        val permissionsRead = AtomicInteger()
        val releaseDenial = CountDownLatch(1)
        val releaseTemporaryFailure = CountDownLatch(1)
        val releaseFreshHistory = CountDownLatch(1)
        handler = { request -> when (request.path?.substringBefore('?')) {
            "/bookings/11/role" -> MockResponse().setBody(roleJson(status = "cancelled").put("cancelled_in_transit", true).toString())
            "/bookings/11/details" -> MockResponse().setBody(detailsJson(status = "cancelled").put("cancelled_in_transit", true).toString())
            "/bookings/11/message-page" -> when (permissionsRead.incrementAndGet()) {
                1 -> {
                    check(releaseDenial.await(30, TimeUnit.SECONDS))
                    MockResponse().setResponseCode(403).setBody("{}")
                }
                2 -> {
                    check(releaseTemporaryFailure.await(30, TimeUnit.SECONDS))
                    MockResponse().setResponseCode(500).setBody("{}")
                }
                3 -> {
                    check(releaseFreshHistory.await(30, TimeUnit.SECONDS))
                    history()
                }
                else -> history()
            }
            else -> defaultResponse(request)
        } }
        val owner = object : LifecycleOwner {
            val registry = LifecycleRegistry(this)
            override val lifecycle: Lifecycle get() = registry
        }
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.RESUMED }
        val emergencyOpens = AtomicInteger()
        val vm = inbox()
        try {
            mount(vm, emergencyHelp = { emergencyOpens.incrementAndGet() }, lifecycleOwner = owner)
            awaitText("Детали поездки")
            val oldDetails = requireNotNull(compose.onNodeWithText("Детали поездки").fetchSemanticsNode()
                .config[SemanticsActions.OnClick].action)
            releaseDenial.countDown()
            awaitText("SOS — нужна помощь")
            compose.runOnIdle { owner.registry.currentState = Lifecycle.State.STARTED }
            compose.runOnIdle { owner.registry.currentState = Lifecycle.State.RESUMED }
            compose.waitUntil(15_000) { settle(); permissionsRead.get() == 2 }
            awaitText("SOS — нужна помощь")
            compose.onNodeWithText("Детали поездки").assertDoesNotExist()
            compose.onNodeWithText(messageText).assertDoesNotExist()
            compose.onNodeWithText("Отправить").assertDoesNotExist()
            compose.onNodeWithText("SOS — нужна помощь").performClick()
            assertEquals(1, emergencyOpens.get())
            releaseTemporaryFailure.countDown()
            // This poll can only start after the resumed collector has processed the 500.
            compose.waitUntil(25_000) { settle(); permissionsRead.get() == 3 }
            awaitText("SOS — нужна помощь")
            compose.onNodeWithText("Детали поездки").assertDoesNotExist()
            releaseFreshHistory.countDown()
            awaitText(messageText)
            awaitText("Детали поездки")
            compose.runOnIdle { oldDetails() }
            assertEquals(Screen.TripChat, vm.screen.value)
            assertTrue(historyReads() >= 3)
        } finally {
            releaseDenial.countDown()
            releaseTemporaryFailure.countDown()
            releaseFreshHistory.countDown()
        }
    }
}
