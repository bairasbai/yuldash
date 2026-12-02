package com.yuldash.app.data

import org.json.JSONObject

/** Принять условия, которые сейчас показаны в карточке. */
internal suspend fun ApiClient.acceptResponse(responseId: Int, offerVersion: String?): Result<Int> {
    if (offerVersion.isNullOrBlank()) {
        return Result.failure(ApiException(409, "", "request_offer_version_required"))
    }
    val body = JSONObject().put("offer_version", offerVersion)
    return authorized("POST", "/responses/$responseId/accept", body, owner = queueSessionGeneration())
        .mapCatching {
            requireNotNull(it.positiveIntId("booking_id")) { "Invalid accepted booking response" }
        }.onSuccess { Analytics.log("accept_response") }
}
