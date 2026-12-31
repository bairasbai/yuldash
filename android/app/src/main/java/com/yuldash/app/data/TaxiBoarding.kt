package com.yuldash.app.data

import org.json.JSONObject

/** Отсутствующая версия у прежних заказов не меняет путь запроса. */
internal fun String.withBoardingRevision(revision: Int) =
    if (revision > 0) "$this?boarding_revision=$revision" else this

internal suspend fun ApiClient.instantOnboard(
    id: Int, boardingRevision: Int = 0, generation: Long = queueSessionGeneration(),
): Result<InstantOrderDto> =
    taxiAttemptPost("/instant/orders/$id/onboard".withBoardingRevision(boardingRevision), JSONObject(), generation)
        .mapCatching { it.toInstantOrderSnapshot().also { order -> require(order.id == id) } }

internal suspend fun ApiClient.instantDone(
    id: Int, boardingRevision: Int = 0, generation: Long = queueSessionGeneration(),
): Result<InstantOrderDto> =
    taxiAttemptPost("/instant/orders/$id/done".withBoardingRevision(boardingRevision), JSONObject(), generation)
        .mapCatching { it.toInstantOrderSnapshot().also { order -> require(order.id == id) } }

/** KEEP завершает разбор только этой посадки. Обычные действия поездки остаются доступны. */
internal val InstantOrderDto.canDisputeBoarding: Boolean
    get() = status == "onboard" && boardingDisputeId == null && !boardingReviewed

internal suspend fun ApiClient.disputeBoarding(
    shown: InstantOrderDto, generation: Long,
): Result<InstantOrderDto> {
    if (!shown.canDisputeBoarding) return Result.failure(IllegalStateException("Boarding review unavailable"))
    val body = JSONObject().put("expected_boarding_revision", shown.boardingRevision)
    return taxiAttemptPost("/instant/orders/${shown.id}/boarding-dispute", body, generation)
        .mapCatching {
            it.toInstantOrderSnapshot().also { reply ->
                require(reply.id == shown.id && reply.role == shown.role && reply.status == "onboard")
                require(reply.boardingRevision > shown.boardingRevision &&
                    (reply.boardingDisputeId != null || reply.boardingReviewed))
            }
        }
}
