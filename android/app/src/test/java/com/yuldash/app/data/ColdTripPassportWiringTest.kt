package com.yuldash.app.data

import android.app.Application
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.withTimeout
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.After
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.util.concurrent.CountDownLatch
import java.util.concurrent.FutureTask
import java.util.concurrent.atomic.AtomicReference
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
internal class ColdTripPassportWiringTest : SnapshotWiringFixture() {
    private var passPlain = MemoryDiskPreferences()
    private var passSecure = MemoryDiskPreferences()

    @Before fun installColdPassStores() {
        tripStatus = "confirmed"
        TripPassStore.initStores(passPlain, passSecure)
    }

    @After fun drainColdBackgroundJobs() = runBlocking {
        val roots = listOf(ApiClient to "bg", OfflineTripSnapshots to "jobs").map { (owner, name) ->
            val scope = owner.javaClass.getDeclaredField(name).apply { isAccessible = true }.get(owner) as kotlinx.coroutines.CoroutineScope
            requireNotNull(scope.coroutineContext[kotlinx.coroutines.Job])
        }
        withTimeout(5000) {
            while (true) {
                val children = roots.flatMap { it.children.toList() }
                if (children.isEmpty()) break
                children.forEach { it.join() }
            }
        }
    }

    private suspend fun saveCold(): TripPass {
        OfflineTripSnapshots.init(context)
        val details = ApiClient.getBookingDetails(11).getOrThrow()
        assertTrue(OfflineTripSnapshots.privateDetails(details))
        assertEquals("4821", ApiClient.getBoardingCode(11).getOrThrow())
        val pass = requireNotNull(OfflineTripSnapshots.privatePass(11))
        assertEquals(SnapshotPersistence.COMMITTED, OfflineTripSnapshots.saveColdPassport(context, pass,
            expectedGeneration = ApiClient.queueSessionGeneration()))
        return pass
    }

    private fun reopenCold(secureAvailable: Boolean = true) {
        val previous = owner()
        reopenAuthority()
        passPlain = passPlain.restarted()
        passSecure = passSecure.restarted()
        TripPassStore.initStores(passPlain, if (secureAvailable) passSecure else null)
        OfflineTripSnapshots.init(context)
        assertEquals(previous, owner())
    }

    @Test fun newGateAndProcessRestoresOfflineWithoutLivePrivateOrNetwork() = runBlocking {
        val saved = saveCold()
        reopenCold()
        server.shutdown()
        val calls = requests.size
        val restored = requireNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        assertEquals(saved.toJson().toString(), restored.pass.toJson().toString())
        assertTrue(OfflineTripSnapshots.canDrawCold(restored))
        assertFalse(OfflineTripSnapshots.allowsLive(11))
        assertNull(OfflineTripSnapshots.privatePass(11))
        assertNull(TripPassStore.load(context, 11))
        assertNull(OfflineTripSnapshots.load(owner(), 11))
        assertEquals("Cold restore must not issue GET, CODE, status or POST requests", calls, requests.size)
        assertTrue(requests.all { it.method == "GET" })
    }

    @Test fun lostShortfallCancellationHidesOldPassportAcrossRestartWithoutNetwork() = runBlocking {
        BookingDecisionApi.init(MemoryDiskPreferences())
        handler = { request ->
            when (request.path) {
                "/bookings/11/details" -> MockResponse().setBody(detailsJson(status = "confirmed").put("onboard_at", JSONObject.NULL).toString())
                "/bookings/11/role" -> MockResponse().setBody(roleJson(status = "confirmed").put("driver_phase", "").put("onboard_at", JSONObject.NULL).toString())
                "/bookings/11/detour/shortfall/cancel-preview" ->
                    MockResponse().setBody(JSONObject().put("consequence", "no_penalty").put("terms_key", "b".repeat(64)).toString())
                "/bookings/11/commands/v1/cancel-detour-shortfall" ->
                    MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
                else -> defaultResponse(request)
            }
        }
        saveCold()
        val previouslyOpened = requireNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        val generation = ApiClient.queueSessionGeneration()
        val preview = BookingDecisionApi.preparePassengerCancellation(generation, 11, "confirmed", shortfall = true).getOrThrow()

        assertTrue(BookingDecisionApi.cancelPassenger(generation, preview, "").isFailure)
        val pending = BookingDecisionApi.pending(generation, passenger = true).getOrThrow().single()
        val sends = requests.filter { it.path == "/bookings/11/commands/v1/cancel-detour-shortfall" }
        assertEquals(1, sends.size)
        assertEquals(pending.key, sends.single().getHeader("Idempotency-Key"))
        assertFalse(OfflineTripSnapshots.canDrawCold(previouslyOpened))
        assertNull(OfflineTripSnapshots.privatePass(11))

        reopenCold()
        val requestsBefore = requests.size
        assertTrue(OfflineTripSnapshots.coldPassport.privateCommandHeld(owner(), 11))
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        assertNull(OfflineTripSnapshots.privatePass(11))
        val differentKey = "cmd1_3e8c588a-a943-4977-b011-5a6b63160219"
        assertFalse(OfflineTripSnapshots.coldPassport.setPrivateCommandHold(requireNotNull(OfflineTripSnapshots.ticket()), 11,
            differentKey, held = false))
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        assertEquals(requestsBefore, requests.size)

        handler = { request ->
            if (request.path == "/command-intents/" + pending.key) MockResponse().setBody(
                """{"state":"applied","scope":"booking.detour_shortfall_cancel","ref_kind":"booking","ref_id":11,"current":{"id":11,"ride_id":33,"passenger_id":7,"status":"cancelled","cancel_reason":"detour_shortfall"}}""",
            ) else defaultResponse(request)
        }
        val recovered = BookingDecisionApi.check(generation, pending, close = false).getOrThrow()
        assertEquals("cancelled", recovered.bookingStatus)
        assertFalse(OfflineTripSnapshots.coldPassport.privateCommandHeld(owner(), 11))
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        assertTrue(BookingDecisionApi.pending(generation, passenger = true).getOrThrow().isEmpty())
    }

    @Test fun shortfallCancellingNeverPostsWhenThePassportHoldCannotReachDisk() = runBlocking {
        BookingDecisionApi.init(MemoryDiskPreferences())
        handler = { request ->
            when (request.path) {
                "/bookings/11/role" -> MockResponse().setBody(roleJson(status = "confirmed").toString())
                "/bookings/11/detour/shortfall/cancel-preview" ->
                    MockResponse().setBody(JSONObject().put("consequence", "no_penalty").put("terms_key", "b".repeat(64)).toString())
                else -> defaultResponse(request)
            }
        }
        saveCold()
        val saved = requireNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        meta.failWriteOf = SNAPSHOT_BARRIERS_KEY
        val generation = ApiClient.queueSessionGeneration()
        val preview = BookingDecisionApi.preparePassengerCancellation(generation, 11, "confirmed", shortfall = true).getOrThrow()

        val failure = BookingDecisionApi.cancelPassenger(generation, preview, "").exceptionOrNull() as BookingDecisionFailure
        assertEquals(CommandIntent.Problem.Storage, failure.problem)
        assertFalse(requests.any { it.method == "POST" })
        assertTrue(OfflineTripSnapshots.coldPassport.privateCommandHeld(owner(), 11))
        assertFalse(OfflineTripSnapshots.canDrawCold(saved))
        meta.failWriteOf = null
        reopenCold()
        assertTrue(BookingDecisionApi.pending(generation, passenger = true).getOrThrow().isNotEmpty())
        assertFalse(requests.any { it.method == "POST" })
    }

    @Test fun releaseAfterNoEffectRequiresFreshPassport() = runBlocking {
        saveCold()
        val ticket = requireNotNull(OfflineTripSnapshots.ticket())
        val command = "cmd1_5ded0c03-f554-4585-a7f9-6ea3a387327d"
        assertTrue(OfflineTripSnapshots.coldPassport.setPrivateCommandHold(ticket, 11, command, held = true))
        assertTrue(OfflineTripSnapshots.coldPassport.setPrivateCommandHold(ticket, 11, command, held = false))
        reopenCold()

        assertFalse(OfflineTripSnapshots.coldPassport.privateCommandHeld(owner(), 11))
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        saveCold()
        assertNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    @Test fun unchangedRoleKeepsColdGrantAfterReopen() = runBlocking {
        handler = { request ->
            if (request.path?.endsWith("/role") == true) {
                MockResponse().setBody(roleJson().put("driver_phase", "").toString())
            } else defaultResponse(request)
        }
        saveCold()
        assertTrue(ApiClient.getTripStateForNavigation(11).result.isSuccess)
        val raw = secure.restarted().getString(owner().namespace, null)
        assertTrue(JSONObject(requireNotNull(raw)).getJSONObject("records").getJSONObject("11").has("cold_grant"))
        reopenCold()
        assertNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    @Test fun boardingRoleScrubsDurableCodeAndLateResponseCannotRestoreIt() = runBlocking {
        val unboarded = saveCold()
        val codeRequested = CountDownLatch(1)
        val releaseCode = CountDownLatch(1)
        ApiClient.testTimeoutMs = 8_000
        handler = { request ->
            if (request.path == "/bookings/11/boarding-code") {
                codeRequested.countDown()
                check(releaseCode.await(8, TimeUnit.SECONDS))
            }
            defaultResponse(request)
        }
        val late = async(Dispatchers.IO) { ApiClient.getBoardingCode(11) }
        try {
            assertTrue(codeRequested.await(5, TimeUnit.SECONDS))
            tripStatus = "onboard"
            assertEquals("onboard", ApiClient.getTripState(11).getOrThrow().status)
            assertNull(OfflineTripSnapshots.currentBoardingCode(11))
            assertEquals(unboarded.copy(boardingCode = ""), TripPassAuthorityFixture.durable(passSecure, 11))
            assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        } finally {
            releaseCode.countDown()
        }
        assertTrue(late.await().isFailure)

        ApiClient.getBookingDetails(11).getOrThrow()
        val current = requireNotNull(OfflineTripSnapshots.privatePass(11))
        assertEquals(SnapshotPersistence.COMMITTED, OfflineTripSnapshots.saveColdPassport(context, current))
        reopenCold()
        server.shutdown()
        val saved = requireNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        assertEquals("", saved.pass.boardingCode)
        assertEquals(unboarded.fromCity to unboarded.toCity, saved.pass.fromCity to saved.pass.toCity)
        assertEquals(unboarded.driverPlate, saved.pass.driverPlate)
        assertEquals(unboarded.driverPhone, saved.pass.driverPhone)
        assertTrue(OfflineTripSnapshots.canDrawCold(saved))
    }

    private fun onboardBookingList(onboardAt: String? = epoch): MockResponse {
        val item = JSONObject().put("id", 11).put("ride_id", 33).put("status", "onboard")
        onboardAt?.let { item.put("onboard_at", it) }
        return MockResponse().setBody(JSONObject().put("items", JSONArray().put(item)).toString())
    }

    @Test fun onboardBookingListScrubsCodeAndLateReadsCannotRestoreIt() = runBlocking {
        val old = saveCold()
        val readsStarted = CountDownLatch(2)
        val releaseReads = CountDownLatch(1)
        ApiClient.testTimeoutMs = 8_000
        handler = { request ->
            when (request.path) {
                "/bookings/mine" -> onboardBookingList()
                else -> {
                    val stale = defaultResponse(request)
                    readsStarted.countDown()
                    check(releaseReads.await(8, TimeUnit.SECONDS))
                    stale
                }
            }
        }
        val lateCode = async(Dispatchers.IO) { ApiClient.getBoardingCode(11) }
        val lateDetails = async(Dispatchers.IO) { ApiClient.getBookingDetails(11) }
        try {
            assertTrue(readsStarted.await(5, TimeUnit.SECONDS))
            tripStatus = "onboard"
            val listed = ApiClient.getMyBookingsDetailed().getOrThrow().single()
            assertEquals(11, listed.id)
            assertEquals(33, listed.rideId)
            assertEquals("onboard", listed.status)
            assertNull(OfflineTripSnapshots.currentBoardingCode(11))
            assertEquals(old.copy(boardingCode = ""), TripPassAuthorityFixture.durable(passSecure, 11))
            assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        } finally {
            releaseReads.countDown()
        }
        assertTrue(lateCode.await().isFailure)
        assertTrue(lateDetails.await().isFailure)
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        assertEquals("", TripPassAuthorityFixture.durable(passSecure, 11)?.boardingCode)

        handler = { request ->
            if (request.path == "/bookings/mine") onboardBookingList() else defaultResponse(request)
        }
        assertEquals("onboard", ApiClient.getBookingDetails(11).getOrThrow().status)
        val pass = requireNotNull(OfflineTripSnapshots.privatePass(11))
        assertEquals(SnapshotPersistence.COMMITTED, OfflineTripSnapshots.saveColdPassport(context, pass))
        val fresh = requireNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        assertEquals(old.copy(boardingCode = "", savedAt = fresh.pass.savedAt), fresh.pass)
        repeat(2) { ApiClient.getMyBookingsDetailed().getOrThrow() }
        assertTrue(OfflineTripSnapshots.canDrawCold(fresh))
        reopenCold()
        assertEquals(fresh.pass, OfflineTripSnapshots.loadColdPassport(owner(), 11)?.pass)
    }

    @Test fun repeatedOnboardBookingListRetriesFailedSecureCleanupAfterReopen() = runBlocking {
        val old = saveCold()
        handler = { request ->
            if (request.path == "/bookings/mine") onboardBookingList() else defaultResponse(request)
        }
        passSecure.failWriteOf = "pass_11"
        try {
            ApiClient.getMyBookingsDetailed().getOrThrow()
            assertEquals(old, TripPassAuthorityFixture.durable(passSecure, 11))
            assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        } finally {
            passSecure.failWriteOf = null
        }
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        ApiClient.getMyBookingsDetailed().getOrThrow()
        assertEquals(old.copy(boardingCode = ""), TripPassAuthorityFixture.durable(passSecure, 11))
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    @Test fun oldOnboardBookingListKeepsCorrectedPassportAfterReopen() = runBlocking {
        saveCold()
        tripStatus = "onboard"
        ApiClient.getBookingDetails(11).getOrThrow()
        tripStatus = "confirmed"
        handler = { request ->
            when (request.path) {
                "/bookings/mine" -> onboardBookingList()
                "/bookings/11/details" -> MockResponse().setBody(detailsJson()
                    .put("boarding_undo_confirmed_id", "qa-correction")
                    .put("boarding_undo_onboard_at", epoch).toString())
                else -> defaultResponse(request)
            }
        }
        val corrected = saveCold()
        assertEquals("4821", corrected.boardingCode)
        ApiClient.getMyBookingsDetailed().getOrThrow()
        assertEquals(corrected, OfflineTripSnapshots.loadColdPassport(owner(), 11)?.pass)
        reopenCold()
        ApiClient.getMyBookingsDetailed().getOrThrow()
        assertEquals(corrected, TripPassAuthorityFixture.durable(passSecure, 11))
        assertEquals(corrected, OfflineTripSnapshots.loadColdPassport(owner(), 11)?.pass)
    }

    @Test fun onboardBookingListWithoutTimeRevokesUntilFreshDetails() = runBlocking {
        val old = saveCold()
        handler = { request ->
            if (request.path == "/bookings/mine") onboardBookingList(onboardAt = null) else defaultResponse(request)
        }
        ApiClient.getMyBookingsDetailed().getOrThrow()
        assertNull(OfflineTripSnapshots.currentBoardingCode(11))
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        // Fresh confirmed DETAILS can authorize the code again without a correction receipt.
        val restored = saveCold()
        assertEquals(old.copy(savedAt = restored.savedAt), restored)
    }

    @Test fun lateOnboardBookingListWithoutTimeCannotRevokeNewerPassport() = runBlocking {
        saveCold()
        val listStarted = CountDownLatch(1)
        val releaseList = CountDownLatch(1)
        ApiClient.testTimeoutMs = 8_000
        handler = { request ->
            when (request.path) {
                "/bookings/mine" -> {
                    listStarted.countDown()
                    check(releaseList.await(8, TimeUnit.SECONDS))
                    onboardBookingList(onboardAt = null)
                }
                "/bookings/11/details" -> MockResponse().setBody(detailsJson(marker = "new-revision").toString())
                else -> defaultResponse(request)
            }
        }
        val lateList = async(Dispatchers.IO) { ApiClient.getMyBookingsDetailed() }
        val fresh = try {
            assertTrue(listStarted.await(5, TimeUnit.SECONDS))
            saveCold()
        } finally {
            releaseList.countDown()
        }
        lateList.await().getOrThrow()
        assertEquals(fresh, TripPassAuthorityFixture.durable(passSecure, 11))
        reopenCold()
        assertEquals(fresh, OfflineTripSnapshots.loadColdPassport(owner(), 11)?.pass)
    }

    @Test fun failedCodeCleanupClosesColdCopyAcrossRestartUntilFreshRead() = runBlocking {
        val old = saveCold()
        passSecure.failWriteOf = "pass_11"
        try {
            tripStatus = "onboard"
            assertEquals("onboard", ApiClient.getTripState(11).getOrThrow().status)
            assertEquals(old, TripPassAuthorityFixture.durable(passSecure, 11))
            assertNull(OfflineTripSnapshots.currentBoardingCode(11))
            assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        } finally {
            passSecure.failWriteOf = null
        }
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))

        // The saved ROLE has a phase, which the DETAILS endpoint does not provide.
        assertEquals("arriving", ApiClient.getTripState(11).getOrThrow().driverPhase)
        ApiClient.getBookingDetails(11).getOrThrow()
        val current = requireNotNull(OfflineTripSnapshots.privatePass(11))
        assertEquals(SnapshotPersistence.COMMITTED, OfflineTripSnapshots.saveColdPassport(context, current))
        assertEquals("", TripPassAuthorityFixture.durable(passSecure, 11)?.boardingCode)
        assertEquals("", OfflineTripSnapshots.loadColdPassport(owner(), 11)?.pass?.boardingCode)
    }

    @Test fun cancellationAfterAcceptedDetailsLeavesDurableDenial() = runBlocking {
        saveCold()
        val previous = requireNotNull(OfflineTripSnapshots.projection(11)).proof.request.ticket.sequence
        val field = OfflineTripSnapshots::class.java.getDeclaredField("diskAccess").apply { isAccessible = true }
        val mutex = field.get(OfflineTripSnapshots) as kotlinx.coroutines.sync.Mutex
        mutex.lock()
        var accepted = previous
        val request = async { ApiClient.getBookingDetails(11) }
        try {
            withTimeout(5000) {
                while (requireNotNull(OfflineTripSnapshots.projection(11)).proof.request.ticket.sequence == previous) {
                    delay(5)
                }
            }
            accepted = requireNotNull(OfflineTripSnapshots.projection(11)).proof.request.ticket.sequence
            request.cancel()
        } finally {
            mutex.unlock()
        }
        runCatching { request.await() }
        assertTrue(accepted > previous)
        val raw = secure.restarted().getString(owner().namespace, null)
        val record = JSONObject(requireNotNull(raw)).getJSONObject("records").getJSONObject("11")
        assertFalse(record.has("cold_grant"))
        assertNotNull(SnapshotPreferencesDisk(meta, secure).barrier(owner().barrier("cold-booking", 11)))
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    private fun diskAccessMutex(): kotlinx.coroutines.sync.Mutex {
        val field = OfflineTripSnapshots::class.java.getDeclaredField("diskAccess").apply { isAccessible = true }
        return field.get(OfflineTripSnapshots) as kotlinx.coroutines.sync.Mutex
    }

    private suspend fun expectRevocationBlocksNewRestore(
        originalOwner: SnapshotOwner, operation: kotlinx.coroutines.Deferred<*>, mutex: kotlinx.coroutines.sync.Mutex, reopen: Boolean,
    ) {
        try {
            withTimeout(5000) {
                while (OfflineTripSnapshots.gate.beginColdRestore(originalOwner, 11) != null) delay(5)
            }
            assertNull(OfflineTripSnapshots.gate.beginColdRestore(originalOwner, 11))
        } finally {
            mutex.unlock()
        }
        runCatching { operation.await() }
        val raw = SnapshotPreferencesDisk(meta, secure).read(originalOwner.namespace)
        val record = raw?.let { JSONObject(it).getJSONObject("records").optJSONObject("11") }
        assertTrue(record == null || !record.has("cold_grant"))
        if (reopen) {
            reopenCold()
            assertNull(OfflineTripSnapshots.loadColdPassport(originalOwner, 11))
        } else {
            assertNull(OfflineTripSnapshots.gate.beginColdRestore(originalOwner, 11))
        }
    }

    @Test fun pendingDetailsBlockNewRestoreBeforeDurableWrite() = runBlocking {
        saveCold()
        handler = { request ->
            if (request.path?.endsWith("/details") == true) {
                MockResponse().setBody(detailsJson(status = "pending").toString())
            } else defaultResponse(request)
        }
        val originalOwner = owner()
        val mutex = diskAccessMutex().apply { lock() }
        val operation = async { ApiClient.getBookingDetails(11) }
        expectRevocationBlocksNewRestore(originalOwner, operation, mutex, reopen = true)
    }

    @Test fun unauthorizedBlockNewRestoreBeforeDurableWrite() = runBlocking {
        saveCold()
        handler = { MockResponse().setResponseCode(401).setBody("{}") }
        val originalOwner = owner()
        val mutex = diskAccessMutex().apply { lock() }
        val operation = async { ApiClient.getBookingDetails(11) }
        expectRevocationBlocksNewRestore(originalOwner, operation, mutex, reopen = false)
    }

    @Test fun privateMutationBlockNewRestoreBeforeDurableWrite() = runBlocking {
        handler = { request ->
            if (request.path == "/bookings/11/meeting-point") MockResponse().setBody("{}") else defaultResponse(request)
        }
        saveCold()
        val originalOwner = owner()
        val mutex = diskAccessMutex().apply { lock() }
        val operation = async { ApiClient.proposeMeetingPoint(11, "pickup", MeetingPointInput(clear = true), baseVersion = 2) }
        expectRevocationBlocksNewRestore(originalOwner, operation, mutex, reopen = true)
    }

    @Test fun privateMutationBetweenObserveAndGrantLastCannotClearDenial() = runBlocking {
        OfflineTripSnapshots.init(context)
        val details = ApiClient.getBookingDetails(11).getOrThrow()
        assertTrue(OfflineTripSnapshots.privateDetails(details))
        assertEquals("4821", ApiClient.getBoardingCode(11).getOrThrow())
        val projection = requireNotNull(OfflineTripSnapshots.projection(11))
        val permit = requireNotNull(projection.permit)
        val state = requireNotNull(permit.input)
        val pass = requireNotNull(OfflineTripSnapshots.privatePass(11))
        val receipt = requireNotNull(TripPassStore.commitSecure(context, pass, projection.fingerprint,
            retryMigration = false, expectedGeneration = ApiClient.queueSessionGeneration()))
        val repository = OfflineTripSnapshots::class.java.getDeclaredField("repository").apply { isAccessible = true }
            .get(OfflineTripSnapshots) as OfflineTripSnapshotRepository
        val route = SnapshotRoute(details.fromCity, details.toCity, details.departAt,
            details.pickupStop, details.dropoffStop, details.rideHasStops)
        assertEquals(SnapshotPersistence.COMMITTED, repository.beginColdSave(permit, state, details.rideId, route,
            "blocked:" + snapshotHash("pending-grant-race")))
        assertEquals(SnapshotPersistence.COMMITTED, repository.observe(permit.ticket, 11,
            state, details.rideId, route, permit = permit, coldSave = true))
        handler = { request ->
            if (request.path == "/bookings/11/meeting-point") MockResponse().setBody("{}") else defaultResponse(request)
        }
        val originalOwner = owner()
        val mutex = diskAccessMutex().apply { lock() }
        val operation = async { ApiClient.proposeMeetingPoint(11, "pickup", MeetingPointInput(clear = true), baseVersion = 2) }
        try {
            withTimeout(5000) {
                while (OfflineTripSnapshots.projection(11) != null) delay(5)
            }
            assertEquals(SnapshotPersistence.STALE, repository.commitColdGrant(permit,
                projection.proof.request.ticket, receipt, state, details.rideId, route))
            assertNull(OfflineTripSnapshots.gate.beginColdRestore(originalOwner, 11))
        } finally {
            mutex.unlock()
        }
        assertTrue(operation.await().isSuccess)
        assertNotNull(SnapshotPreferencesDisk(meta, secure).barrier(originalOwner.barrier("cold-booking", 11)))
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(originalOwner, 11))
    }

    @Test fun networkFailureKeepsColdGrantForFallbackWithoutLiveAccess() = runBlocking {
        saveCold()
        reopenCold()
        server.shutdown()
        val read = ApiClient.getTripStateForNavigation(11)
        assertTrue(read.result.isFailure)
        assertTrue(read.fallbackAllowed)
        val restored = requireNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        assertTrue(OfflineTripSnapshots.canDrawCold(restored))
        assertFalse(OfflineTripSnapshots.allowsLive(11))
        assertNull(OfflineTripSnapshots.privatePass(11))
    }

    @Test fun cancelledContinuationAndDrawExpiryLeaveDurableDeny() = runBlocking {
        OfflineTripSnapshots.init(context)
        ApiClient.getBookingDetails(11).getOrThrow()
        ApiClient.getBoardingCode(11).getOrThrow()
        val cancelled = requireNotNull(OfflineTripSnapshots.privatePass(11))
        var checks = 0
        assertEquals(SnapshotPersistence.STALE, OfflineTripSnapshots.saveColdPassport(context, cancelled,
            shouldContinue = { ++checks == 1 }))
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))

        saveCold()
        reopenCold()
        val restored = requireNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        clock = SnapshotClock(3, 1000 + OfflineTripSnapshotPolicy.MAX_AGE_MS,
            1000 + OfflineTripSnapshotPolicy.MAX_AGE_MS, 1000 + OfflineTripSnapshotPolicy.MAX_AGE_MS)
        assertFalse(OfflineTripSnapshots.canDrawCold(restored))
        kotlinx.coroutines.withTimeout(5000) {
            while (SnapshotPreferencesDisk(meta, secure).barrier(owner().barrier("cold-booking", 11)) == null) {
                kotlinx.coroutines.delay(10)
            }
        }
        clock = SnapshotClock(3, 1000, 1000, 1000)
        assertFalse(OfflineTripSnapshots.canDrawCold(restored))
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    @Test fun hidingCancelsHeldDetailsAndPreventsItsRefresh() = runBlocking {
        OfflineTripSnapshots.init(context)
        installRefresh()
        val entered = CompletableDeferred<Unit>()
        val release = CountDownLatch(1)
        handler = { request ->
            if (request.path == "/bookings/11/details") {
                entered.complete(Unit)
                check(release.await(5, TimeUnit.SECONDS))
                MockResponse().setResponseCode(401).setBody("{}")
            } else defaultResponse(request)
        }
        ApiClient.testTimeoutMs = 5000
        val origin = owner()
        val navigation = TripNavigationReadGate()
        val result = async { runCatching { OfflineTripSnapshotHooks.details(11, origin.generation, navigation) } }
        try {
            withTimeout(5000) { entered.await() }
            navigation.hide(origin, 11)
            // Cancellation, not a late HTTP denial, finishes the read while the reply is held.
            assertTrue(withTimeout(2000) { result.await() }.exceptionOrNull() is CancellationException)
        } finally {
            release.countDown()
        }
        assertEquals(1, requests.count { it.path == "/bookings/11/details" })
        assertTrue(requests.none { it.path == "/auth/refresh" })
        assertNull(OfflineTripSnapshots.projection(11))
        assertFalse(OfflineTripSnapshots.allowsLive(11))
    }

    @Test fun parentResponseParsedBeforeHideCannotPublishAfterIt() = runBlocking {
        saveCold()
        val entered = CompletableDeferred<Unit>()
        val release = CountDownLatch(1)
        val navigation = TripNavigationReadGate()
        val origin = owner()
        ApiClient.testTrace = { line ->
            if (line == "ВЫШЛИ из вызова GET /bookings/11/details успешно (код 200)") {
                entered.complete(Unit)
                check(release.await(5, TimeUnit.SECONDS))
            }
        }
        try {
            val result = async { runCatching { OfflineTripSnapshotHooks.details(11, origin.generation, navigation) } }
            try {
                withTimeout(5000) { entered.await() }
                navigation.hide(origin, 11)
            } finally {
                release.countDown()
            }
            assertTrue(result.await().exceptionOrNull() is CancellationException)
            assertNull(OfflineTripSnapshots.projection(11))
            assertFalse(OfflineTripSnapshots.allowsLive(11))
        } finally {
            ApiClient.testTrace = null
        }
    }

    @Test fun cancellationWhileWritingGrantStillReportsItsCommit() = runBlocking {
        OfflineTripSnapshots.init(context)
        ApiClient.getBookingDetails(11).getOrThrow()
        ApiClient.getBoardingCode(11).getOrThrow()
        val pass = requireNotNull(OfflineTripSnapshots.privatePass(11))
        val namespace = owner().namespace
        val grantWriteStarted = CompletableDeferred<Unit>()
        val releaseGrantWrite = CountDownLatch(1)
        secureFault.reject = { changes ->
            if (changes[namespace]?.contains("\"cold_grant\"") == true) {
                grantWriteStarted.complete(Unit)
                !releaseGrantWrite.await(5, TimeUnit.SECONDS)
            } else false
        }
        secureFault.armed = true
        val save = launch { OfflineTripSnapshots.saveColdPassport(context, pass) }
        try {
            withTimeout(5000) { grantWriteStarted.await() }
            save.cancel()
        } finally {
            releaseGrantWrite.countDown()
        }
        save.join()
        assertTrue(save.isCancelled)
        assertEquals(SnapshotPersistence.COMMITTED, OfflineTripSnapshots.persistence.value)
        secureFault.armed = false
        reopenCold()
        assertNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    @Test fun warmBytesWithoutGrantRemainProcessOnly() = runBlocking {
        warm()
        reopenCold()
        assertNotNull(TripPassAuthorityFixture.durable(passSecure, 11))
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    @Test fun missingSecureStoreCannotUsePlaintextFallback() = runBlocking {
        OfflineTripSnapshots.init(context)
        ApiClient.getBookingDetails(11).getOrThrow()
        ApiClient.getBoardingCode(11).getOrThrow()
        val pass = requireNotNull(OfflineTripSnapshots.privatePass(11))
        passPlain.edit().putString("pass_11", pass.toJson().toString()).commit()
        TripPassStore.initStores(passPlain, null)
        assertEquals(SnapshotPersistence.DURABLY_BLOCKED, OfflineTripSnapshots.saveColdPassport(context, pass))
        reopenCold(secureAvailable = false)
        assertTrue(passPlain.contains("pass_11"))
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    @Test fun failedSecureCommitNeverWritesGrantOrClaimsCommitted() = runBlocking {
        OfflineTripSnapshots.init(context)
        ApiClient.getBookingDetails(11).getOrThrow()
        ApiClient.getBoardingCode(11).getOrThrow()
        val pass = requireNotNull(OfflineTripSnapshots.privatePass(11))
        passSecure.failWriteOf = "pass_11"
        try {
            assertEquals(SnapshotPersistence.DURABLY_BLOCKED, OfflineTripSnapshots.saveColdPassport(context, pass))
            assertNull(TripPassAuthorityFixture.durable(passSecure, 11))
            val raw = secure.restarted().getString(owner().namespace, null)
            assertTrue(raw == null || !raw.contains("cold_grant"))
        } finally {
            passSecure.failWriteOf = null
        }
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    @Test fun compatibleRolePollBetweenCodeAndSaveKeepsColdGrant() = runBlocking {
        OfflineTripSnapshots.init(context)
        val first = ApiClient.getTripState(11).getOrThrow()
        ApiClient.getBookingDetails(11).getOrThrow()
        assertEquals("4821", ApiClient.getBoardingCode(11).getOrThrow())
        val pass = requireNotNull(OfflineTripSnapshots.privatePass(11))
        val second = ApiClient.getTripState(11).getOrThrow()
        assertEquals(first, second)
        assertEquals("4821", OfflineTripSnapshots.currentBoardingCode(11))
        assertEquals(SnapshotPersistence.COMMITTED, OfflineTripSnapshots.saveColdPassport(context, pass))
        reopenCold()
        assertEquals("4821", OfflineTripSnapshots.loadColdPassport(owner(), 11)?.pass?.boardingCode)
    }

    @Test fun newDetailsBlankPrivatePostAndRemovalRevokeDurably() = runBlocking {
        saveCold()
        ApiClient.getBookingDetails(11).getOrThrow()
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))

        saveCold()
        handler = { request ->
            if (request.path?.endsWith("/boarding-code") == true) {
                MockResponse().setBody("{\"code\":\"\"}")
            } else defaultResponse(request)
        }
        assertTrue(ApiClient.getBoardingCode(11).isFailure)
        assertEquals(SnapshotPersistence.COMMITTED, OfflineTripSnapshots.persistence.value)
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))

        handler = ::defaultResponse
        saveCold()
        handler = { request ->
            if (request.path == "/bookings/11/meeting-point") MockResponse().setBody("{}")
            else defaultResponse(request)
        }
        assertTrue(ApiClient.proposeMeetingPoint(11, "pickup", MeetingPointInput(clear = true), baseVersion = 2).isSuccess)
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))

        handler = ::defaultResponse
        saveCold()
        assertEquals(TripPassStore.RemovalResult.CLEARED,
            TripPassStore.requestRemoval(context, 11, expectedGeneration = ApiClient.queueSessionGeneration()))
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        assertNull(TripPassAuthorityFixture.durable(passSecure, 11))
    }

    @Test fun driverCodeNeverCreatesColdGrant() = runBlocking {
        handler = { request ->
            if (request.path?.endsWith("/details") == true) {
                MockResponse().setBody(detailsJson(role = "driver").toString())
            } else defaultResponse(request)
        }
        OfflineTripSnapshots.init(context)
        val details = ApiClient.getBookingDetails(11).getOrThrow()
        val code = ApiClient.getBoardingCode(11).getOrThrow()
        val forged = tripPassFromDetails(details).copy(boardingCode = code)
        assertEquals(SnapshotPersistence.STALE, OfflineTripSnapshots.saveColdPassport(context, forged))
        assertNull(TripPassAuthorityFixture.durable(passSecure, 11))
    }

    @Test fun corruptSecureCandidateCannotRestoreGrant() = runBlocking {
        val saved = saveCold()
        passSecure.edit().putString("pass_11", saved.toJson().put("unexpected", true).toString()).commit()
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    @Test fun removalWaitingForAuthorityCannotRevokeReplacementSessionOfSameUser() = runBlocking {
        saveCold()
        val previous = owner()
        val gate = OfflineTripSnapshots.gate
        val removal = FutureTask {
            TripPassStore.requestRemoval(context, 11, expectedGeneration = previous.generation)
        }
        val worker = Thread(removal, "cold-pass-old-removal").apply { isDaemon = true }

        // The first gate entry happens after reading the old session. Publish a new login
        // before the delayed removal thread can obtain a ticket.
        val originalEpoch = synchronized(gate) {
            worker.start()
            val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5)
            while (worker.state != Thread.State.BLOCKED && !removal.isDone && System.nanoTime() < deadline) {
                Thread.sleep(2)
            }
            assertTrue(worker.stackTrace.any { it.className == gate.javaClass.name && it.methodName == "ticket" })
            ApiClient.saveToken(jwt(previous.userId, "replacement"))
            assertEquals(previous.userId, owner().userId)
            assertNotEquals(previous.generation, owner().generation)
            gate.coldEpoch(owner(), 11)
        }

        assertEquals(TripPassStore.RemovalResult.NOT_SAVED, removal.get(5, TimeUnit.SECONDS))
        assertEquals(originalEpoch, gate.coldEpoch(owner(), 11))
        assertFalse(passPlain.restarted().contains(TripPassDeletion.KEY))
        saveCold()
        reopenCold()
        assertNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    @Test fun concurrentRemovalsDoNotSupersedeEachOtherBeforeDiskCommit() = runBlocking {
        saveCold()
        val current = owner()
        val gate = OfflineTripSnapshots.gate
        val store = OfflineTripSnapshotRepository(
            SnapshotPreferencesDisk(meta, secure), AtomicReference(current), { clock }, gate,
        )
        val started = CompletableDeferred<SnapshotColdRevocation>()
        val release = CompletableDeferred<Unit>()
        val coordinator = ColdTripPassportCoordinator(
            Mutex(), { context }, { 0 }, { store }, { null },
            { false }, {}, this, {},
        ) { request, repository ->
            if (started.complete(request)) release.await()
            repository.revokeCold(request)
        }
        val migrationRetry = async(start = CoroutineStart.UNDISPATCHED) {
            coordinator.revokeColdDurably(current, 11)
        }
        val pending = withTimeout(5_000) { started.await() }
        val manual = async(start = CoroutineStart.UNDISPATCHED) {
            coordinator.revokeColdDurably(current, 11)
        }
        val firstStillOwnsAttempt = gate.coldCurrent(pending)
        release.complete(Unit)
        assertTrue(firstStillOwnsAttempt)
        assertEquals(SnapshotPersistence.COMMITTED, migrationRetry.await())
        assertEquals(SnapshotPersistence.COMMITTED, manual.await())
        reopenCold()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    @Test fun startupRetriesDeferredRemovalOfBothStoredPassportParts() = runBlocking {
        saveCold()
        val namespace = owner().namespace
        fun grantOnDisk(): Boolean = JSONObject(requireNotNull(secure.restarted().getString(namespace, null)))
            .getJSONObject("records").getJSONObject("11").has("cold_grant")

        secureFault.reject = { changes -> changes.containsKey(namespace) }
        secureFault.armed = true
        passSecure.failRemovalOf = "pass_11"
        assertEquals(TripPassStore.RemovalResult.DEFERRED,
            TripPassStore.requestRemoval(context, 11, expectedGeneration = ApiClient.queueSessionGeneration()))
        assertTrue(passPlain.restarted().contains(TripPassDeletion.KEY))
        assertTrue(passSecure.restarted().contains("pass_11"))
        assertTrue(grantOnDisk())

        reopenCold()
        drainColdBackgroundJobs()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        assertFalse(passSecure.restarted().contains("pass_11"))
        assertTrue(grantOnDisk())

        secureFault.armed = false
        reopenCold()
        drainColdBackgroundJobs()
        assertFalse(grantOnDisk())
        assertFalse(passSecure.restarted().contains("pass_11"))
        assertTrue(passPlain.restarted().contains(TripPassDeletion.KEY))
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    @Test fun failedColdRevokeCannotClaimFullRemoval() = runBlocking {
        val saved = saveCold()
        metaFault.reject = { changes -> changes[SNAPSHOT_BARRIERS_KEY]?.contains("blocked") == true }
        secureFault.reject = { changes -> changes.containsKey(owner().namespace) }
        metaFault.armed = true; secureFault.armed = true
        assertEquals(TripPassStore.RemovalResult.NOT_SAVED,
            TripPassStore.requestRemoval(context, 11, expectedGeneration = ApiClient.queueSessionGeneration()))
        assertNotNull(TripPassAuthorityFixture.durable(passSecure, 11))
        metaFault.armed = false; secureFault.armed = false
        reopenCold()
        assertNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        assertEquals(TripPassStore.RemovalResult.CLEARED,
            TripPassStore.requestRemoval(context, 11, expectedGeneration = ApiClient.queueSessionGeneration()))
    }
}
