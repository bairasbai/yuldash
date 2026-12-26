package com.yuldash.app.data

import org.json.JSONArray
import org.json.JSONObject

internal val detourKinds = listOf("pickup", "dropoff")

internal enum class DetourCapMode { Off, Required, Unavailable }

internal data class DetourProposalReadback(val meetingVersion: Int, val proposalId: String?, val status: String)

internal data class DetourAgreement(
    val proposalId: String,
    val proposalVersion: Int,
    val fallback: String,
    val confirmedAt: String,
    val fulfilledAt: String?,
)

internal enum class DetourContributionScope(val sides: Set<String>) {
    Pickup(setOf("pickup")),
    Dropoff(setOf("dropoff")),
    Both(setOf("pickup", "dropoff")),
}

internal data class FixedDetourContribution(val scope: DetourContributionScope, val shareRubles: Int)

internal data class FixedDetourContributionRead(
    val enabled: Boolean = false,
    val shares: List<FixedDetourContribution> = emptyList(),
) {
    fun afterRefresh(observed: FixedDetourContributionRead?, failed: Boolean): FixedDetourContributionRead = when {
        observed == null -> copy(shares = emptyList())
        failed -> observed.copy(shares = emptyList())
        else -> observed
    }
}

internal data class DetourState(
    val fallbacks: Map<String, String>,
    val agreements: Map<String, DetourAgreement>,
    val requestFallbacks: Map<String, String>,
    val fulfillable: Set<String>,
    val boardingAt: String?,
    val requiresOwnerContact: Boolean = false,
    val ownerAnswers: Map<String, DetourOwnerAnswerTarget> = emptyMap(),
    val capMode: DetourCapMode,
    val jointCapEnabled: Boolean = false,
    val jointCapScope: JointDetourCapScope? = null,
    val shortfallCancelAvailable: Boolean = false,
    val shortfallCoverConsentEnabled: Boolean = false,
    val shortfallJunctionPreviewEnabled: Boolean = false,
    val shortfallJunctionSides: List<String>? = null,
    val driverRefusalEnabled: Boolean = false,
    val fixedContributions: FixedDetourContributionRead = FixedDetourContributionRead(),
)

internal fun JSONObject.readDetourSides(key: String): Set<String> {
    val sides = optJSONArray(key) ?: return emptySet()
    return (0 until sides.length()).mapNotNull { sides.opt(it) as? String }
        .filter { it in detourKinds }.toSet()
}

internal fun parseDetourState(body: JSONObject): DetourState {
    fun names(key: String): Map<String, String> {
        val values = body.optJSONObject(key)
        return detourKinds.mapNotNull { kind -> values?.nonBlank(kind)?.let { kind to it } }.toMap()
    }
    val agreements = body.optJSONObject("agreements")
    val jointCapEnabled = body.opt("joint_cap_enabled") == true
    val requiresOwnerContact = body.opt("requires_owner_contact") == true
    val answers = body.optJSONObject("owner_answers").takeIf { requiresOwnerContact }
    val junctionSides = body.optJSONArray("shortfall_junction_sides")
    val junctionKinds = List(junctionSides?.length() ?: 0) { junctionSides?.opt(it) }
    val currentAgreements = detourKinds.mapNotNull { kind ->
        val term = agreements?.optJSONObject(kind) ?: return@mapNotNull null
        val id = term.nonBlank("proposal_id") ?: return@mapNotNull null
        val version = term.optInt("proposal_version")
        if (version < 1) return@mapNotNull null
        val fallback = term.nonBlank("fallback") ?: return@mapNotNull null
        val confirmedAt = term.nonBlank("confirmed_at") ?: return@mapNotNull null
        kind to DetourAgreement(id, version, fallback, confirmedAt, term.nonBlank("fulfilled_at"))
    }.toMap()
    val contributionRows = body.optJSONArray("contributions")
    val fixedContributions = contributionRows?.let { rows ->
        val acceptedSides = currentAgreements.filter { (kind, agreement) ->
            val version = agreements?.optJSONObject(kind)?.nonNegativeInteger("proposal_version")
            version == agreement.proposalVersion && agreement.proposalId.codePointCount(0, agreement.proposalId.length) in 1..40
        }.keys
        FixedDetourContributionRead(enabled = true, shares = parseFixedDetourContributions(rows, acceptedSides))
    } ?: FixedDetourContributionRead()
    return DetourState(
        fallbacks = names("fallbacks"),
        agreements = currentAgreements,
        requestFallbacks = names("request_fallbacks"),
        fulfillable = body.readDetourSides("fulfillable"),
        boardingAt = body.nonBlank("boarding_at"),
        requiresOwnerContact = requiresOwnerContact,
        ownerAnswers = detourKinds.mapNotNull { kind ->
            answers?.optJSONObject(kind)?.detourOwnerAnswerTarget()?.takeIf { it.kind == kind }?.let { kind to it }
        }.toMap(),
        capMode = when {
            !body.has("cap_mode") -> DetourCapMode.Off
            body.opt("cap_mode") == "required" -> DetourCapMode.Required
            else -> DetourCapMode.Unavailable
        },
        jointCapEnabled = jointCapEnabled,
        jointCapScope = if (jointCapEnabled) parseJointDetourCapScope(agreements) else null,
        shortfallCancelAvailable = body.opt("shortfall_cancel_available") == true,
        shortfallCoverConsentEnabled = body.opt("shortfall_cover_consent_enabled") == true,
        shortfallJunctionPreviewEnabled = body.opt("shortfall_junction_preview_enabled") == true,
        shortfallJunctionSides = detourKinds.filter { it in junctionKinds }
            .takeIf { body.has("shortfall_junction_sides") },
        driverRefusalEnabled = body.opt("driver_refusal_enabled") == true,
        fixedContributions = fixedContributions,
    )
}

private fun parseFixedDetourContributions(rows: JSONArray, agreements: Set<String>): List<FixedDetourContribution> {
    val contributions = (0 until rows.length()).mapNotNull { index ->
        val row = rows.optJSONObject(index) ?: return@mapNotNull null
        row.fixedDetourContribution(agreements)
    }
    val coveredSides = contributions.flatMap { it.scope.sides }
    return contributions.takeIf { coveredSides.size == coveredSides.toSet().size }.orEmpty()
}

private fun JSONObject.fixedDetourContribution(agreements: Set<String>): FixedDetourContribution? {
    if (opt("minimum_status") != "met" || opt("split_available") != true) return null
    val maximum = nonNegativeInteger("maximum_rubles") ?: return null
    val share = nonNegativeInteger("share_rubles") ?: return null
    if (share > maximum) return null
    val rawSides = optJSONArray("sides") ?: return null
    if (rawSides.length() !in 1..2) return null
    val sides = List(rawSides.length()) { rawSides.opt(it) as? String ?: return null }.toSet()
    if (sides.size != rawSides.length() || !agreements.containsAll(sides)) return null
    val scope = DetourContributionScope.entries.firstOrNull { it.sides == sides } ?: return null
    return FixedDetourContribution(scope, share)
}

private fun JSONObject.nonNegativeInteger(key: String): Int? {
    val value = (opt(key) as? Number)?.toDouble() ?: return null
    return value.toInt().takeIf { it >= 0 && it.toDouble() == value }
}

private fun JSONObject.nonBlank(key: String): String? =
    (opt(key) as? String)?.takeIf(String::isNotBlank)
