package com.yuldash.app

import com.yuldash.app.data.DetourCapScope
import com.yuldash.app.data.JointCapAction
import com.yuldash.app.data.JointCapCommand
import com.yuldash.app.data.JointCapPending
import com.yuldash.app.data.JointDetourCapConsent
import com.yuldash.app.data.JointDetourCapOffer
import com.yuldash.app.data.JointDetourCapReceipt
import com.yuldash.app.data.JointDetourCapScope
import com.yuldash.app.data.JointDetourCapState
import java.time.Duration
import java.time.Instant
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class JointDetourCapActionsTest {
    private val now = Instant.parse("2026-12-10T07:00:00Z")
    private val future = now.plusSeconds(30)
    private val pair = JointDetourCapScope(DetourCapScope("pickup", 4), DetourCapScope("dropoff", 7))
    private val amount = JointDetourCapConsent("a".repeat(24), 0)
    private val accept = JointCapCommand(JointCapAction.Accept, pair, amount)
    private val confirm = JointCapCommand(JointCapAction.Confirm, pair, amount)
    private val quote = JointCapCommand(JointCapAction.Quote, pair)

    private fun offered(agreed: Boolean, deadline: Instant = future) = JointCapView.Current(
        pair, JointDetourCapState.Offered(JointDetourCapOffer(amount, pair, deadline, agreed)),
    )

    @Test
    fun freshlyReadStateControlsEachWriteIncludingZeroAndExactCutoff() {
        assertTrue(JointCapView.Current(pair, JointDetourCapState.Available).permits(quote, now))
        assertFalse(JointCapView.Current(pair, JointDetourCapState.WaitingPassenger).permits(confirm, now))
        assertFalse(JointCapView.Current(pair, JointDetourCapState.Confirmed(JointDetourCapReceipt(amount, pair))).permits(confirm, now))
        assertTrue(offered(false).permits(accept, now))
        assertFalse(offered(false).permits(confirm, now))
        assertFalse(offered(true).permits(accept, now))
        assertTrue(offered(true).permits(confirm, now))
        assertFalse(offered(true, deadline = now).permits(confirm, now))
        assertFalse(offered(true).permits(quote, now))
        val paused = JointCapView.Current(
            pair, JointDetourCapState.Offered(JointDetourCapOffer(amount, pair, future, true, branchPaused = true)),
        )
        assertFalse(paused.permits(confirm, now))
    }

    @Test
    fun replayRejectsEitherChangedPointVersionOfferIdOrMaximum() {
        val current = offered(true)
        val invalid = listOf(
            confirm.copy(scope = pair.copy(pickup = DetourCapScope("pickup-new", pair.pickup.baseVersion))),
            confirm.copy(scope = pair.copy(dropoff = DetourCapScope("dropoff", 9))),
            confirm.copy(consent = amount.copy(offerId = "b".repeat(24))),
            confirm.copy(consent = amount.copy(maximumRubles = 1)),
        )
        for (stale in invalid) assertFalse(current.permits(stale, now))
    }

    @Test
    fun encryptedRecordEncodingPreservesExactCommandAndFixedRetention() {
        for (command in listOf(quote, accept, confirm)) {
            val saved = JointCapPending(command, now)
            val reloaded = JointCapPending.parse(JSONObject(saved.json().toString()))
            assertEquals(saved, reloaded)
            assertFalse(reloaded.isCurrentAt(now.minusMillis(1)))
            val cutoff = now.plus(Duration.ofHours(24))
            assertTrue(reloaded.isCurrentAt(cutoff.minusMillis(1)))
            assertFalse(reloaded.isCurrentAt(cutoff))
        }
    }
}
