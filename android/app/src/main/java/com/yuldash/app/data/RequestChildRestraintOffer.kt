package com.yuldash.app.data

internal data class RequestChildRestraintEdit(val count: ChildRestraintCount?)

internal data class RequestChildRestraintOffer(
    val version: String,
    val rideId: Int,
    val count: ChildRestraintCount,
    val pickup: String,
    val dropoff: String,
    val vehicle: String,
    val price: Int,
)

internal suspend fun ApiClient.canRequestChildRestraintOffer(owner: Long): Result<Boolean> =
    authorized("GET", "/requests/capabilities", null, owner)
        .map { it.opt("child_restraint_offer") == true }

internal suspend fun ApiClient.requestChildRestraintOffer(
    requestId: Int, rideId: Int, price: Int, owner: Long,
): Result<RequestChildRestraintOffer> =
    authorized("GET", "/requests/$requestId/child-restraint-offer?ride_id=$rideId&price=$price", null, owner)
        .mapCatching { body ->
            val count = checkNotNull(readChildRestraintCount(body.optJSONObject("child_restraint_request")))
            val version = (body.opt("version") as? String)?.takeIf { it.isNotBlank() }
            require(body.positiveIntId("ride_id") == rideId && body.opt("price") == price && count.total > 0)
            RequestChildRestraintOffer(
                checkNotNull(version), rideId, count,
                checkNotNull((body.opt("pickup_stop") as? String)?.takeIf { it.isNotBlank() }),
                checkNotNull((body.opt("dropoff_stop") as? String)?.takeIf { it.isNotBlank() }),
                (body.opt("vehicle") as? String)?.takeIf { it.isNotBlank() } ?: error("Missing vehicle"),
                price,
            )
        }
