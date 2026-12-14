package com.yuldash.app

import java.time.Instant
import java.util.TimeZone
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
    fun serverUtcWithoutOffsetDoesNotDependOnDeviceTimeZone() {
        val original = TimeZone.getDefault()
        try {
            for (zone in listOf("Asia/Yekaterinburg", "Europe/Moscow", "America/New_York", "UTC")) {
                TimeZone.setDefault(TimeZone.getTimeZone(zone))
                val apiTime = "2026-12-14T12:05:00"
                assertEquals(zone, 5L, scheduledMinutesUntil(apiTime, now))
                assertEquals(zone, 1L, scheduledMinutesUntil(apiTime, now + 299_999L))
                assertEquals(zone, 0L, scheduledMinutesUntil(apiTime, now + 300_000L))
                assertEquals(zone, 0L, scheduledMinutesUntil(apiTime, now + 300_001L))
                assertEquals(zone, 1L, scheduledMinutesUntil("${apiTime}.001000", now + 300_000L))
                assertEquals(zone, 5L, scheduledMinutesUntil("2026-12-14T17:05:00+05:00", now))
            }
        } finally {
            TimeZone.setDefault(original)
        }
    }

    @Test
    fun dueAndMissingTimeAreDifferent() {
        assertEquals(0L, scheduledMinutesUntil("2026-12-14T12:00:00Z", now))
        assertEquals(0L, scheduledMinutesUntil("2026-12-14T11:59:59Z", now))
        assertNull(scheduledMinutesUntil(null, now))
        assertNull(scheduledMinutesUntil("invalid", now))
    }
}
