package com.yuldash.app.data

import android.app.Application
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.mockwebserver.MockResponse
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
internal class SnapshotAccessDenialOrderingTest : SnapshotWiringFixture() {
    @Test fun denialHeaderSupersedesBothHeldTerminalReadsBeforeItsDiskCommit() = runBlocking {
        tripStatus = "cancelled"
        ApiClient.testTimeoutMs = 15000
        val previousDetails = ApiClient.getBookingDetails(11).getOrThrow()
        assertTrue(OfflineTripSnapshots.freshDetails(previousDetails))
        val releaseReads = CountDownLatch(1)
        val readsOnWire = CountDownLatch(2)
        val closeOnDisk = CountDownLatch(1)
        val releaseDisk = CountDownLatch(1)
        val roles = AtomicInteger()
        holdNextClosure(closeOnDisk, releaseDisk)
        handler = { request ->
            when {
                request.path == "/bookings/11/role" && roles.incrementAndGet() > 1 -> forbidden()
                request.path in setOf("/bookings/11/role", "/bookings/11/details") -> {
                    readsOnWire.countDown()
                    check(releaseReads.await(10, TimeUnit.SECONDS))
                    defaultResponse(request)
                }
                else -> defaultResponse(request)
            }
        }

        val oldRole = async(Dispatchers.IO) { ApiClient.getTripStateForNavigation(11) }
        val oldDetails = async(Dispatchers.IO) { ApiClient.getBookingDetails(11) }
        try {
            assertTrue(readsOnWire.await(10, TimeUnit.SECONDS))
            val denied = async(Dispatchers.IO) { ApiClient.getTripStateForNavigation(11) }
            assertTrue(closeOnDisk.await(10, TimeUnit.SECONDS))
            assertNull(OfflineTripSnapshots.terminal(11))
            assertFalse(OfflineTripSnapshots.freshDetails(previousDetails))
            releaseReads.countDown()
            withTimeout(5000) {
                val role = oldRole.await()
                assertSuperseded(role.result)
                assertNull(role.acceptedRole)
                assertSuperseded(oldDetails.await())
            }
            assertNull(OfflineTripSnapshots.terminal(11))
            releaseDisk.countDown()
            assertEquals(403, (denied.await().result.exceptionOrNull() as ApiException).status)

            handler = ::defaultResponse
            val freshRole = ApiClient.getTripStateForNavigation(11)
            assertTrue(requireNotNull(freshRole.acceptedRole).matches(11, owner(), freshRole.result.getOrThrow()))
            assertTrue(OfflineTripSnapshots.freshDetails(ApiClient.getBookingDetails(11).getOrThrow()))
        } finally {
            releaseReads.countDown()
            releaseDisk.countDown()
        }
    }

    @Test fun denialDuringTerminalDetailsPersistencePreventsItsLaterPublication() = runBlocking {
        tripStatus = "cancelled"
        ApiClient.testTimeoutMs = 15000
        val closeOnDisk = CountDownLatch(1)
        val releaseDisk = CountDownLatch(1)
        holdNextClosure(closeOnDisk, releaseDisk)
        handler = { request ->
            if (request.path == "/bookings/11/role") forbidden() else defaultResponse(request)
        }

        val oldDetails = async(Dispatchers.IO) { ApiClient.getBookingDetails(11) }
        try {
            assertTrue(closeOnDisk.await(10, TimeUnit.SECONDS))
            assertEquals("cancelled", OfflineTripSnapshots.terminal(11)?.status)
            val denied = async(Dispatchers.IO) { ApiClient.getTripStateForNavigation(11) }
            withTimeout(5000) {
                OfflineTripSnapshots.version.first { OfflineTripSnapshots.terminal(11) == null }
            }
            releaseDisk.countDown()
            assertSuperseded(oldDetails.await())
            assertEquals(403, (denied.await().result.exceptionOrNull() as ApiException).status)
            assertNull(OfflineTripSnapshots.terminal(11))
            assertNull(OfflineTripSnapshots.privatePass(11))

            handler = ::defaultResponse
            assertTrue(OfflineTripSnapshots.freshDetails(ApiClient.getBookingDetails(11).getOrThrow()))
        } finally {
            releaseDisk.countDown()
        }
    }

    @Test fun denialRetainsColdBarrierWhenBothOrdinaryClosureWritesFail() = runBlocking {
        tripStatus = "confirmed"
        OfflineTripSnapshots.init(context)
        ApiClient.getBookingDetails(11).getOrThrow()
        assertEquals("4821", ApiClient.getBoardingCode(11).getOrThrow())
        val pass = requireNotNull(OfflineTripSnapshots.privatePass(11))
        assertEquals(SnapshotPersistence.COMMITTED, OfflineTripSnapshots.saveColdPassport(context, pass))
        val key = owner().barrier("cold-booking", 11)
        assertNull(SnapshotPreferencesDisk(meta.restarted(), secure.restarted()).barrier(key))
        assertNotNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
        armFault("both")
        handler = { request ->
            if (request.path == "/bookings/11/role") forbidden() else defaultResponse(request)
        }

        val denied = ApiClient.getTripStateForNavigation(11)
        assertEquals(403, (denied.result.exceptionOrNull() as ApiException).status)
        assertFalse(OfflineTripSnapshots.allowsLive(11))
        assertTrue(metaFault.rejected > 0)
        assertTrue(secureFault.rejected > 0)
        assertEquals("blocked", SnapshotPreferencesDisk(meta.restarted(), secure.restarted()).barrier(key))
        reopenAuthority()
        assertNull(OfflineTripSnapshots.loadColdPassport(owner(), 11))
    }

    private fun forbidden() = MockResponse().setResponseCode(403).setBody("{}")

    private fun assertSuperseded(result: Result<*>) {
        val failure = result.exceptionOrNull() as? ApiException
        assertEquals(409, failure?.status)
        assertEquals("snapshot_superseded", failure?.detailCode)
    }

    private fun holdNextClosure(held: CountDownLatch, release: CountDownLatch) {
        val key = owner().barrier("booking", 11)
        val first = AtomicBoolean(true)
        metaFault.reject = { changes ->
            val value = changes[SNAPSHOT_BARRIERS_KEY]
            if (value != null && JSONObject(value).optString(key) == "closed" && first.compareAndSet(true, false)) {
                held.countDown()
                check(release.await(10, TimeUnit.SECONDS))
            }
            false
        }
        metaFault.armed = true
    }
}
