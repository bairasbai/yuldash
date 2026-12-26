package com.yuldash.app.data

import org.json.JSONObject

internal const val BOOKING_CHILD_RESTRAINT_UNAVAILABLE = "child_restraint_booking_unavailable"
internal const val BOOKING_CHILD_RESTRAINT_PATH = "/bookings/with-child-restraint/commands/v1"

internal const val BOOKING_COMPOSITION_UNAVAILABLE = "booking_traveler_count_unavailable"
internal const val BOOKING_COMPOSITION_PATH = "/bookings/with-traveler-count/commands/v1"
internal const val ASSISTED_BOOKING_COMPOSITION_PATH = "/bookings/with-boarding-assistance-and-traveler-count/commands/v1"

private val publicCompositionFields = setOf(
    "ride_id", "seats", "pickup_stop", "dropoff_stop", "expected_price", "expected_terms_version", "expected_booking_mode",
    "expected_codriver_version",
    "pay_method", "pay_amount", "front_seat", "large_baggage", "route_detour",
    "boarding_assistance", "traveler_count", "baggage_seats", "baggage_surcharge_rubles", "baggage_fare_accepted",
    "child_restraint_mode", "child_restraint_request",
)
private val publicPlaceName = Regex("[\\p{L} .()\\-]+")
private val placeLetter = Regex("\\p{L}")
private val numberedPlacePrefix = Regex("(^| )[0-9]{1,2}-(?:е|й|я|се|сы)(?= |$)", RegexOption.IGNORE_CASE)

internal fun bookingCompositionCounts(body: JSONObject, seats: Int): Pair<Int, Int>? {
    val travelers = (body.opt("traveler_count") as? Int)?.takeIf { it in 1..seats } ?: return null
    val baggage = (body.opt("baggage_seats") as? Int)?.takeIf { it == seats - travelers } ?: return null
    return travelers to baggage
}

private fun optionalUnsignedInteger(body: JSONObject, key: String): Boolean = when (val value = body.opt(key)) {
    null -> true
    is Int -> value >= 0
    is Long -> value >= 0
    JSONObject.NULL -> key == "pay_amount"
    else -> false
}

internal fun validChildRestraintTermsVersion(body: JSONObject): Boolean =
    when (val version = body.opt("expected_terms_version")) {
        is Int -> version >= 0
        is Long -> version >= 0
        else -> false
    }

private fun publicCompositionStops(body: JSONObject, rideId: Int): Pair<String, String>? {
    if (body.keys().asSequence().any { it !in publicCompositionFields } || body.opt("ride_id") != rideId) return null
    if (isBaggageSurchargeBody(body) && !validBaggageSurchargeBody(body)) return null
    val seats = (body.opt("seats") as? Int)?.takeIf { it in 1..8 } ?: return null
    val childRestraint = BookingChildRestraintMode.fromWire(body.opt("child_restraint_mode"))
    if (body.has("child_restraint_mode") && (childRestraint == null || !validChildRestraintTermsVersion(body))) return null
    val counted = body.has("traveler_count") || body.has("baggage_seats")
    val baggage = if (counted) bookingCompositionCounts(body, seats)?.second ?: return null
        else if (childRestraint != null) 0 else return null
    if (!validChildRestraintRequest(body, childRestraint)) return null
    val assisted = body.opt("boarding_assistance") == true
    if ((baggage > 0 && body.opt("large_baggage") != true) ||
        (body.has("boarding_assistance") && !assisted) ||
        listOf("front_seat", "large_baggage", "route_detour").any { body.has(it) && body.opt(it) !is Boolean } ||
        listOf("pay_amount", "expected_price", "expected_terms_version", "expected_codriver_version")
            .any { !optionalUnsignedInteger(body, it) } ||
        (body.has("expected_booking_mode") && body.opt("expected_booking_mode") !in setOf("instant", "manual")) ||
        (body.has("pay_method") && body.opt("pay_method") !in setOf("cash", "sbp", "negotiate"))
    ) return null
    fun place(key: String): String? {
        val name = body.opt(key) as? String ?: return null
        if (name.length > 120 || !placeLetter.containsMatchIn(name)) return null
        val cleaned = name.replace(numberedPlacePrefix, "$1")
        return name.takeIf { publicPlaceName.matches(cleaned) }
    }
    val pickup = place("pickup_stop") ?: return null
    val dropoff = place("dropoff_stop") ?: return null
    return (pickup to dropoff).takeIf { pickup != dropoff }
}

/** Verify route membership before anything from this body can reach the command journal. */
internal fun keepPublicCompositionWire(rideId: Int, wireBody: String, publishedRoute: List<String>): String? {
    val (pickup, dropoff) = publicCompositionStops(JSONObject(wireBody), rideId) ?: return null
    val start = publishedRoute.indexOf(pickup)
    return wireBody.takeIf { start >= 0 && publishedRoute.indexOf(dropoff) > start }
}

/** Restore only a still-open command with the exact body and fingerprint originally prepared. */
internal fun restorePublicCompositionWire(slot: CommandIntent.Slot, now: Long = System.currentTimeMillis()): String? {
    val terms = slot.bookingTerms ?: return null
    val wire = terms.publicCompositionWire ?: return null
    if ((!terms.hasComposition && terms.childRestraintMode == null) || terms.forAnother || slot.state != CommandIntent.State.Unknown ||
        !CommandIntent.canRetry(slot, now)) return null
    return runCatching {
        val body = JSONObject(wire)
        require(publicCompositionStops(body, slot.rideId) != null)
        require((body.opt("boarding_assistance") == true) == terms.boardingAssistance)
        require(isBaggageSurchargeBody(body) == terms.baggageSurcharge)
        require(body.has("traveler_count") == terms.hasComposition)
        require(BookingChildRestraintMode.fromWire(body.opt("child_restraint_mode")) == terms.childRestraintMode)
        val snapshot = bookingCommandSnapshot(slot.rideId, body, terms)
        snapshot.wireBody?.takeIf { it == wire && snapshot.payloadHash == slot.hash }
    }.getOrNull()
}
