package com.yuldash.app.data

import android.os.SystemClock
import java.util.concurrent.TimeUnit
import org.json.JSONObject

/** Независимые проверки возраста по часам устройства и времени с загрузки. */
internal class TaxiArrivalFix(
    val lat: Double,
    val lng: Double,
    val measuredAtMs: Long,
    val measuredNanos: Long,
) {
    fun isFresh(
        nowMs: Long = System.currentTimeMillis(),
        nowNanos: Long = SystemClock.elapsedRealtimeNanos(),
    ): Boolean = lat in -90.0..90.0 && lng in -180.0..180.0 && (lat != 0.0 || lng != 0.0) &&
        measuredAtMs > 0 && nowMs - measuredAtMs in 0L..TimeUnit.MINUTES.toMillis(1) &&
        measuredNanos > 0 && nowNanos - measuredNanos in 0L..TimeUnit.MINUTES.toNanos(1)
}

/** Отметка и повторная проверка на месте. Время начала ожидания назначает сервер. */
internal suspend fun ApiClient.instantArrived(
    id: Int, reassigns: Int, expectedGeneration: Long = queueSessionGeneration(),
    fix: TaxiArrivalFix? = null, boardingRevision: Int = 0, canSendLocation: () -> Boolean = { false },
): Result<InstantOrderDto> {
    val proof = fix?.takeIf { canSendLocation() && it.isFresh() }
    val body = JSONObject().put("reassigns", reassigns)
    if (proof != null) {
        body.put("lat", proof.lat).put("lng", proof.lng)
            .put("measured_at", java.time.Instant.ofEpochMilli(proof.measuredAtMs).toString())
    }
    return taxiAttemptPost(
        "/instant/orders/$id/arrived".withBoardingRevision(boardingRevision), body, expectedGeneration,
        admitWire = { isCurrentSession(expectedGeneration) && (proof == null || (canSendLocation() && proof.isFresh())) },
    ).mapCatching {
        it.toInstantOrderSnapshot().also { order ->
            require(order.id == id && order.role == "driver" && order.status == "arriving" && order.reassigns == reassigns)
        }
    }
}
