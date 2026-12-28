package com.yuldash.app.data

import org.json.JSONObject

/** Причина относится к событию, даже если водителю снова предложили тот же заказ. */
internal class TaxiDeclineEvent(val orderId: Int, val eventId: Int, val generation: Long)

internal suspend fun ApiClient.instantDecline(
    id: Int, offerExpiresAt: String?, trackReason: Boolean, expectedGeneration: Long,
): Result<TaxiDeclineEvent?> {
    if (id <= 0 || offerExpiresAt.isNullOrBlank()) return Result.failure(IllegalArgumentException())
    // Версия на сервере сравнивается как строка. Сохраняем исходную точность и часовой пояс.
    val body = JSONObject().put("offer_expires_at", offerExpiresAt).put("track_reason", trackReason)
    return taxiAttemptPost("/instant/orders/$id/decline", body, expectedGeneration).mapCatching { reply ->
        require(reply.opt("id") == id && !(reply.opt("status") as? String).isNullOrBlank())
        val event = reply.opt("decline_event_id") as? Int
        if (trackReason && event != null && event > 0) TaxiDeclineEvent(id, event, expectedGeneration)
        else null // Старый сервер или отказ без записи события.
    }
}

internal suspend fun ApiClient.instantDeclineReason(event: TaxiDeclineEvent, reason: String): Result<Unit> =
    taxiAttemptPost("/instant/orders/${event.orderId}/decline-reason",
        JSONObject().put("decline_id", event.eventId).put("reason", reason), event.generation).map { }
