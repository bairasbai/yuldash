package com.yuldash.app.data

import org.json.JSONObject
import java.time.OffsetDateTime

data class DetourDutyFollowup(
    val assigned: Boolean,
    val responsibleName: String,
    val delayReason: String,
    val nextReviewAt: OffsetDateTime?,
)

data class DetourDutyAdmin(
    val responsibleId: Int?,
    val offeredToId: Int?,
    val canClaim: Boolean,
    val canUpdate: Boolean,
    val canAccept: Boolean,
)

internal enum class DetourDutyQueue(val wire: String) {
    Unassigned("unassigned"), Due("due"), HandoffToMe("handoff_to_me"),
}

internal data class DetourDutyReserve(val id: Int, val name: String)

internal data class DetourDutyUpdate(
    val id: Int,
    val status: String,
    val revision: Int,
    val followup: DetourDutyFollowup,
    val admin: DetourDutyAdmin,
)

internal sealed class DetourDutyCommand(private val action: String) {
    data object Claim : DetourDutyCommand("claim")
    data class Schedule(val reason: String, val at: OffsetDateTime) : DetourDutyCommand("schedule")
    data class Offer(val reserveId: Int) : DetourDutyCommand("offer_handoff")
    data object Accept : DetourDutyCommand("accept_handoff")

    fun body(revision: Int): JSONObject = JSONObject().put("action", action)
        .put("expected_detour_revision", revision).apply {
            when (val command = this@DetourDutyCommand) {
                is Schedule -> put("delay_reason", command.reason).put("next_review_at", command.at.toString())
                is Offer -> put("reserve_id", command.reserveId)
                Claim, Accept -> Unit
            }
        }

    /** A fresh read can confirm a lost response by the resulting state. */
    fun reflectedIn(state: DetourDutyUpdate, previousRevision: Int): Boolean {
        if (state.revision <= previousRevision) return false
        return when (this) {
            Claim, Accept -> state.admin.canUpdate
            is Schedule -> state.followup.delayReason == reason &&
                state.followup.nextReviewAt?.toInstant() == at.toInstant()
            is Offer -> state.admin.offeredToId == reserveId || state.admin.responsibleId == reserveId
        }
    }
}

internal fun JSONObject.detourDutyFollowup(): DetourDutyFollowup = DetourDutyFollowup(
    assigned = getBoolean("assigned"),
    responsibleName = getString("responsible_name"),
    delayReason = getString("delay_reason"),
    nextReviewAt = if (isNull("next_review_at")) null else OffsetDateTime.parse(getString("next_review_at")),
)

internal fun JSONObject.detourDutyAdmin(): DetourDutyAdmin = DetourDutyAdmin(
    responsibleId = if (isNull("responsible_id")) null else getInt("responsible_id"),
    offeredToId = if (isNull("offered_to_id")) null else getInt("offered_to_id"),
    canClaim = getBoolean("can_claim"),
    canUpdate = getBoolean("can_update"),
    canAccept = getBoolean("can_accept"),
)

internal fun JSONObject.detourDutyUpdate(caseId: Int): DetourDutyUpdate {
    val id = getInt("id")
    val revision = getInt("detour_revision")
    require(id == caseId && revision >= 0)
    return DetourDutyUpdate(
        id = id,
        status = getString("status"),
        revision = revision,
        followup = getJSONObject("detour_followup").detourDutyFollowup(),
        admin = getJSONObject("detour_followup_admin").detourDutyAdmin(),
    )
}
