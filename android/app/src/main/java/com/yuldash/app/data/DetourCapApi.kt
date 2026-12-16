package com.yuldash.app.data

import android.net.Uri
import java.time.Instant
import java.time.OffsetDateTime
import org.json.JSONObject

private val offerIdPattern = Regex("[A-Za-z0-9_-]{24}")
private val serverUtcPattern = Regex(
    """[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)?""",
)

internal data class DetourCapScope(val proposalId: String, val baseVersion: Int) {
    init {
        require(proposalId.codePointCount(0, proposalId.length) in 1..40 && baseVersion >= 1)
    }

    fun body(): JSONObject = JSONObject()
        .put("proposal_id", proposalId)
        .put("base_version", baseVersion)
}

internal data class DetourCapConsent(val offerId: String, val maximumRubles: Int) {
    init {
        require(isDetourCapOfferId(offerId) && maximumRubles >= 0)
    }

    fun passengerBody(scope: DetourCapScope): JSONObject = scope.body()
        .put("offer_id", offerId)
        .put("maximum_rubles", maximumRubles)

    fun driverBody(scope: DetourCapScope): JSONObject = scope.body()
        .put("accept", true)
        .put("confirm_detour", true)
        .put("cap_offer_id", offerId)
        .put("cap_maximum_rubles", maximumRubles)
}

internal data class DetourCapOffer(
    val offerId: String,
    val maximumRubles: Int,
    val expiresAt: Instant,
    val proposalVersion: Int,
    val passengerConfirmed: Boolean,
    val mayDecrease: Boolean = false,
) {
    val consent: DetourCapConsent get() = DetourCapConsent(offerId, maximumRubles)
}

internal data class DetourCapReceipt(
    val offerId: String,
    val maximumRubles: Int,
    val proposalVersion: Int,
    val kind: String,
)

internal object DetourCapApi {
    private fun meetingPath(bookingId: Int) = "/bookings/$bookingId/meeting-point"
    private fun path(bookingId: Int) = "${meetingPath(bookingId)}/detour-cap"

    /** A known absence of a current offer is separate from a failed read. */
    suspend fun read(bookingId: Int, owner: Long, scope: DetourCapScope): Result<DetourCapOffer?> {
        val query = "?proposal_id=${Uri.encode(scope.proposalId)}&base_version=${scope.baseVersion}"
        val result = ApiClient.authorized("GET", path(bookingId) + query, null, owner, freshRead = true)
        val failure = result.exceptionOrNull() as? ApiException
        if (failure?.status == 409 && failure.detailCode == "detour_cap_unavailable") return Result.success(null)
        return result.mapCatching { parseDetourCapOffer(it, scope) }
    }

    suspend fun quote(bookingId: Int, owner: Long, scope: DetourCapScope): Result<DetourCapOffer> =
        send("${path(bookingId)}/quote", scope.body(), owner).mapCatching { parseDetourCapOffer(it, scope) }

    suspend fun accept(
        bookingId: Int, owner: Long, scope: DetourCapScope, consent: DetourCapConsent,
    ): Result<DetourCapOffer> =
        send("${path(bookingId)}/accept", consent.passengerBody(scope), owner).mapCatching {
            parseDetourCapOffer(it, scope).also { offer ->
                require(offer.consent == consent && offer.passengerConfirmed)
            }
        }

    suspend fun answer(
        bookingId: Int, owner: Long, scope: DetourCapScope, consent: DetourCapConsent, kind: String,
    ): Result<DetourCapReceipt> =
        send("${meetingPath(bookingId)}/answer", consent.driverBody(scope), owner).mapCatching {
            parseDetourCapReceipt(it.getJSONObject("detour_cap"), scope, consent, kind)
        }

    suspend fun receipt(
        bookingId: Int, owner: Long, scope: DetourCapScope, consent: DetourCapConsent, kind: String,
    ): Result<DetourCapReceipt?> {
        val address = "${path(bookingId)}/receipts/${consent.offerId}"
        val result = ApiClient.authorized("GET", address, null, owner, freshRead = true)
        val error = result.exceptionOrNull() as? ApiException
        if (error?.status == 404 && error.detailCode == "detour_cap_unavailable") return Result.success(null)
        return result.mapCatching { parseDetourCapReceipt(it, scope, consent, kind) }
    }

    private suspend fun send(path: String, body: JSONObject, owner: Long): Result<JSONObject> =
        ApiClient.authorized(
            "POST", path, body, owner, oneShot = true, retryOnNetwork = false, withoutAuthReplay = true,
        )
}

internal fun parseDetourCapOffer(body: JSONObject, scope: DetourCapScope): DetourCapOffer {
    val version = body.capVersion(scope)
    val maximumRubles = body.capRubles()
    return DetourCapOffer(
        offerId = body.capOfferId(),
        maximumRubles = maximumRubles,
        expiresAt = body.capDeadline(),
        proposalVersion = version,
        passengerConfirmed = body.get("passenger_confirmed") as Boolean,
        mayDecrease = maximumRubles > 0 && body.opt("may_decrease") == true,
    )
}

internal fun parseDetourCapReceipt(
    body: JSONObject, scope: DetourCapScope, consent: DetourCapConsent, expectedKind: String,
): DetourCapReceipt {
    val id = body.capOfferId()
    val rubles = body.capRubles()
    val version = body.capVersion(scope)
    val kind = body.get("kind") as String
    require(id == consent.offerId && rubles == consent.maximumRubles && kind == expectedKind && kind in detourKinds)
    return DetourCapReceipt(id, rubles, version, kind)
}

internal fun isDetourCapOfferId(value: String): Boolean = offerIdPattern.matches(value)

internal fun JSONObject.capOfferId(): String =
    (get("offer_id") as String).also { require(isDetourCapOfferId(it)) }

internal fun JSONObject.capRubles(): Int =
    (get("maximum_rubles") as Int).also { require(it >= 0) }

private fun JSONObject.capVersion(scope: DetourCapScope): Int =
    (get("proposal_version") as Int).also { require(it == scope.baseVersion) }

internal fun JSONObject.capDeadline(requireExplicitUtc: Boolean = false): Instant {
    val wire = get("expires_at") as String
    val explicitUtc = wire.endsWith('Z') || wire.endsWith("+00:00")
    require(serverUtcPattern.matches(wire) && (!requireExplicitUtc || explicitUtc))
    val utc = if (explicitUtc) wire else "${wire}Z"
    return OffsetDateTime.parse(utc).toInstant()
}
