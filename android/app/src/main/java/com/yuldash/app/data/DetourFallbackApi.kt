package com.yuldash.app.data

import org.json.JSONObject

internal enum class FallbackActor { Driver, Passenger }

internal enum class FallbackDecision(val wire: String) {
    Accept("accept"), Decline("decline"), Withdraw("withdraw"),
}

internal data class FallbackTarget(
    val kind: String,
    val agreementId: String,
    val agreementVersion: Int,
    val stop: String,
)

internal data class PendingFallbackOffer(
    val id: String,
    val revision: Int,
    val target: FallbackTarget,
)

internal data class FallbackOfferState(
    val revision: Int,
    val targets: List<FallbackTarget>,
    val pending: PendingFallbackOffer?,
    val canAccept: Boolean,
)

internal data class FallbackOfferReceipt(
    val id: String,
    val revision: Int,
    val decision: FallbackDecision?,
)

/** The exact body is retained only in the live card's memory. */
internal data class FallbackOfferCommand(
    val id: String,
    val revision: Int,
    val target: FallbackTarget,
    val decision: FallbackDecision? = null,
) {
    fun permitted(state: FallbackOfferState?, actor: FallbackActor): Boolean {
        state ?: return false
        return when (decision) {
            null -> actor == FallbackActor.Driver && state.pending == null &&
                state.revision == revision - 1 && target in state.targets
            FallbackDecision.Accept -> actor == FallbackActor.Passenger && state.canAccept && matches(state.pending)
            FallbackDecision.Decline -> actor == FallbackActor.Passenger && matches(state.pending)
            FallbackDecision.Withdraw -> actor == FallbackActor.Driver && matches(state.pending)
        }
    }

    private fun matches(offer: PendingFallbackOffer?) =
        offer != null && offer.id == id && offer.revision == revision && offer.target == target

    fun body(): JSONObject = JSONObject()
        .put("offer_id", id)
        .put("kind", target.kind)
        .put("agreement_id", target.agreementId)
        .put("agreement_version", target.agreementVersion)
        .apply {
            if (decision == null) put("expected_revision", revision - 1)
            else put("revision", revision).put("decision", decision.wire)
        }
}

internal object DetourFallbackApi {
    private fun path(bookingId: Int) = "/bookings/$bookingId/detour/fallback-offer"

    suspend fun state(bookingId: Int, owner: Long, actor: FallbackActor): Result<FallbackOfferState?> {
        val result = ApiClient.authorized("GET", path(bookingId), null, owner, freshRead = true)
        val failure = result.exceptionOrNull() as? ApiException
        if (failure?.status == 404 || failure?.detailCode == "detour_fallback_stage") return Result.success(null)
        return result.mapCatching { parseFallbackOfferState(it, actor) }
    }

    suspend fun receipt(bookingId: Int, owner: Long, id: String, revision: Int): Result<FallbackOfferReceipt?> =
        ApiClient.authorized("GET", "${path(bookingId)}?offer_id=${android.net.Uri.encode(id)}", null, owner, freshRead = true)
            .mapCatching {
                if (it.get("receipt") == JSONObject.NULL) null
                else parseFallbackReceipt(it.getJSONObject("receipt"), id, revision)
            }

    suspend fun send(bookingId: Int, owner: Long, command: FallbackOfferCommand): Result<FallbackOfferReceipt> =
        ApiClient.authorized(
            "POST", path(bookingId) + if (command.decision == null) "" else "/answer",
            command.body(), owner, oneShot = true, retryOnNetwork = false, withoutAuthReplay = true,
        ).mapCatching {
            parseFallbackReceipt(it, command.id, command.revision).also { receipt ->
                require(receipt.decision == command.decision)
            }
        }
}

internal fun parseFallbackOfferState(body: JSONObject, actor: FallbackActor): FallbackOfferState {
    val revision = body.fallbackInteger("revision", min = 0)
    val pending = if (body.get("pending") == JSONObject.NULL) null else body.getJSONObject("pending").let {
        val offerRevision = it.fallbackInteger("revision", min = 1)
        require(offerRevision == revision)
        PendingFallbackOffer(it.fallbackId("offer_id"), offerRevision, it.fallbackTarget())
    }
    val allowedToPropose = body.get("can_propose") as Boolean
    val allowedToAccept = body.get("can_accept") as Boolean
    val targets = if (actor == FallbackActor.Driver && allowedToPropose && pending == null) {
        val items = body.getJSONArray("targets")
        List(items.length()) { items.getJSONObject(it).fallbackTarget() }
    } else emptyList()
    return FallbackOfferState(revision, targets, pending, actor == FallbackActor.Passenger && pending != null && allowedToAccept)
}

internal fun parseFallbackReceipt(body: JSONObject, id: String, revision: Int): FallbackOfferReceipt {
    require(body.fallbackId("offer_id") == id && body.fallbackInteger("revision", min = 1) == revision)
    val outcome = if (!body.has("decision")) null else {
        val wire = body.get("decision") as String
        FallbackDecision.entries.single { it.wire == wire }
    }
    return FallbackOfferReceipt(id, revision, outcome)
}

private fun JSONObject.fallbackTarget(): FallbackTarget {
    val kind = get("kind") as String
    val stop = get("fallback") as String
    require(kind in detourKinds && stop.isNotBlank())
    return FallbackTarget(kind, fallbackId("agreement_id"), fallbackInteger("agreement_version", min = 0), stop)
}

private fun JSONObject.fallbackId(key: String): String = (get(key) as String).also {
    require(it.isNotBlank() && it.length <= 40)
}

private fun JSONObject.fallbackInteger(key: String, min: Int): Int =
    (get(key) as Int).also { require(it >= min) }
