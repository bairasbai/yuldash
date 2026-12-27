package com.yuldash.app.data

import org.json.JSONObject

data class ChildRestraintCount(val seats: Int, val boosters: Int) {
    val total: Int get() = seats + boosters

    internal fun toJson(): JSONObject = JSONObject().put("seats", seats).put("boosters", boosters)

    internal fun fits(stock: ChildRestraintCount, travelers: Int): Boolean =
        seats in 0..stock.seats && boosters in 0..stock.boosters && total in 1..travelers

    companion object {
        internal val Empty = ChildRestraintCount(0, 0)
        internal const val MaxPerKind = 8
    }
}

data class DriverChildRestraint(val request: ChildRestraintCount, val confirmed: Boolean, val termsVersion: Long?)
internal data class ChildRestraintCapabilities(val choice: Boolean, val driver: Boolean)

internal fun readChildRestraintCount(body: JSONObject?): ChildRestraintCount? {
    val value = body ?: return null
    if (value.length() != 2) return null
    val seats = (value.opt("seats") as? Int)?.takeIf { it in 0..ChildRestraintCount.MaxPerKind } ?: return null
    val boosters = (value.opt("boosters") as? Int)?.takeIf { it in 0..ChildRestraintCount.MaxPerKind } ?: return null
    return ChildRestraintCount(seats, boosters)
}

internal fun childRestraintVersion(value: Any?): Long? = when (value) {
    is Int -> value.toLong().takeIf { it >= 0 }
    is Long -> value.takeIf { it >= 0 }
    else -> null
}

internal fun validChildRestraintRequest(body: JSONObject, mode: BookingChildRestraintMode?): Boolean {
    if (mode != BookingChildRestraintMode.Driver) return !body.has("child_restraint_request")
    val count = readChildRestraintCount(body.optJSONObject("child_restraint_request")) ?: return false
    val travelers = if (body.has("traveler_count") || body.has("baggage_seats")) {
        val seats = (body.opt("seats") as? Int) ?: return false
        if (body.has("traveler_name")) return false
        bookingCompositionCounts(body, seats)?.first ?: return false
    } else 1
    return count.total in 1..travelers
}

internal fun readDriverChildRestraint(body: JSONObject, status: String, role: String): DriverChildRestraint? {
    if (role !in setOf("passenger", "driver") ||
        readBookingChildRestraint(body, status) != BookingChildRestraintMode.Driver) return null
    val request = readChildRestraintCount(body.optJSONObject("child_restraint_request"))?.takeIf { it.total > 0 } ?: return null
    val confirmed = (body.opt("child_restraint_confirmed") as? Boolean) ?: return null
    if (confirmed != (status != "pending")) return null
    val version = if (!confirmed && role == "driver") childRestraintVersion(body.opt("child_restraint_terms_version")) else null
    return DriverChildRestraint(request, confirmed, version)
}

internal suspend fun updateRideChildRestraintStock(
    generation: Long, rideId: Int, version: Long, stock: ChildRestraintCount,
): Result<Unit> {
    val owner = BookingCommandApi.commandOwner(generation).getOrElse { return Result.failure(it) }
    val body = JSONObject().put("stock", stock.toJson()).put("expected_terms_version", version)
    return ApiClient.bookingCommandRequest("POST", "/rides/$rideId/child-restraint-stock",
        body.toString(), generation, owner.base, blockDuringDeletion = true).mapCatching {
        require(readChildRestraintCount(it.optJSONObject("stock")) == stock)
        require(childRestraintVersion(it.opt("terms_version"))?.let { applied -> applied >= version } == true)
    }
}

internal data class ChildRestraintConfirmation(val version: Long, val assisted: Boolean) {
    fun toJson(): JSONObject = JSONObject()
        .put("child_restraint_confirmed", true)
        .put("expected_terms_version", version)
        .apply { if (assisted) put("boarding_assistance_seen", true) }

    companion object {
        fun fromJournal(row: JSONObject): ChildRestraintConfirmation? {
            val version = childRestraintVersion(row.opt("restraint_version")) ?: return null
            val assisted = row.opt("restraint_assisted") as? Boolean ?: return null
            return ChildRestraintConfirmation(version, assisted)
        }
    }
}
