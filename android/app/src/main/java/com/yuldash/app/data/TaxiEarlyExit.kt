package com.yuldash.app.data

import org.json.JSONObject

data class TaxiEarlyExit(val version: Int, val state: TaxiEarlyExitState?)

enum class TaxiEarlyExitState(val wire: String) {
    Pending("pending"), Withdrawn("withdrawn"), Declined("declined"),
    Confirmed("confirmed"), RouteChanged("route_changed"),
}

internal const val TaxiPassengerEarlyExitReason = "passenger_request"

internal fun JSONObject.toTaxiEarlyExit(): TaxiEarlyExit? {
    val version = (opt("version") as? Int)?.takeIf { it >= 0 } ?: return null
    if (!has("state")) return null
    val state = if (isNull("state")) {
        null
    } else {
        TaxiEarlyExitState.entries.firstOrNull { it.wire == opt("state") } ?: return null
    }
    return TaxiEarlyExit(version, state)
}

internal enum class TaxiEarlyExitAction(val wire: String, val role: String, val result: TaxiEarlyExitState) {
    Request("request", "passenger", TaxiEarlyExitState.Pending),
    Withdraw("withdraw", "passenger", TaxiEarlyExitState.Withdrawn),
    Decline("decline", "driver", TaxiEarlyExitState.Declined),
    Confirm("confirm", "driver", TaxiEarlyExitState.Confirmed);

    fun isAvailable(order: InstantOrderDto): Boolean {
        val exit = order.earlyExit ?: return false
        if (order.status != "onboard" || order.boardingDisputeId != null || order.role != role) return false
        return when (this) {
            Request -> exit.state != TaxiEarlyExitState.Pending && exit.state != TaxiEarlyExitState.Confirmed
            else -> exit.state == TaxiEarlyExitState.Pending
        }
    }
}

internal class TaxiEarlyExitAttempt(val order: InstantOrderDto, val action: TaxiEarlyExitAction) {
    fun sameAssignment(snapshot: InstantOrderDto): Boolean =
        snapshot.id == order.id && snapshot.role == order.role &&
            snapshot.passengerId == order.passengerId && snapshot.driverId == order.driverId &&
            snapshot.reassigns == order.reassigns && snapshot.boardingRevision == order.boardingRevision

    fun canSend(snapshot: InstantOrderDto): Boolean =
        sameAssignment(snapshot) && order.earlyExit == snapshot.earlyExit && action.isAvailable(snapshot)

    fun wasApplied(snapshot: InstantOrderDto): Boolean {
        val before = order.earlyExit ?: return false
        val after = snapshot.earlyExit ?: return false
        if (!sameAssignment(snapshot) || after.version - 1 != before.version || after.state != action.result) return false
        return if (action == TaxiEarlyExitAction.Confirm) {
            snapshot.status == "done" && snapshot.earlyFinishReason == TaxiPassengerEarlyExitReason
        } else snapshot.status == "onboard"
    }
}

internal suspend fun ApiClient.postTaxiEarlyExit(
    attempt: TaxiEarlyExitAttempt, generation: Long, canSubmit: () -> Boolean,
): Result<InstantOrderDto> {
    val order = attempt.order
    val exit = order.earlyExit
    if (exit == null || !attempt.canSend(order) || !canSubmit()) {
        return Result.failure(IllegalStateException("Taxi early exit action unavailable"))
    }
    val body = JSONObject()
        .put("action", attempt.action.wire)
        .put("version", exit.version)
        .put("boarding_revision", order.boardingRevision)
        .put("reassigns", order.reassigns)
    return taxiAttemptPost("/instant/orders/${order.id}/early-exit", body, generation, admitWire = canSubmit)
        .mapCatching { it.toInstantOrderSnapshot().also { updated -> require(attempt.wasApplied(updated)) } }
}
