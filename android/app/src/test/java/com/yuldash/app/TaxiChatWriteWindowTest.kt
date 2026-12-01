package com.yuldash.app

import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class TaxiChatWriteWindowTest {
    private val end = Instant.parse("2026-12-01T10:00:00.123Z").toEpochMilli()
    private val since = "2026-12-01T10:00:00.123456"

    @Test fun readsNaiveTimeAsUtcAndRespectsOffsets() {
        assertEquals(end, taxiChatDeadline("done", since))
        assertEquals(end, taxiChatDeadline("done", "2026-12-01T15:00:00.123456+05:00"))
        assertEquals(end, taxiChatDeadline("done", "2026-12-01T07:00:00.123456-03:00"))
    }

    @Test fun windowClosesAtExactDeadline() {
        assertTrue(taxiChatCanWrite("done", end, end - 1))
        assertFalse(taxiChatCanWrite("done", end, end))
        assertFalse(taxiChatCanWrite("done", null, end))
        assertNull(taxiChatDeadline("done", "invalid"))
        assertNull(taxiChatDeadline("done", "2026-12-01"))
    }

    @Test fun otherStatusesDoNotUseLostItemDeadline() {
        assertNull(taxiChatDeadline("cancelled", since))
        assertFalse(taxiChatCanWrite("expired", end, end - 1))
        assertFalse(taxiChatCanWrite("", end, end - 1))
        listOf("accepted", "arriving", "onboard").forEach {
            assertTrue(taxiChatCanWrite(it, null, end))
        }
    }
}
