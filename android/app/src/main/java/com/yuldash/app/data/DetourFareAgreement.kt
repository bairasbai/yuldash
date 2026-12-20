package com.yuldash.app.data

import org.json.JSONObject
import com.yuldash.app.parseIsoUtcMillis

data class DetourFareBreakdown(
    val version: String,
    val unitRubles: Long,
    val paidSeats: Long,
    val travelerCount: Long?,
    val baggageSeats: Long?,
    val sectionRubles: Long,
    val detourRubles: Long,
    val totalRubles: Long,
    val payMethod: String?,
)

internal data class DetourFareQuote(
    val fare: DetourFareBreakdown,
    val passengerAccepted: Boolean,
    val driverAccepted: Boolean,
    val canAccept: Boolean,
)

data class DetourFareReceipt(
    val fare: DetourFareBreakdown,
    val agreedAt: String,
    val current: Boolean,
)

internal data class DetourFareAgreement(val quote: DetourFareQuote?, val receipt: DetourFareReceipt?)

internal suspend fun ApiClient.getDetourFareAgreement(bookingId: Int, generation: Long): Result<DetourFareAgreement> =
    detourFareRequest(bookingId, generation).mapCatching(::parseDetourFareAgreement)

internal suspend fun ApiClient.acceptDetourFareAgreement(
    bookingId: Int,
    version: String,
    generation: Long,
): Result<DetourFareAgreement> =
    detourFareRequest(bookingId, generation, JSONObject().put("version", version)).mapCatching { body ->
        parseDetourFareAgreement(body).also { agreement ->
            require(agreement.quote?.fare?.version == version || agreement.receipt?.fare?.version == version)
        }
    }

private fun JSONObject.wholeNumber(key: String): Long = when (val value = get(key)) {
    is Int -> value.toLong()
    is Long -> value
    else -> error("Expected whole number: $key")
}

private fun JSONObject.count(key: String): Long = wholeNumber(key).also { require(it >= 0) }

private fun JSONObject.rubles(key: String): Long = wholeNumber(key).also {
    require(it in 0..(Long.MAX_VALUE / 100L))
}

private fun JSONObject.flag(key: String): Boolean = get(key) as Boolean

private fun JSONObject.parseDetourFareBreakdown(): DetourFareBreakdown = DetourFareBreakdown(
    version = (get("version") as String).also { require(it.isNotBlank() && it.trim() == it) },
    unitRubles = rubles("unit_rubles"),
    paidSeats = count("paid_seats").also { require(it > 0) },
    travelerCount = if (get("traveler_count") == JSONObject.NULL) null else count("traveler_count"),
    baggageSeats = if (get("baggage_seats") == JSONObject.NULL) null else count("baggage_seats"),
    sectionRubles = rubles("section_rubles"),
    detourRubles = rubles("detour_rubles"),
    totalRubles = rubles("total_rubles"),
    payMethod = if (get("pay_method") == JSONObject.NULL) null else (get("pay_method") as String).also {
        require(it in setOf("cash", "sbp", "negotiate"))
    },
).also {
    require(it.travelerCount == null || it.travelerCount in 1..it.paidSeats)
    require(it.totalRubles == it.sectionRubles + it.detourRubles)
}

internal fun parseDetourFareReceipt(body: JSONObject): DetourFareReceipt = DetourFareReceipt(
    fare = body.parseDetourFareBreakdown(),
    agreedAt = (body.get("agreed_at") as String).also { require(parseIsoUtcMillis(it) != null) },
    current = body.flag("current"),
)

internal fun parseDetourFareAgreement(body: JSONObject): DetourFareAgreement = DetourFareAgreement(
    quote = if (body.get("quote") == JSONObject.NULL) null else body.getJSONObject("quote").let {
        DetourFareQuote(
            fare = it.parseDetourFareBreakdown(),
            passengerAccepted = it.flag("passenger_accepted"),
            driverAccepted = it.flag("driver_accepted"),
            canAccept = it.flag("can_accept"),
        )
    },
    receipt = if (body.get("receipt") == JSONObject.NULL) null else parseDetourFareReceipt(body.getJSONObject("receipt")),
)
