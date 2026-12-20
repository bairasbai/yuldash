package com.yuldash.app.data

import com.yuldash.app.parseIsoUtcMillis
import org.json.JSONObject

internal const val BOOKING_BAGGAGE_UNAVAILABLE = "booking_baggage_surcharge_unavailable"
internal const val BOOKING_BAGGAGE_PATH = "/bookings/with-baggage-surcharge/commands/v1"
internal const val MAX_BAGGAGE_SURCHARGE_RUBLES = 100_000
internal val baggageFareVersion = Regex("[0-9a-f]{64}")

data class BaggageFareBreakdown(
    val version: String,
    val sectionRubles: Long,
    val baggageRubles: Long,
    val detourRubles: Long?,
    val totalRubles: Long?,
)

internal data class BaggageFareQuote(
    val fare: BaggageFareBreakdown,
    val passengerAccepted: Boolean,
    val driverAccepted: Boolean,
    val canAccept: Boolean,
)

data class BaggageFareReceipt(
    val fare: BaggageFareBreakdown,
    val agreedAt: String,
    val current: Boolean,
)

internal data class BaggageFareAgreement(val quote: BaggageFareQuote?, val receipt: BaggageFareReceipt?)

internal suspend fun ApiClient.baggageSurchargeAvailable(generation: Long): Result<Boolean> =
    bookingCommandRequest("GET", "/bookings/capabilities", null, generation, apiBase())
        .map { it.opt("baggage_surcharge") == true }
        .recoverCatching {
            if (it is ApiException && it.status in setOf(404, 405)) false else throw it
        }

internal suspend fun ApiClient.getBaggageFareAgreement(bookingId: Int, generation: Long): Result<BaggageFareAgreement> =
    baggageFareRequest(bookingId, generation, null)

internal suspend fun ApiClient.acceptBaggageFareAgreement(
    bookingId: Int, generation: Long, version: String,
): Result<BaggageFareAgreement> {
    require(baggageFareVersion.matches(version))
    return baggageFareRequest(bookingId, generation, version).mapCatching {
        require(it.quote?.fare?.version == version || it.receipt?.fare?.version == version)
        it
    }
}

private suspend fun ApiClient.baggageFareRequest(
    bookingId: Int, generation: Long, version: String?,
): Result<BaggageFareAgreement> =
    bookingCommandRequest(if (version == null) "GET" else "POST", "/bookings/$bookingId/baggage-fare",
        version?.let { JSONObject().put("version", it).toString() }, generation, apiBase(),
        blockDuringDeletion = version != null, withoutAuthReplay = version != null, denialBookingId = bookingId)
        .mapCatching(::parseBaggageFareAgreement)

internal fun isBaggageSurchargeBody(body: JSONObject): Boolean =
    body.has("baggage_surcharge_rubles") || body.has("baggage_fare_accepted")

internal fun validBaggageSurchargeBody(body: JSONObject): Boolean {
    val seats = body.opt("seats") as? Int ?: return false
    val version = body.opt("expected_terms_version")
    return seats > 0 && bookingCompositionCounts(body, seats) == (seats to 0) &&
        body.opt("large_baggage") == true && body.opt("baggage_fare_accepted") == true &&
        (body.opt("baggage_surcharge_rubles") as? Int)?.let { it in 1..MAX_BAGGAGE_SURCHARGE_RUBLES } == true &&
        (body.opt("expected_price") as? Int)?.let { it > 0 } == true &&
        (version is Int && version >= 0 || version is Long && version >= 0) &&
        body.opt("expected_booking_mode") == "manual" &&
        !body.has("pay_amount") && !body.has("traveler_name") && !body.has("boarding_assistance")
}

private fun JSONObject.amount(key: String): Long = when (val value = get(key)) {
    is Int -> value.toLong()
    is Long -> value
    else -> error("Expected whole rubles: $key")
}.also { require(it in 0..Long.MAX_VALUE / 100L) }

private fun JSONObject.optionalAmount(key: String): Long? =
    if (get(key) == JSONObject.NULL) null else amount(key)

private fun JSONObject.breakdown() = BaggageFareBreakdown(
    version = (get("version") as String).also { require(baggageFareVersion.matches(it)) },
    sectionRubles = amount("section_rubles").also { require(it > 0) },
    baggageRubles = amount("baggage_rubles").also { require(it in 1L..MAX_BAGGAGE_SURCHARGE_RUBLES.toLong()) },
    detourRubles = optionalAmount("detour_rubles"),
    totalRubles = optionalAmount("total_rubles"),
).also { fare ->
    require(fare.totalRubles == fare.detourRubles?.let { fare.sectionRubles + fare.baggageRubles + it })
}

internal fun parseBaggageFareReceipt(body: JSONObject) = BaggageFareReceipt(
    fare = body.breakdown().also { require(it.totalRubles != null) },
    agreedAt = (body.get("agreed_at") as String).also { require(parseIsoUtcMillis(it) != null) },
    current = body.get("current") as Boolean,
)

private fun parseBaggageFareAgreement(body: JSONObject) = BaggageFareAgreement(
    quote = if (body.get("quote") == JSONObject.NULL) null else body.getJSONObject("quote").let {
        BaggageFareQuote(it.breakdown(), it.get("passenger_accepted") as Boolean,
            it.get("driver_accepted") as Boolean, it.get("can_accept") as Boolean)
    },
    receipt = if (body.get("receipt") == JSONObject.NULL) null else parseBaggageFareReceipt(body.getJSONObject("receipt")),
)
