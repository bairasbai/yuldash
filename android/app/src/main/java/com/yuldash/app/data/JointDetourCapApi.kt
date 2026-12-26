package com.yuldash.app.data

import android.net.Uri
import java.time.Instant
import org.json.JSONObject

internal data class JointDetourCapScope(val pickup: DetourCapScope, val dropoff: DetourCapScope) {
    init {
        require(pickup.proposalId.isNotBlank() && dropoff.proposalId.isNotBlank())
        require(pickup.baseVersion != dropoff.baseVersion)
    }

    fun body(): JSONObject = JSONObject()
        .put("pickup_proposal_id", pickup.proposalId)
        .put("pickup_proposal_version", pickup.baseVersion)
        .put("dropoff_proposal_id", dropoff.proposalId)
        .put("dropoff_proposal_version", dropoff.baseVersion)

    fun query(): String = "?pickup_proposal_id=${Uri.encode(pickup.proposalId)}" +
        "&pickup_proposal_version=${pickup.baseVersion}" +
        "&dropoff_proposal_id=${Uri.encode(dropoff.proposalId)}" +
        "&dropoff_proposal_version=${dropoff.baseVersion}"

    fun requireMatchingVersions(body: JSONObject) {
        require((body.get("pickup_proposal_version") as Int) == pickup.baseVersion)
        require((body.get("dropoff_proposal_version") as Int) == dropoff.baseVersion)
    }
}

internal fun parseJointDetourCapScope(agreements: JSONObject?): JointDetourCapScope? {
    fun side(kind: String): DetourCapScope? {
        val agreement = agreements?.optJSONObject(kind) ?: return null
        val id = agreement.opt("proposal_id") as? String ?: return null
        val version = agreement.opt("proposal_version") as? Int ?: return null
        if (id.isBlank() || id.codePointCount(0, id.length) !in 1..40 || version < 1) return null
        return DetourCapScope(id, version)
    }

    val pickup = side("pickup") ?: return null
    val dropoff = side("dropoff") ?: return null
    if (pickup.baseVersion == dropoff.baseVersion) return null
    return JointDetourCapScope(pickup, dropoff)
}

internal data class JointDetourCapConsent(val offerId: String, val maximumRubles: Int) {
    init {
        require(isDetourCapOfferId(offerId) && maximumRubles >= 0)
    }

    fun body(scope: JointDetourCapScope): JSONObject = scope.body()
        .put("offer_id", offerId)
        .put("maximum_rubles", maximumRubles)
}

internal data class JointDetourCapOffer(
    val consent: JointDetourCapConsent,
    val scope: JointDetourCapScope,
    val expiresAt: Instant,
    val passengerConfirmed: Boolean,
    val mayDecrease: Boolean = false,
    val branchPaused: Boolean = false,
)

internal data class JointDetourCapReceipt(
    val consent: JointDetourCapConsent,
    val scope: JointDetourCapScope,
)

internal sealed interface JointDetourCapState {
    data object Unavailable : JointDetourCapState
    data object Available : JointDetourCapState
    data object WaitingPassenger : JointDetourCapState
    data class Offered(val offer: JointDetourCapOffer) : JointDetourCapState
    data class Confirmed(val receipt: JointDetourCapReceipt) : JointDetourCapState
}

internal object JointDetourCapApi {
    private fun path(bookingId: Int) = "/bookings/$bookingId/detour/joint-cap"

    suspend fun read(bookingId: Int, owner: Long, scope: JointDetourCapScope): Result<JointDetourCapState> {
        val result = ApiClient.authorized("GET", path(bookingId) + scope.query(), null, owner, freshRead = true)
        val failure = result.exceptionOrNull() as? ApiException
        if (failure != null && (
                (failure.detailCode == "detour_cap_unavailable" && failure.status in setOf(404, 409)) ||
                (failure.detailCode == "detour_branch_paused" && failure.status == 409)
            )) {
            return Result.success(JointDetourCapState.Unavailable)
        }
        return result.mapCatching { parseJointDetourCapState(it, scope) }
    }

    suspend fun quote(bookingId: Int, owner: Long, scope: JointDetourCapScope): Result<JointDetourCapOffer> =
        send("${path(bookingId)}/quote", scope.body(), owner).mapCatching { parseJointDetourCapOffer(it, scope) }

    suspend fun accept(
        bookingId: Int, owner: Long, scope: JointDetourCapScope, consent: JointDetourCapConsent,
    ): Result<JointDetourCapOffer> =
        send("${path(bookingId)}/accept", consent.body(scope), owner).mapCatching {
            parseJointDetourCapOffer(it, scope).also { offer ->
                require(offer.consent == consent && offer.passengerConfirmed)
            }
        }

    suspend fun confirm(
        bookingId: Int, owner: Long, scope: JointDetourCapScope, consent: JointDetourCapConsent,
    ): Result<JointDetourCapReceipt> =
        send("${path(bookingId)}/confirm", consent.body(scope), owner).mapCatching {
            parseJointDetourCapReceipt(it, scope, consent)
        }

    suspend fun receipt(
        bookingId: Int, owner: Long, scope: JointDetourCapScope, consent: JointDetourCapConsent,
    ): Result<JointDetourCapReceipt?> {
        val result = ApiClient.authorized("GET", "${path(bookingId)}/receipts/${consent.offerId}", null, owner, freshRead = true)
        val failure = result.exceptionOrNull() as? ApiException
        if (failure?.status == 404 && failure.detailCode == "detour_cap_unavailable") return Result.success(null)
        return result.mapCatching { parseJointDetourCapReceipt(it, scope, consent) }
    }

    private suspend fun send(path: String, body: JSONObject, owner: Long): Result<JSONObject> =
        ApiClient.authorized(
            "POST", path, body, owner, oneShot = true, retryOnNetwork = false, withoutAuthReplay = true,
        )
}

internal fun parseJointDetourCapState(body: JSONObject, scope: JointDetourCapScope): JointDetourCapState =
    when (body.get("state")) {
        "available" -> JointDetourCapState.Available
        "waiting_passenger" -> JointDetourCapState.WaitingPassenger
        "offered" -> JointDetourCapState.Offered(parseJointDetourCapOffer(body.getJSONObject("offer"), scope))
        "confirmed" -> JointDetourCapState.Confirmed(parseJointDetourCapReceipt(body.getJSONObject("receipt"), scope))
        else -> error("Unknown joint detour cap state")
    }

internal fun parseJointDetourCapOffer(body: JSONObject, scope: JointDetourCapScope): JointDetourCapOffer {
    scope.requireMatchingVersions(body)
    val maximumRubles = body.capRubles()
    return JointDetourCapOffer(
        consent = JointDetourCapConsent(body.capOfferId(), maximumRubles),
        scope = scope,
        expiresAt = body.capDeadline(requireExplicitUtc = true),
        passengerConfirmed = body.get("passenger_confirmed") as Boolean,
        mayDecrease = maximumRubles > 0 && body.opt("may_decrease") == true,
        branchPaused = body.opt("branch_paused") == true,
    )
}

internal fun parseJointDetourCapReceipt(
    body: JSONObject, scope: JointDetourCapScope, expected: JointDetourCapConsent? = null,
): JointDetourCapReceipt {
    scope.requireMatchingVersions(body)
    val consent = JointDetourCapConsent(body.capOfferId(), body.capRubles())
    require(expected == null || consent == expected)
    return JointDetourCapReceipt(consent, scope)
}
