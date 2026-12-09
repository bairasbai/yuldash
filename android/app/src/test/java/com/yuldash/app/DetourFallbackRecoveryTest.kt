package com.yuldash.app

import com.yuldash.app.data.FallbackActor
import com.yuldash.app.data.FallbackDecision
import com.yuldash.app.data.FallbackOfferCommand
import com.yuldash.app.data.FallbackOfferReceipt
import com.yuldash.app.data.FallbackOfferState
import com.yuldash.app.data.FallbackTarget
import com.yuldash.app.data.PendingFallbackOffer
import com.yuldash.app.data.parseFallbackOfferState
import com.yuldash.app.data.parseFallbackReceipt
import java.io.IOException
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DetourFallbackRecoveryTest {
    private val target = FallbackTarget("pickup", "agreement-a", 4, "Ключи")
    private val proposal = FallbackOfferCommand("offer-a", 3, target)
    private val acceptance = proposal.copy(decision = FallbackDecision.Accept)
    private val pending = PendingFallbackOffer(proposal.id, proposal.revision, target)
    private val open = FallbackOfferState(2, listOf(target), null, false)
    private val offered = FallbackOfferState(3, emptyList(), pending, true)

    @Test
    fun exactAcceptanceCanBeRecoveredAfterStageCloses() {
        val exact = FallbackOfferReceipt("offer-a", 3, FallbackDecision.Accept)
        assertEquals(FallbackRecovery.Recorded,
            fallbackRecovery(acceptance, Result.success(exact), Result.success(null), FallbackActor.Passenger))
        assertEquals(FallbackRecovery.Replaced,
            fallbackRecovery(acceptance, Result.success(exact.copy(decision = FallbackDecision.Withdraw)),
                Result.success(null), FallbackActor.Passenger))
        assertEquals(FallbackRecovery.Check,
            fallbackRecovery(acceptance, Result.success(exact.copy(id = "offer-b")),
                Result.success(null), FallbackActor.Passenger))
    }

    @Test
    fun uncheckedStateOrExactReceiptNeverEnablesResend() {
        val offline = IOException()
        assertEquals(FallbackRecovery.Check,
            fallbackRecovery(proposal, Result.success(null), Result.failure(offline), FallbackActor.Driver))
        assertEquals(FallbackRecovery.Check,
            fallbackRecovery(proposal, Result.failure(offline), Result.success(open), FallbackActor.Driver))
        assertEquals(FallbackRecovery.Retry,
            fallbackRecovery(proposal, Result.success(null), Result.success(open), FallbackActor.Driver))
        assertEquals(FallbackRecovery.Replaced,
            fallbackRecovery(proposal, Result.success(null), Result.success(open.copy(revision = 3)), FallbackActor.Driver))
        assertEquals(FallbackRecovery.Replaced,
            fallbackRecovery(proposal, Result.success(null), Result.success(null), FallbackActor.Driver))
    }

    @Test
    fun commandCanOnlyUseExactAgreementAndVersionAllowedForRole() {
        assertTrue(acceptance.permitted(offered, FallbackActor.Passenger))
        assertFalse(acceptance.permitted(offered.copy(canAccept = false), FallbackActor.Passenger))
        assertFalse(acceptance.permitted(offered, FallbackActor.Driver))
        assertFalse(acceptance.permitted(offered.copy(pending = pending.copy(id = "offer-b")), FallbackActor.Passenger))
        assertFalse(acceptance.permitted(offered.copy(pending = pending.copy(revision = 4)), FallbackActor.Passenger))
        assertFalse(acceptance.permitted(
            offered.copy(pending = pending.copy(target = target.copy(agreementVersion = 5))), FallbackActor.Passenger))
        assertTrue(acceptance.copy(decision = FallbackDecision.Decline).permitted(offered.copy(canAccept = false), FallbackActor.Passenger))
        assertTrue(acceptance.copy(decision = FallbackDecision.Withdraw).permitted(offered.copy(canAccept = false), FallbackActor.Driver))
        assertFalse(proposal.permitted(open, FallbackActor.Passenger))
    }

    @Test
    fun receiptIsReadAgainWhenFirstWriteCommitsBetweenReads() = runBlocking {
        val calls = mutableListOf<String>()
        val result = readFallbackRecovery(proposal, FallbackActor.Driver, { true }, readExact = {
            calls += "exact"
            Result.success(if (calls.size == 1) null else FallbackOfferReceipt(proposal.id, proposal.revision, null))
        }, readState = {
            calls += "state"
            Result.success(offered)
        })
        assertEquals(listOf("exact", "state", "exact"), calls)
        assertEquals(FallbackRecovery.Recorded, result?.first)
    }

    @Test
    fun accountChangeIgnoresLateReceiptAndStopsNextRead() = runBlocking {
        val key = FallbackCardScope(2, 7, 10, 16L, 4, FallbackActor.Passenger)
        var owner = 10
        var readState = false
        val result = readFallbackRecovery(acceptance, FallbackActor.Passenger, { key.belongsTo(owner, 16L) }, readExact = {
            owner = 8
            Result.success(FallbackOfferReceipt(acceptance.id, acceptance.revision, FallbackDecision.Accept))
        }, readState = {
            readState = true
            Result.success(offered)
        })
        assertNull(result)
        assertFalse(readState)
        assertFalse(key.belongsTo(10, 17L))
    }

    @Test
    fun wirePayloadsKeepIdsAndRevisionAndExcludeStopAndPrice() {
        val propose = proposal.body()
        assertEquals(setOf("offer_id", "kind", "agreement_id", "agreement_version", "expected_revision"),
            propose.keys().asSequence().toSet())
        assertEquals(2, propose.getInt("expected_revision"))
        assertEquals(propose.toString(), proposal.body().toString())
        val answer = acceptance.body()
        assertEquals(setOf("offer_id", "kind", "agreement_id", "agreement_version", "revision", "decision"),
            answer.keys().asSequence().toSet())
        assertEquals(3, answer.getInt("revision"))
        assertEquals("offer-a", answer.getString("offer_id"))
        assertEquals("agreement-a", answer.getString("agreement_id"))
        assertEquals("accept", answer.getString("decision"))
    }

    @Test
    fun privateStateLeavesTargetsWithDriverAndParsesDisabledAcceptance() {
        val body = JSONObject("""
            {"revision":2,"pending":null,"can_propose":true,"can_accept":false,
            "targets":[{"kind":"pickup","agreement_id":"agreement-a","agreement_version":4,"fallback":"Ключи"}]}
        """.trimIndent())
        assertEquals(listOf(target), parseFallbackOfferState(body, FallbackActor.Driver).targets)
        assertTrue(parseFallbackOfferState(body, FallbackActor.Passenger).targets.isEmpty())
        val pendingBody = JSONObject("""
            {"revision":3,"can_propose":false,"can_accept":false,"targets":[],"pending":
            {"kind":"pickup","offer_id":"offer-a","revision":3,"agreement_id":"agreement-a",
            "agreement_version":4,"fallback":"Ключи"}}
        """.trimIndent())
        val state = parseFallbackOfferState(pendingBody, FallbackActor.Passenger)
        assertEquals(pending, state.pending)
        assertFalse(state.canAccept)
        val invalid = JSONObject("""{"offer_id":"offer-a","revision":4,"decision":"accept"}""")
        assertTrue(runCatching { parseFallbackReceipt(invalid, "offer-a", 3) }.isFailure)
    }
}
