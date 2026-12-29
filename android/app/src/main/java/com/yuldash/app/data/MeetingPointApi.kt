package com.yuldash.app.data

import org.json.JSONObject

internal object MeetingPointApi {
    suspend fun propose(
        bookingId: Int, kind: String, point: MeetingPointInput, baseVersion: Int, proposalId: String?,
        owner: Long, detourFallback: String?,
    ): Result<JSONObject> {
        val pointBody = when {
            point.clear -> JSONObject().put("clear", true)
            point.coordinatesValid -> point.toJson()
            else -> return Result.failure(IllegalArgumentException())
        }
        return ApiClient.authorized(
            "POST", "/bookings/$bookingId/meeting-point",
            JSONObject()
                .put("kind", kind)
                .put("point", pointBody)
                .put("base_version", baseVersion)
                .apply {
                    if (proposalId != null) put("proposal_id", proposalId)
                    if (detourFallback != null) put("detour_fallback", detourFallback)
                },
            owner, oneShot = detourFallback != null, retryOnNetwork = detourFallback == null,
        )
    }

    suspend fun answer(
        bookingId: Int, proposalId: String, baseVersion: Int, accept: Boolean, owner: Long, detourProposal: Boolean,
    ): Result<JSONObject> = ApiClient.authorized(
        "POST", "/bookings/$bookingId/meeting-point/answer",
        JSONObject().put("proposal_id", proposalId).put("base_version", baseVersion).put("accept", accept)
            .apply { if (accept && detourProposal) put("confirm_detour", true) },
        owner, oneShot = detourProposal, retryOnNetwork = !detourProposal,
    )

    suspend fun withdraw(bookingId: Int, proposalId: String, baseVersion: Int, owner: Long): Result<JSONObject> =
        ApiClient.authorized("POST", "/bookings/$bookingId/meeting-point/withdraw",
            JSONObject().put("proposal_id", proposalId).put("base_version", baseVersion), owner)

    suspend fun detour(bookingId: Int, owner: Long): Result<DetourState> =
        ApiClient.authorized("GET", "/bookings/$bookingId/detour", null, owner, freshRead = true).mapCatching(::parseDetourState)

    suspend fun readDetourProposal(bookingId: Int, owner: Long): Result<DetourProposalReadback> =
        ApiClient.authorized("GET", "/bookings/$bookingId/details", null, owner, freshRead = true).mapCatching { body ->
            require(ApiClient.isCurrentSession(owner) && body.opt("booking_id") == bookingId)
            val passenger = body.opt("role") == "passenger"
            DetourProposalReadback(
                meetingVersion = body.optInt("meeting_version", -1),
                proposalId = if (passenger) parseMeetingProposal(body.optJSONObject("meeting_proposal"))?.proposalId else null,
                status = if (passenger) body.optString("status") else "",
            )
        }

    suspend fun fulfillDetour(
        bookingId: Int, kind: String, agreement: DetourAgreement, boardingAt: String, owner: Long,
    ): Result<JSONObject> = ApiClient.authorized(
        "POST", "/bookings/$bookingId/detour/fulfilled",
        JSONObject().put("kind", kind).put("proposal_id", agreement.proposalId)
            .put("proposal_version", agreement.proposalVersion).put("boarding_at", boardingAt),
        owner, oneShot = true, retryOnNetwork = false,
    )
}
