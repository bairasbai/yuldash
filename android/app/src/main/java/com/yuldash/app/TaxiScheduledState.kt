package com.yuldash.app

import com.yuldash.app.data.ApiException
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.ScheduledOrdersDto
import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneOffset

/** Время с сервера без смещения означает UTC. */
internal fun scheduledOrderTime(iso: String?): Long? {
    if (iso.isNullOrBlank()) return null
    return try {
        Instant.parse(iso).toEpochMilli()
    } catch (_: Exception) {
        try {
            OffsetDateTime.parse(iso).toInstant().toEpochMilli()
        } catch (_: Exception) {
            try {
                LocalDateTime.parse(iso).toInstant(ZoneOffset.UTC).toEpochMilli()
            } catch (_: Exception) {
                null
            }
        }
    }
}

/** Положительное время округляем вверх, 0 означает наступление срока. */
internal fun scheduledMinutesUntil(iso: String?, nowMs: Long): Long? {
    val remaining = (scheduledOrderTime(iso) ?: return null) - nowMs
    return if (remaining <= 0L) 0L else (remaining - 1L) / 60_000L + 1L
}

internal fun shouldShowActivatedScheduled(
    status: String, scheduledAt: String?, waitUntil: String?, nowMs: Long = System.currentTimeMillis(),
): Boolean {
    if (scheduledAt.isNullOrBlank() || status == "scheduled") return false
    val terminal = status == "done" || status == "cancelled" || status == "expired"
    val waitingQueue = status == "expired" && (scheduledOrderTime(waitUntil) ?: 0L) > nowMs
    return !terminal || waitingQueue
}

internal fun shouldRefreshAfterActivationFailure(error: Throwable): Boolean =
    error !is ApiException || error.status != 409 || error.detailCode != "scheduled_return_unavailable"

internal fun ScheduledOrdersDto.withScheduledTimeout(order: InstantOrderDto) = copy(
    scheduled = scheduled.filterNot { it.id == order.id },
    activated = listOf(order) + activated.filterNot { it.id == order.id },
)

internal fun InstantOrderDto.needsDeadlineCheck(nowMs: Long): Boolean =
    scheduledMinutesUntil(scheduledPickupDeadline, nowMs) == 0L

internal fun ScheduledOrdersDto.nextScheduleTick(nowMs: Long): Long =
    (scheduled.asSequence() + activated.asSequence().filter { it.isSearching })
        .mapNotNull { scheduledOrderTime(it.scheduledPickupDeadline) }
        .filter { it > nowMs }
        .fold(30_000L) { delay, deadline -> minOf(delay, deadline - nowMs) }

internal fun InstantOrderDto.isOwnScheduledTimeout(ownerId: Int?): Boolean =
    isScheduledTimeout && id > 0 && role == "passenger" && (passengerId == null || passengerId == ownerId) &&
        scheduledOrderTime(scheduledAt) != null

internal fun mergeScheduledOrders(
    loaded: ScheduledOrdersDto,
    recent: List<InstantOrderDto>?,
    previous: List<InstantOrderDto>,
    shownPending: Set<Int> = emptySet(),
    ownerId: Int? = null,
    recentIsFresh: Boolean = true,
): ScheduledOrdersDto {
    val visible = loaded.activated.associateByTo(linkedMapOf()) { it.id }
    val pending = loaded.scheduled.mapTo(mutableSetOf()) { it.id }
    val promoted = mutableSetOf<Int>()
    val shown = previous.mapTo(mutableSetOf()) { it.id }
    for (order in previous) {
        if (recent == null || (order.isTerminal && !order.isWaitingQueue)) visible.putIfAbsent(order.id, order)
    }
    for (order in recent.orEmpty()) {
        // /mine загружается после /scheduled. Старый снимок при сбое /mine такого приоритета не имеет.
        if (order.id in pending) {
            if (recentIsFresh && order.id > 0 && order.role == "passenger" &&
                (order.passengerId == null || order.passengerId == ownerId) &&
                scheduledOrderTime(order.scheduledAt) != null && (order.isSearching || order.isActive || order.isTerminal)
            ) {
                promoted += order.id
                visible[order.id] = order
            }
            continue
        }
        if (shouldShowActivatedScheduled(order.status, order.scheduledAt, order.waitUntil) ||
            (order.isTerminal && (order.id in shown || order.id in visible || order.id in shownPending))
        ) visible[order.id] = order
    }
    // Подтверждённое закрытие окончательно, даже если /mine не ответил и есть старый снимок.
    for (order in loaded.closed) {
        if (!order.isOwnScheduledTimeout(ownerId)) continue
        promoted += order.id
        visible[order.id] = order
    }
    val scheduled = loaded.scheduled.filterNot { it.id in promoted }
    scheduled.forEach { visible.remove(it.id) }
    return ScheduledOrdersDto(scheduled, visible.values.toList())
}
