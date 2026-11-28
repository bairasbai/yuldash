package com.yuldash.app.data

import kotlinx.coroutines.CancellationException

internal sealed interface DriverAcceptResult {
    data class Accepted(val order: InstantOrderDto) : DriverAcceptResult
    data object Changed : DriverAcceptResult
    data object Unknown : DriverAcceptResult
    data object NotSent : DriverAcceptResult
    data object SessionChanged : DriverAcceptResult
}

private val acceptRevisionPattern = Regex("[0-9a-f]{64}")

internal suspend fun submitShownDriverOffer(
    orderId: Int,
    offerExpiresAt: String?,
    revision: String?,
    driverId: Int,
    sameOwner: () -> Boolean,
    submit: suspend (Int, String, String) -> Result<InstantOrderDto>,
): DriverAcceptResult {
    if (!sameOwner()) return DriverAcceptResult.SessionChanged
    if (orderId <= 0 || driverId <= 0 || offerExpiresAt == null || offerExpiresAt.length !in 1..40 ||
        revision == null || !acceptRevisionPattern.matches(revision)
    ) return DriverAcceptResult.NotSent
    val result = try {
        submit(orderId, offerExpiresAt, revision)
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (failure: Exception) {
        Result.failure(failure)
    }
    val error = result.exceptionOrNull()
    if (error is CancellationException) throw error
    if (!sameOwner()) return DriverAcceptResult.SessionChanged
    if (error is ApiException && error.status == 409 && error.detailCode == "taxi_offer_changed") {
        return DriverAcceptResult.Changed
    }
    val order = result.getOrNull()
    return if (order != null && order.id == orderId && order.driverId == driverId &&
        order.role == "driver" && order.status == "accepted"
    ) DriverAcceptResult.Accepted(order) else DriverAcceptResult.Unknown
}
