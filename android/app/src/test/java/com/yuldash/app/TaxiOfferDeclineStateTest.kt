package com.yuldash.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Test

class TaxiOfferDeclineStateTest {
    @Test fun unknownOutcomeAllowsOnlyReadsStartedAfterTheFailure() {
        for (status in listOf(null, 0, 408, 429, 503)) {
            val state = TaxiOfferDeclineState()
            val readBeforeCommand = state.pollRevision
            val attempt = state.begin(91 to "2031-01-01T00:00:10.123456")
            val readDuringCommand = state.pollRevision
            assertNotEquals(readBeforeCommand, readDuringCommand)
            assertSame(attempt, state.current)

            state.failed(attempt, status)

            assertNull(state.current)
            assertNotEquals(readDuringCommand, state.pollRevision)
        }
    }

    @Test fun definitiveRejectionKeepsThatVersionHidden() {
        for (status in listOf(401, 403, 409, 410, 422)) {
            val state = TaxiOfferDeclineState()
            val attempt = state.begin(91 to "2031-01-01T00:00:10.123456")
            val revision = state.pollRevision

            state.failed(attempt, status)

            assertSame(attempt, state.current)
            assertEquals(revision, state.pollRevision)
        }
    }

    @Test fun lateFailureCannotClearAnotherAttemptForTheSameOffer() {
        val state = TaxiOfferDeclineState()
        val first = state.begin(91 to "2031-01-01T00:00:10.123456")
        state.clear()
        val second = state.begin(91 to "2031-01-01T00:00:10.123456")
        val revision = state.pollRevision

        state.failed(first, 503)

        assertSame(second, state.current)
        assertEquals(revision, state.pollRevision)
    }
}
