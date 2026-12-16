package com.yuldash.app.data

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DetourOwnerResponseTest {
    private val target = DetourOwnerAnswerTarget(7, "pickup", "synthetic-agreement", 3, "2026-12-13T10:00:00",
        ownerResponseVersion = 0, detourRevision = 2)

    @Test
    fun lateFulfilledResponseRemainsUnderReviewAndUsesExactVersionedBody() {
        val command = DetourOwnerCommand(target, DetourOwnerOutcome.Fulfilled, true)
        val saved = saved(command)
        val body = JSONObject(checkNotNull(command.snapshot.wireBody))
        assertTrue(saved.key.startsWith("cmd1_"))
        assertEquals(target.boardingAt, body.getString("boarding_at"))
        assertEquals(3, body.getInt("proposal_version"))
        assertEquals(2, body.getInt("expected_detour_revision"))
        assertEquals(0, body.getInt("expected_owner_response_version"))
        assertTrue(body.getBoolean("contacted_traveler"))
        assertFalse(body.has("booking_id"))

        val valid = applied(reply("fulfilled", "under_review", 9))
        val recovered = parseDetourOwnerRecovery(valid, saved) as DetourOwnerRecovery.Applied
        assertEquals(DetourOwnerEffect.UnderReview, recovered.receipt.effect)
        assertEquals(9, recovered.receipt.incidentId)
        assertTrue(runCatching { parseDetourOwnerRecovery(applied(reply("fulfilled", "under_review", 9)).put("ref_id", 8), saved) }.isFailure)
        assertNull(saved.repeatWith(target.copy(detourRevision = 3)))
        assertNull(saved.repeatWith(target.copy(boardingAt = "2026-12-13T10:01:00")))
        assertNull(saved.copy(slot = saved.slot.copy(createdAt = 0)).repeatWith(target))
        assertEquals(command.snapshot, saved.repeatWith(target)?.snapshot)
    }

    @Test
    fun onlyAnUnseenReceiptPermitsAnotherSendAndCannotVerifyDoesNotClaimContact() {
        val command = DetourOwnerCommand(target.copy(detourRevision = null), DetourOwnerOutcome.CannotVerify, true)
        val saved = saved(command)
        assertFalse(JSONObject(checkNotNull(command.snapshot.wireBody)).getBoolean("contacted_traveler"))
        assertEquals(DetourOwnerRecovery.Unseen, parseDetourOwnerRecovery(envelope("unseen"), saved))
        val rejected = envelope("rejected").put("scope", DetourOwnerResponseApi.SCOPE)
            .put("result_code", "detour_owner_response_changed")
        assertEquals(DetourOwnerRecovery.Refused("detour_owner_response_changed"), parseDetourOwnerRecovery(rejected, saved))
        val recorded = parseDetourOwnerRecovery(applied(reply("cannot_verify", "recorded", null)), saved) as DetourOwnerRecovery.Applied
        assertEquals(DetourOwnerEffect.Recorded, recorded.receipt.effect)
        assertNull(recorded.receipt.incidentId)
    }

    @Test
    fun metadataJournalRoundTripsWithoutSavingTargetOrOriginalBody() {
        var disk: String? = null
        val store = CommandIntent(read = { disk }, write = { _, value -> disk = value; true })
        val command = DetourOwnerCommand(target, DetourOwnerOutcome.Fulfilled, true)
        val terms = CommandIntent.DetourOwnerTerms(command.outcome, 1)
        val slot = store.prepare("synthetic-owner", target.bookingId, command.snapshot.payloadHash,
            previousKey = null, retry = false, detourOwnerTerms = terms)
        val restored = store.list("synthetic-owner").single()
        assertEquals(slot, restored)
        assertFalse(checkNotNull(disk).contains("boarding_at"))
        assertFalse(checkNotNull(disk).contains(target.proposalId))
        assertFalse(checkNotNull(disk).contains("contacted_traveler"))
        assertTrue(store.settle("synthetic-owner", slot, CommandIntent.State.Applied))
        assertEquals(CommandIntent.State.Applied, store.list("synthetic-owner").single().state)
    }

    private fun saved(command: DetourOwnerCommand) = SavedDetourOwnerAnswer(command.target.kind, CommandIntent.Slot(
        command.target.bookingId, "cmd1_00000000-0000-0000-0000-000000000001", command.snapshot.payloadHash, System.currentTimeMillis(),
        CommandIntent.State.Unknown, detourOwnerTerms = CommandIntent.DetourOwnerTerms(command.outcome, command.target.ownerResponseVersion + 1),
    ))

    private fun envelope(state: String): JSONObject = JSONObject().put("state", state).put("scope", JSONObject.NULL)
        .put("ref_kind", JSONObject.NULL).put("ref_id", JSONObject.NULL).put("result_code", JSONObject.NULL).put("current", JSONObject.NULL)

    private fun applied(reply: JSONObject): JSONObject = envelope("applied")
        .put("scope", DetourOwnerResponseApi.SCOPE).put("ref_kind", "booking").put("ref_id", target.bookingId).put("current", reply)

    private fun reply(outcome: String, effect: String, incident: Int?): JSONObject = JSONObject()
        .put("kind", target.kind).put("outcome", outcome).put("effect", effect).put("version", 1)
        .put("responded_at", target.boardingAt).put("incident_id", incident ?: JSONObject.NULL)
}
