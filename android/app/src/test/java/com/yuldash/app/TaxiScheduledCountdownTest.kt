package com.yuldash.app

import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class TaxiScheduledCountdownTest {
    private val now = Instant.parse("2026-12-14T12:00:00Z").toEpochMilli()

    @Test
    fun positiveTimeRoundsUpWithoutCallingTheOrderDueEarly() {
        assertEquals(1L, scheduledMinutesUntil("2026-12-14T12:00:00.001Z", now))
        assertEquals(5L, scheduledMinutesUntil("2026-12-14T12:05:00Z", now))
        assertEquals(6L, scheduledMinutesUntil("2026-12-14T12:05:00.001Z", now))
    }

    @Test
    fun dueAndMissingTimeAreDifferent() {
        assertEquals(0L, scheduledMinutesUntil("2026-12-14T12:00:00Z", now))
        assertEquals(0L, scheduledMinutesUntil("2026-12-14T11:59:59Z", now))
        assertNull(scheduledMinutesUntil(null, now))
        assertNull(scheduledMinutesUntil("invalid", now))
    }
}
