package com.yuldash.app

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class TaxiDriverActiveReadFenceTest {
    @Test fun lateStartupReadCannotReplaceTheNewerVisiblePoll() {
        val fence = TaxiDriverActiveReadFence()
        val startup = fence.beginRead()
        val visible = fence.beginRead()
        assertTrue(fence.acceptRead(visible))
        assertFalse(fence.acceptRead(startup))
    }

    @Test fun aLocalOrderUpdateRetiresAllInFlightReadsButAllowsFreshReads() {
        val fence = TaxiDriverActiveReadFence()
        val old = fence.beginRead()
        val alsoOld = fence.beginRead()
        fence.publishLocalUpdate()
        assertFalse(fence.acceptRead(old))
        assertFalse(fence.acceptRead(alsoOld))
        assertTrue(fence.acceptRead(fence.beginRead()))
    }

    @Test fun aNewerFailedReadDoesNotPreventAnEarlierUsefulSuccess() {
        val fence = TaxiDriverActiveReadFence()
        val useful = fence.beginRead()
        fence.beginRead() // Failure does not call acceptRead.
        assertTrue(fence.acceptRead(useful))
    }
}
