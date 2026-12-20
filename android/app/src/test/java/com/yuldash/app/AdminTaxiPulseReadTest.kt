package com.yuldash.app

import com.yuldash.app.data.ApiException
import java.io.IOException
import java.net.SocketTimeoutException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withContext
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class AdminTaxiPulseReadTest {
    @Test
    fun retryKeepsTheLastSuccessfulEmptyListAndTimestampUntilRecovery() = runTest {
        var state = AdminTaxiFeed<List<String>>()
        var time = 100L
        val results = Channel<Result<List<String>>>(Channel.UNLIMITED)
        val retries = Channel<Unit>(Channel.CONFLATED)
        backgroundScope.launch {
            pollAdminTaxiFeed(retries, { true }, { state }, { state = it }, { time }) { results.receive() }
        }
        runCurrent()
        assertTrue(state.pending)
        assertNull(state.snapshot)
        results.trySend(Result.success(emptyList()))
        runCurrent()
        assertEquals(AdminTaxiSnapshot(emptyList<String>(), 100L), state.snapshot)
        assertNull(state.error)

        advanceTimeBy(30_000)
        runCurrent()
        results.trySend(Result.failure(IOException("synthetic connection loss")))
        runCurrent()
        assertEquals(AdminTaxiReadError.CONNECTION, state.error)
        assertEquals(AdminTaxiSnapshot(emptyList<String>(), 100L), state.snapshot)

        retries.trySend(Unit)
        runCurrent()
        assertTrue(state.pending)
        assertEquals(AdminTaxiReadError.CONNECTION, state.error)
        assertEquals(AdminTaxiSnapshot(emptyList<String>(), 100L), state.snapshot)
        time = 101L
        results.trySend(Result.success(listOf("new complaint")))
        runCurrent()
        assertEquals(AdminTaxiSnapshot(listOf("new complaint"), 101L), state.snapshot)
        assertNull(state.error)
        assertFalse(state.pending)
    }

    @Test
    fun explicitAccessRefusalHidesTheSnapshotForEitherStatus() = runTest {
        for (status in listOf(401, 403)) {
            var state = AdminTaxiFeed(snapshot = AdminTaxiSnapshot("previous", 100L))
            val retries = Channel<Unit>(Channel.CONFLATED)
            val feed = backgroundScope.launch {
                pollAdminTaxiFeed(retries, { true }, { state }, { state = it }) {
                    Result.failure(ApiException(status, "synthetic refusal"))
                }
            }
            runCurrent()
            assertFalse(state.pending)
            assertNull(state.snapshot)
            assertEquals(AdminTaxiReadError.ACCESS, state.error)
            feed.cancel()
        }
    }

    @Test
    fun timedOutReadStopsShowingItsSnapshotAndDrainsBeforeRetryWithoutBlockingOtherFeed() = runTest {
        var pulse = AdminTaxiFeed(snapshot = AdminTaxiSnapshot("previous pulse", 100L))
        var complaints = AdminTaxiFeed<List<String>>()
        var pulseReads = 0
        val latePulse = CompletableDeferred<Result<String>>()
        val nextPulse = CompletableDeferred<Result<String>>()
        val pulseRetries = Channel<Unit>(Channel.CONFLATED)
        val complaintRetries = Channel<Unit>(Channel.CONFLATED)
        backgroundScope.launch {
            pollAdminTaxiFeed(pulseRetries, { true }, { pulse }, { pulse = it }, { 101L }) {
                pulseReads++
                if (pulseReads == 1) withContext(NonCancellable) { latePulse.await() } else nextPulse.await()
            }
        }
        backgroundScope.launch {
            pollAdminTaxiFeed(complaintRetries, { true }, { complaints }, { complaints = it }, { 102L }) {
                Result.success(listOf("synthetic complaint"))
            }
        }
        runCurrent()
        assertEquals(listOf("synthetic complaint"), complaints.snapshot?.value)
        assertEquals("previous pulse", pulse.snapshot?.value)

        advanceTimeBy(20_000)
        runCurrent()
        assertEquals(AdminTaxiReadError.TIMEOUT, pulse.error)
        assertNull(pulse.snapshot)
        assertEquals(listOf("synthetic complaint"), complaints.snapshot?.value)

        pulseRetries.trySend(Unit)
        runCurrent()
        assertEquals(1, pulseReads)
        latePulse.complete(Result.success("too late"))
        runCurrent()
        assertEquals(2, pulseReads)
        assertNull(pulse.snapshot)
        nextPulse.complete(Result.success("new pulse"))
        runCurrent()
        assertEquals(AdminTaxiSnapshot("new pulse", 101L), pulse.snapshot)
        assertNull(pulse.error)
    }

    @Test
    fun transportTimeoutAlsoHidesTheSnapshotBeforeTheScreenDeadline() = runTest {
        var state = AdminTaxiFeed(snapshot = AdminTaxiSnapshot("previous", 100L))
        val retries = Channel<Unit>(Channel.CONFLATED)
        backgroundScope.launch {
            pollAdminTaxiFeed(retries, { true }, { state }, { state = it }) {
                Result.failure(SocketTimeoutException("synthetic transport timeout"))
            }
        }
        runCurrent()
        assertNull(state.snapshot)
        assertEquals(AdminTaxiReadError.TIMEOUT, state.error)
        assertFalse(state.pending)
    }

    @Test
    fun immediateReadOnResumeConsumesAnEarlierQueuedRetry() = runTest {
        var state = AdminTaxiFeed<String>()
        var reads = 0
        val retries = Channel<Unit>(Channel.CONFLATED)
        retries.trySend(Unit)
        backgroundScope.launch {
            pollAdminTaxiFeed(retries, { true }, { state }, { state = it }) {
                reads++
                Result.success("synthetic value")
            }
        }
        runCurrent()
        assertEquals(1, reads)
        advanceTimeBy(30_000)
        runCurrent()
        assertEquals(2, reads)
    }

    @Test
    fun responseFromAnOldSessionCannotPublishAfterGenerationChanges() = runTest {
        var generation = 1L
        var state = AdminTaxiFeed<String>()
        val result = CompletableDeferred<Result<String>>()
        val retries = Channel<Unit>(Channel.CONFLATED)
        val reader = backgroundScope.launch {
            pollAdminTaxiFeed(retries, { generation == 1L }, { state }, { state = it }) { result.await() }
        }
        runCurrent()
        assertTrue(state.pending)
        generation = 2L
        result.complete(Result.success("previous user"))
        runCurrent()
        assertNull(state.snapshot)
        assertTrue(reader.isCompleted)
    }

    @Test
    fun immediateReopenWaitsForTheCancelledReadOfTheSameSource() = runTest {
        val lock = Mutex()
        val firstResult = CompletableDeferred<Result<String>>()
        var first = AdminTaxiFeed<String>()
        var second = AdminTaxiFeed<String>()
        val previous = backgroundScope.launch {
            pollAdminTaxiFeed(Channel(Channel.CONFLATED), { true }, { first }, { first = it }, readLock = lock) {
                withContext(NonCancellable) { firstResult.await() }
            }
        }
        runCurrent()
        assertTrue(lock.isLocked)
        previous.cancel()
        var newReads = 0
        backgroundScope.launch {
            pollAdminTaxiFeed(Channel(Channel.CONFLATED), { true }, { second }, { second = it }, readLock = lock) {
                newReads++
                Result.success("current result")
            }
        }
        runCurrent()
        assertEquals(0, newReads)
        assertNull(second.snapshot)

        firstResult.complete(Result.success("cancelled result"))
        runCurrent()
        assertEquals(1, newReads)
        assertEquals("current result", second.snapshot?.value)
        assertNull(first.snapshot)
    }

    @Test
    fun leavingTheScreenCancelsTheReadWithoutPublishingAFailure() = runTest {
        var state = AdminTaxiFeed<String>()
        val result = CompletableDeferred<Result<String>>()
        val retries = Channel<Unit>(Channel.CONFLATED)
        val reader = backgroundScope.launch {
            pollAdminTaxiFeed(retries, { true }, { state }, { state = it }) { result.await() }
        }
        runCurrent()
        reader.cancel()
        result.complete(Result.success("late result"))
        runCurrent()
        assertNull(state.snapshot)
        assertNull(state.error)
        assertTrue(reader.isCancelled)
    }
}
