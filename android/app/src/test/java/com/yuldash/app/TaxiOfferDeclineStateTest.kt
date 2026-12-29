package com.yuldash.app

import java.time.Instant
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

    @Test fun invalidTimestampsNeverLeaveAnOfferActionable() {
        val now = Instant.parse("2099-01-01T23:59:58Z").toEpochMilli()
        for (bad in listOf(
            "2099-01-01T24:00:00Z",
            "2099-01-01T23:59:60Z",
            "2099-02-29T00:00:00Z",
            "2099-01-02T00:00:00+18:01"
        )) {
            assertEquals(bad, 0L, instantOfferRemainingMillis(bad, now))
        }
    }

    @Test fun validServerTimestampsUseTheSameDeadline() {
        val now = Instant.parse("2099-01-01T23:59:58Z").toEpochMilli()
        for (value in listOf(
            "2099-01-02T00:00:00.123",
            "2099-01-02T01:00:00.123+01:00",
            " 2099-01-02t00:00:00.123z "
        )) {
            assertEquals(value, 2_123L, instantOfferRemainingMillis(value, now))
        }
        assertEquals(0L, instantOfferRemainingMillis("2099-01-01T23:59:58Z", now))
    }
}
