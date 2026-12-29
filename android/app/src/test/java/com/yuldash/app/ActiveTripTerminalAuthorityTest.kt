package com.yuldash.app

import android.app.Application
import android.os.Looper
import android.os.SystemClock
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.SavedStateHandle
import com.yuldash.app.data.*
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import org.json.JSONObject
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
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

/** Actual parent/HTTP boundary, with one receipt response and no replacement authority DTO. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
internal class ActiveTripTerminalAuthorityTest : SnapshotWiringFixture() {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(false)
    private val roleHeld = CountDownLatch(1)
    private val releaseRole = CountDownLatch(1)
    private val receiptHeld = CountDownLatch(1)
    private val releaseReceipt = CountDownLatch(1)
    private val receiptCalls = AtomicInteger()

    private fun settle() {
        compose.mainClock.advanceTimeBy(50)
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        Snapshot.sendApplyNotifications()
    }

    private fun mount(vm: YuldashViewModel, onSos: () -> Unit = {}, onUnverifiedSos: (() -> Unit)? = null) {
        compose.mainClock.autoAdvance = true
        mounted.value = true
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                val session = ApiClient.sessionChanges.collectAsState(initial = ApiClient.queueSessionGeneration()).value
                if (mounted.value) GuardedActiveTripDestination(vm, session, emptyList(), null, false,
                    onBack = {}, onTripEnd = {}, onSos = onSos, onSupport = {}, onTrustedContacts = {}, onTripStopped = {},
                    onOpenReceipt = {}, currentReceiptBookingId = { 0 }, onUnverifiedSos = onUnverifiedSos)
            }
        }
    }

    /** Unit-only observation explicitly approved by Root: read this synthetic fixture's actual
     * history reference, then ask the production authority. Never mutate the map, manufacture a
     * permit/DTO, inspect auth fields or add a second receipt GET to obtain a different projection.
     */
    @Suppress("UNCHECKED_CAST")
    private fun actualHistory(): TripReceiptDto? = synchronized(OfflineTripSnapshots) {
        val field = OfflineTripSnapshots::class.java.getDeclaredField("histories").apply { isAccessible = true }
        (field.get(OfflineTripSnapshots) as Map<Int, Pair<TripReceiptDto, SnapshotOwner>>)[11]?.first
    }

    @After fun unmountTerminal() {
        releaseReceipt.countDown()
        releaseRole.countDown()
        compose.runOnIdle { mounted.value = false }
        compose.waitForIdle()
        InTransitCancels.clearForTest()
    }

    @Test fun receiptReplacesTerminalAuthorityAndKeepsCompletedHeaderAndRatingReachable(): Unit = runBlocking {
        // Network barriers outlive the unchanged 15s UI oracle and are always released in finally.
        ApiClient.testTimeoutMs = 45000
        handler = { request -> when (request.path) {
            "/bookings/11/commands/v1/trip-status" -> {
                assertEquals("POST", request.method)
                assertEquals("done", JSONObject(request.body.clone().readUtf8()).getString("status"))
                assertTrue(!request.getHeader("Idempotency-Key").isNullOrBlank())
                MockResponse().setBody("""{"id":11,"ride_id":33,"passenger_id":7,"status":"done"}""")
            }
            "/bookings/11/role" -> {
                roleHeld.countDown()
                check(releaseRole.await(30, TimeUnit.SECONDS))
                MockResponse().setBody(roleJson(status = "done").toString())
            }
            "/trips/11/receipt" -> {
                receiptCalls.incrementAndGet()
                receiptHeld.countDown()
                check(releaseReceipt.await(30, TimeUnit.SECONDS))
                MockResponse().setBody(receiptJson().toString())
            }
            "/bookings/11/tip" -> MockResponse().setBody("{\"already_thanked\":false}")
            "/bookings/11/messages" -> MockResponse().setBody("{\"items\":[]}")
            else -> defaultResponse(request)
        } }
        try {
            val details = ApiClient.getBookingDetails(11).getOrThrow()
            assertTrue(OfflineTripSnapshots.privateDetails(details))
            assertEquals("done", PassengerTripStatusApi.submit(11, PassengerTripStage.Done, ApiClient.queueSessionGeneration()).getOrThrow().bookingStatus)
            val terminalA = requireNotNull(OfflineTripSnapshots.terminal(11))
            val originalOwner = owner()
            assertEquals("done", terminalA.status)
            assertEquals("passenger", terminalA.role)
            assertFalse(OfflineTripSnapshots.allowsLive(11))
            assertNull(OfflineTripSnapshots.privatePass(11))
            assertNull(actualHistory())
            // Only the route is seeded, as in OfflineTripRestoreWiringTest; authority came from HTTP.
            val vm = YuldashViewModel(SavedStateHandle()).apply {
                activeBookingId.value = 11
                selectedRide.value = bookingLinkStubRide(11)
                screen.value = Screen.ActiveTrip
            }
            val originalRide = vm.selectedRide.value
            val revision = vm.privateNavigationRevision
            mount(vm)
            compose.waitUntil(15000) {
                settle()
                roleHeld.count == 0L && receiptHeld.count == 0L &&
                    compose.onAllNodesWithText("Поездка завершена").fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNodeWithText("Поездка завершена").assertIsDisplayed()
            assertSame(terminalA, OfflineTripSnapshots.terminal(11))
            assertNull(actualHistory())
            assertEquals(1, receiptCalls.get())
            println("TERMINAL_RECEIPT_PHASE beforeHeader=true receiptHeld=true live=false history=false")

            releaseReceipt.countDown()
            compose.waitUntil(15000) {
                settle()
                val current = OfflineTripSnapshots.terminal(11)
                current != null && current !== terminalA && actualHistory()?.let(OfflineTripSnapshots::allowsHistory) == true
            }
            val terminalB = requireNotNull(OfflineTripSnapshots.terminal(11))
            val history = requireNotNull(actualHistory())
            assertNotSame(terminalA, terminalB)
            assertEquals(terminalA.owner, terminalB.owner)
            assertEquals(terminalA.role, terminalB.role)
            assertEquals(terminalA.status, terminalB.status)
            assertEquals(terminalA.inTransit, terminalB.inTransit)
            assertEquals(terminalA.stamp, terminalB.stamp)
            assertTrue(terminalB.sequence > terminalA.sequence)
            assertNull(terminalB.roleEpoch)
            assertTrue(OfflineTripSnapshots.allowsHistory(history))
            assertEquals(originalOwner, owner())
            assertEquals(11, vm.activeBookingId.value)
            assertSame(originalRide, vm.selectedRide.value)
            assertEquals(revision, vm.privateNavigationRevision)
            assertEquals(Screen.ActiveTrip, vm.screen.value)
            assertNull(vm.pendingBookingNavigation.value)
            assertNull(vm.pendingScreenNavigation.value)
            assertNull(vm.pendingPublicRideNavigation.value)
            assertFalse(OfflineTripSnapshots.allowsLive(11))
            assertNull(OfflineTripSnapshots.privatePass(11))
            assertEquals(1, receiptCalls.get())
            println("TERMINAL_RECEIPT_PHASE sameTripState=true freshReceipt=${terminalB.sequence > terminalA.sequence} " +
                "history=${OfflineTripSnapshots.allowsHistory(history)} ownerCurrent=true routeCurrent=true live=false")

            compose.waitUntil(15000) {
                settle()
                compose.onAllNodesWithText("Поездка завершена").fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNodeWithText("Поездка завершена").assertIsDisplayed()
            compose.onNodeWithTag("rideshareCompletedList").performScrollToNode(hasTestTag("rideshareStar5"))
            compose.onNodeWithTag("rideshareStar5").assertIsDisplayed().performClick()
            compose.waitUntil(15000) { settle(); runCatching { compose.onNodeWithTag("rideshareRatingSubmit").assertIsEnabled() }.isSuccess }
            compose.onNodeWithTag("rideshareRatingSubmit").assertIsEnabled()
            assertTrue(OfflineTripSnapshots.allowsHistory(history))
            assertEquals(0, requests.count { it.method == "POST" && it.path == "/bookings/11/rate" })
        } finally {
            releaseReceipt.countDown()
            releaseRole.countDown()
        }
    }

    @Test fun revokedCancellationDoesNotRestoreOldPlateWithoutFreshDetails(): Unit = runBlocking {
        ApiClient.testTimeoutMs = 45000
        val denyRole = AtomicBoolean(false)
        val holdDetails = AtomicBoolean(false)
        val detailsRequested = CountDownLatch(1)
        val releaseDetails = CountDownLatch(1)
        val plate = "QA-plate"
        val newPlate = "QA-new-number"
        val help = "Поездку отменили в пути"
        fun cancelledDetails(vehiclePlate: String) = MockResponse().setBody(detailsJson(status = "cancelled")
            .put("cancelled_in_transit", true).put("driver_phone", "")
            .put("driver_plate", vehiclePlate).put("cancelled_car_remaining_ms", 60_000).toString())
        handler = { request -> when (request.path) {
            "/bookings/11/role" -> if (denyRole.get()) MockResponse().setResponseCode(403).setBody("{}")
                else MockResponse().setBody(roleJson(status = "cancelled")
                    .put("cancelled_in_transit", true).toString())
            "/bookings/11/details" -> if (holdDetails.get()) {
                detailsRequested.countDown()
                check(releaseDetails.await(30, TimeUnit.SECONDS))
                cancelledDetails(newPlate)
            } else cancelledDetails(plate)
            else -> defaultResponse(request)
        } }

        val vm = YuldashViewModel(SavedStateHandle()).apply {
            activeBookingId.value = 11
            selectedRide.value = bookingLinkStubRide(11)
            screen.value = Screen.ActiveTrip
        }
        val originalOwner = owner()
        try {
            mount(vm)
            compose.waitUntil(15000) {
                settle()
                compose.onAllNodesWithText(plate).fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNodeWithText(plate).performScrollTo().assertIsDisplayed()
            val generation = ApiClient.queueSessionGeneration()
            val previousAccess = requireNotNull(InTransitCancels.access(11, generation))

            denyRole.set(true)
            val denied = ApiClient.getTripState(11).exceptionOrNull()
            assertTrue(denied is ApiException && denied.status == 403)
            assertNull(OfflineTripSnapshots.terminal(11))
            compose.waitUntil(15000) {
                settle()
                compose.onAllNodesWithText(help).fetchSemanticsNodes().isEmpty()
            }
            compose.onAllNodesWithText(plate).assertCountEquals(0)
            assertEquals(originalOwner, owner())

            compose.runOnIdle {
                vm.navigateLocally { vm.screen.value = Screen.Home }
                mounted.value = false
            }
            compose.waitForIdle()
            holdDetails.set(true)
            denyRole.set(false)
            compose.runOnIdle {
                vm.navigateLocally { vm.screen.value = Screen.ActiveTrip }
                mounted.value = true
            }
            compose.waitUntil(15000) {
                settle()
                detailsRequested.count == 0L &&
                    OfflineTripSnapshots.terminal(11)?.inTransit == true &&
                    compose.onAllNodesWithText(help).fetchSemanticsNodes().isNotEmpty()
            }
            assertEquals(originalOwner, owner())
            assertEquals("passenger", OfflineTripSnapshots.terminal(11)?.role)
            compose.onNodeWithText(help).assertIsDisplayed()
            compose.onAllNodesWithText(plate).assertCountEquals(0)
            assertNotEquals(previousAccess, InTransitCancels.access(11, generation))
            InTransitCancels.record(11, generation, InTransitCar("QA-car", plate, SystemClock.elapsedRealtime() + 60_000L),
                "", previousAccess)
            val reopened = CancelledInTransitState(false)
            InTransitCancels.restoreInto(11, generation, reopened)
            assertFalse(reopened.car?.known == true)
            releaseDetails.countDown()
            compose.waitUntil(15000) {
                settle()
                compose.onAllNodesWithText(newPlate).fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNodeWithText(newPlate).performScrollTo().assertIsDisplayed()
            compose.onAllNodesWithText(plate).assertCountEquals(0)
        } finally {
            releaseDetails.countDown()
        }
    }

    @Test fun coldOfflineReentryAfterCancellationOffersOnlyUnverifiedSos(): Unit = runBlocking {
        tripStatus = "onboard"
        warm()
        val rolePath = "/bookings/11/role"
        handler = { request ->
            if (request.path == rolePath) MockResponse().setBody(
                roleJson(status = "cancelled").put("cancelled_in_transit", true).toString())
            else defaultResponse(request)
        }
        assertTrue(ApiClient.getTripState(11).getOrThrow().cancelledInTransit)
        assertTrue(OfflineTripSnapshots.terminal(11)?.inTransit == true)
        InTransitCancels.clearForTest()
        reopenAuthority()
        assertNull(OfflineTripSnapshots.terminal(11))
        assertNull(OfflineTripSnapshots.privatePass(11))
        server.shutdown()

        val vm = YuldashViewModel(SavedStateHandle()).apply {
            activeBookingId.value = 11
            selectedRide.value = bookingLinkStubRide(11)
            screen.value = Screen.ActiveTrip
        }
        var bookingSos = 0
        var genericSos = 0
        mount(vm, onSos = { bookingSos++ }, onUnverifiedSos = { genericSos++ })
        compose.waitUntil(15_000) {
            settle()
            compose.onAllNodesWithText("Повторить загрузку данных").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onAllNodesWithText("QA-plate").assertCountEquals(0)
        compose.onAllNodesWithText("Поездку отменили в пути").assertCountEquals(0)
        compose.onNodeWithText("SOS — нужна помощь").performScrollTo().assertIsDisplayed().performClick()
        assertEquals(1, genericSos)
        assertEquals(0, bookingSos)
    }
}
