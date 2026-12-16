package com.yuldash.app.data

import org.json.JSONObject

data class TaxiCancelFeeParts(
    val baseKop: Int,
    val pickupKop: Int,
    val waitingKop: Int,
    val totalKop: Int,
) {
    fun matches(amountKop: Int): Boolean =
        amountKop > 0 && totalKop == amountKop &&
            baseKop >= 0 && pickupKop >= 0 && waitingKop >= 0 &&
            baseKop.toLong() + pickupKop + waitingKop == amountKop.toLong()
}

// optInt округляет дроби и принимает строки. Не объясняем сумму по повреждённым данным.
internal fun JSONObject.taxiCancelFeeParts(): TaxiCancelFeeParts? {
    val parts = optJSONObject("cancel_fee_parts") ?: return null
    fun JSONObject.kop(key: String): Int? = when (val raw = opt(key)) {
        is Int -> raw.takeIf { it >= 0 }
        is Long -> if (raw in 0L..Int.MAX_VALUE.toLong()) raw.toInt() else null
        else -> null
    }
    val key = if (optString("status") == "cancelled") "cancel_fee_kop" else "cancel_fee_now_kop"
    val amount = kop(key) ?: return null
    return TaxiCancelFeeParts(
        parts.kop("base_kop") ?: return null,
        parts.kop("pickup_kop") ?: return null,
        parts.kop("waiting_kop") ?: return null,
        parts.kop("total_kop") ?: return null,
    ).takeIf { it.matches(amount) }
}
