package com.yuldash.app.data

import org.json.JSONObject

internal val detourKinds = listOf("pickup", "dropoff")

internal data class DetourProposalReadback(val meetingVersion: Int, val proposalId: String?, val status: String)

internal data class DetourAgreement(
    val proposalId: String,
    val proposalVersion: Int,
    val fallback: String,
    val confirmedAt: String,
    val fulfilledAt: String?,
)

internal data class DetourState(
    val fallbacks: Map<String, String>,
    val agreements: Map<String, DetourAgreement>,
    val requestFallbacks: Map<String, String>,
    val fulfillable: Set<String>,
    val boardingAt: String?,
    val requiresOwnerContact: Boolean = false,
    val ownerAnswers: Map<String, DetourOwnerAnswerTarget> = emptyMap(),
)

internal fun parseDetourState(body: JSONObject): DetourState {
    fun names(key: String): Map<String, String> {
        val values = body.optJSONObject(key)
        return detourKinds.mapNotNull { kind -> values?.nonBlank(kind)?.let { kind to it } }.toMap()
    }
    val agreements = body.optJSONObject("agreements")
    val fulfillable = body.optJSONArray("fulfillable")
    val kinds = List(fulfillable?.length() ?: 0) { fulfillable?.optString(it) }
    val requiresOwnerContact = body.opt("requires_owner_contact") == true
    val answers = body.optJSONObject("owner_answers").takeIf { requiresOwnerContact }
    return DetourState(
        fallbacks = names("fallbacks"),
        agreements = detourKinds.mapNotNull { kind ->
            val term = agreements?.optJSONObject(kind) ?: return@mapNotNull null
            val id = term.nonBlank("proposal_id") ?: return@mapNotNull null
            val version = term.optInt("proposal_version")
            if (version < 1) return@mapNotNull null
            val fallback = term.nonBlank("fallback") ?: return@mapNotNull null
            val confirmedAt = term.nonBlank("confirmed_at") ?: return@mapNotNull null
            kind to DetourAgreement(id, version, fallback, confirmedAt, term.nonBlank("fulfilled_at"))
        }.toMap(),
        requestFallbacks = names("request_fallbacks"),
        fulfillable = detourKinds.filter { it in kinds }.toSet(),
        boardingAt = body.nonBlank("boarding_at"),
        requiresOwnerContact = requiresOwnerContact,
        ownerAnswers = detourKinds.mapNotNull { kind ->
            answers?.optJSONObject(kind)?.detourOwnerAnswerTarget()?.takeIf { it.kind == kind }?.let { kind to it }
        }.toMap(),
    )
}

private fun JSONObject.nonBlank(key: String): String? =
    (opt(key) as? String)?.takeIf(String::isNotBlank)
