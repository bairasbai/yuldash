package com.yuldash.app.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class DriverAcceptPendingStoreTest {
    private val sent = DriverAcceptPending(
        "00000000-0000-4000-8000-000000000001", 42, "2026-11-28T13:00:21.654321+03:00", "a".repeat(64),
    )
    private val newer = sent.copy(attempt = "00000000-0000-4000-8000-000000000002")

    @Test fun exactAttemptSurvivesStorageRestartAndOldResultCannotClearNext() {
        val disk = MemoryDiskPreferences()
        val first = DriverAcceptPendingRecord(disk, "login-A")
        assertTrue(first.reserve(sent))
        assertFalse(first.reserve(newer))
        val restored = DriverAcceptPendingRecord(disk.restarted(), "login-A")
        assertEquals(sent, restored.pending())
        assertTrue(restored.release(sent.attempt))
        assertTrue(restored.reserve(newer))
        assertFalse(restored.release(sent.attempt))
        assertEquals(newer, restored.pending())
    }

    @Test fun failedDiskCommitDoesNotGrantPermissionToSend() {
        val disk = MemoryDiskPreferences().apply { failWriteOf = DRIVER_ACCEPT_PENDING_KEY }
        val record = DriverAcceptPendingRecord(disk, "login-A")
        assertThrows(IllegalStateException::class.java) { record.reserve(sent) }
        assertNull(DriverAcceptPendingRecord(disk.restarted(), "login-A").pending())
    }

    @Test fun changedLoginCannotReadOrReleasePriorRecord() {
        val disk = MemoryDiskPreferences()
        assertTrue(DriverAcceptPendingRecord(disk, "login-A").reserve(sent))
        val foreign = DriverAcceptPendingRecord(disk.restarted(), "login-B")
        assertThrows(IllegalStateException::class.java) { foreign.pending() }
        assertThrows(IllegalStateException::class.java) { foreign.release(sent.attempt) }
        assertEquals(sent, DriverAcceptPendingRecord(disk.restarted(), "login-A").pending())
    }
}
