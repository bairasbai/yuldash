package com.yuldash.app.data

import org.json.JSONObject

data class TaxiPriceConsent(
    val id: String,
    val reason: String,
    val previousKop: Int,
    val totalKop: Int,
)

internal fun JSONObject.toTaxiConsent(): TaxiPriceConsent? {
    fun amount(key: String): Int? = when (val value = opt(key)) {
        is Int -> value.takeIf { it >= 0 }
        is Long -> value.takeIf { it in 0L..Int.MAX_VALUE.toLong() }?.toInt()
        else -> null
    }
    val id = (opt("id") as? String)?.takeIf { it.isNotBlank() } ?: return null
    val reason = opt("reason") as? String ?: return null
    if (reason != "pickup" && reason != "scheduled") return null
    val previous = amount("previous_kop") ?: return null
    val total = amount("total_kop") ?: return null
    return TaxiPriceConsent(id, reason, previous, total).takeIf { total > previous }
}

internal fun InstantEstimateDto.visiblePriceKop(selected: String): Int? {
    if (category != selected || options.any { it.category == selected && !it.open }) return null
    return priceToPay.takeIf { it in 0..(Int.MAX_VALUE / 100) }?.times(100)
}

internal suspend fun confirmTaxiPrice(order: InstantOrderDto, generation: Long): Result<InstantOrderDto> {
    val proposal = order.priceConsent
    val owner = ApiClient.myUserId()
    if (!ApiClient.isCurrentSession(generation) || owner == null || order.role != "passenger" ||
        (order.passengerId != null && order.passengerId != owner) || order.id <= 0 || proposal == null ||
        !(order.isSearching || order.status == "scheduled")
    ) return Result.failure(IllegalStateException("Inactive taxi proposal"))
    return ApiClient.taxiAttemptPost(
        "/instant/orders/${order.id}/price-consent",
        JSONObject().put("proposal_id", proposal.id).put("max_price_kop", proposal.totalKop),
        generation,
    ).mapCatching { response ->
        response.toInstantOrderDto().also {
            check(ApiClient.isCurrentSession(generation) && it.id == order.id && it.role == "passenger")
            check(it.passengerId == null || it.passengerId == owner)
        }
    }
}
