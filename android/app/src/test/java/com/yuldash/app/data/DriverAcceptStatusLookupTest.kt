package com.yuldash.app.data

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.fail
import org.junit.Test

class DriverAcceptStatusLookupTest {
    private val deadline = "2026-11-28T13:00:21.654321+03:00"

    @Test fun exactDeadlineAndServerStatesArePreserved() = runBlocking {
        val states = mapOf(
            "pending" to DriverAcceptStatus.Pending,
            "assigned" to DriverAcceptStatus.Assigned,
            "finished" to DriverAcceptStatus.Finished,
            "unknown" to DriverAcceptStatus.Unknown,
            "declined" to DriverAcceptStatus.Unavailable,
        )
        states.forEach { (value, expected) ->
            assertEquals(expected, lookupDriverAcceptStatus(123, deadline, { true }) { id, supplied ->
                assertEquals(123, id)
                assertEquals(deadline, supplied)
                Result.success(value)
            })
        }
    }

    @Test fun lateResponseIsDroppedWhenSessionChanges() = runBlocking {
        var same = true
        val found = lookupDriverAcceptStatus(123, deadline, { same }) { _, _ ->
            same = false
            Result.success("assigned")
        }
        assertEquals(DriverAcceptStatus.SessionChanged, found)
    }

    @Test fun invalidInputAndWrongSessionDoNotRead() = runBlocking {
        val noRead: suspend (Int, String) -> Result<String> = { _, _ -> error("unexpected read") }
        assertEquals(DriverAcceptStatus.Unavailable, lookupDriverAcceptStatus(0, deadline, { true }, noRead))
        assertEquals(DriverAcceptStatus.Unavailable, lookupDriverAcceptStatus(1, "", { true }, noRead))
        assertEquals(DriverAcceptStatus.SessionChanged, lookupDriverAcceptStatus(1, deadline, { false }, noRead))
    }

    @Test fun networkFailureIsUnavailableButCancellationPropagates() = runBlocking {
        val failed = lookupDriverAcceptStatus(123, deadline, { true }) { _, _ ->
            Result.failure(java.io.IOException("fixture"))
        }
        assertEquals(DriverAcceptStatus.Unavailable, failed)
        val cancelled = CancellationException("fixture")
        try {
            lookupDriverAcceptStatus(123, deadline, { true }) { _, _ -> Result.failure(cancelled) }
            fail("cancelled lookup returned a status")
        } catch (e: CancellationException) {
            assertSame(cancelled, e)
        }
    }
}
