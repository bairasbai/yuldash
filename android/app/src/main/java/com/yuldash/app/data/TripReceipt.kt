package com.yuldash.app.data

import org.json.JSONObject

/** Квитанция завершённой поездки (GET /trips/{booking_id}/receipt).
 *  amount — ₽; pay_method: cash|sbp|negotiate; role — «passenger»|«driver» (чья витрина). */
data class TripReceiptDto(
    val bookingId: Int, val rideId: Int, val role: String,
    val fromCity: String, val toCity: String, val departAt: String,
    val seats: Int, val amount: Int, val payMethod: String, val paid: Boolean,
    val driverName: String, val driverVerified: Boolean,
    val counterpartyName: String = "",
    val myStars: Int = 0,
    val myRatingTags: String = "", val counterpartyId: Int = 0, val problemReportSec: Int = 0,  // «Сообщить о проблеме» пассажиру после поездки (PR174)
    val canRate: Boolean = false,   // срок оценки ещё открыт — «Оценить водителя» в квитанции (приёмка 18.10, п.7)
    val pickupStop: String? = null, val dropoffStop: String? = null,
    val cardPayment: Boolean = false,
    val cardPaymentObligation: Boolean = false,
    val completedContactDeadlineElapsedMs: Long? = null,
    val detourFareAgreement: DetourFareReceipt? = null,
    val baggageFareAgreement: BaggageFareReceipt? = null,
)

internal fun parseCompletedContactDeadline(o: JSONObject, startedElapsedMs: Long?): Long? {
    val started = startedElapsedMs?.takeIf { it >= 0L } ?: return null
    val remaining = when (val value = o.opt("completed_contact_remaining_ms")) {
        is Int -> value.toLong()
        is Long -> value
        else -> return null
    }
    if (remaining <= 0L || remaining > Long.MAX_VALUE - started) return null
    return started + remaining
}

/** Keep raw null / empty / published stop values distinct; legacy is never guessed. */
internal fun parseTripReceiptDto(o: JSONObject, startedElapsedMs: Long? = null): TripReceiptDto = TripReceiptDto(
    bookingId = o.optInt("booking_id"),
    rideId = o.optInt("ride_id"),
    role = o.optString("role"),
    fromCity = o.optString("from_city"),
    toCity = o.optString("to_city"),
    departAt = o.optString("depart_at"),
    seats = o.optInt("seats"),
    amount = o.optInt("amount"),
    payMethod = o.optString("pay_method"),
    paid = o.optBoolean("paid"),
    driverName = o.optString("driver_name"),
    driverVerified = o.optBoolean("driver_verified"),
    counterpartyName = o.optString("counterparty_name"),
    myStars = o.optInt("my_stars"),
    myRatingTags = o.optString("my_rating_tags"), counterpartyId = o.optInt("counterparty_id"), problemReportSec = o.optInt("problem_report_sec"),
    canRate = o.optBoolean("can_rate"),
    cardPayment = o.optBoolean("card_payment", false),
    cardPaymentObligation = o.optBoolean("card_payment_obligation", false),
    pickupStop = if (o.isNull("pickup_stop")) null else o.optString("pickup_stop"),
    dropoffStop = if (o.isNull("dropoff_stop")) null else o.optString("dropoff_stop"),
    completedContactDeadlineElapsedMs = if (o.optString("role") == "driver") parseCompletedContactDeadline(o, startedElapsedMs) else null,
    detourFareAgreement = o.optJSONObject("detour_fare_agreement")?.let {
        runCatching { parseDetourFareReceipt(it) }.getOrNull()
    },
    baggageFareAgreement = o.optJSONObject("baggage_fare_agreement")?.let {
        runCatching { parseBaggageFareReceipt(it) }.getOrNull()
    },
)
