package com.yuldash.app

import androidx.compose.runtime.Composable
import java.time.Duration
import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import kotlin.math.ceil

@Composable
internal fun taxiDriverPayMethodShortLabel(method: String): String = when (method) {
    "cash" -> appText("Наличные", "Ҡулаҡса")
    "sbp" -> appText("СБП", "СБП")
    else -> appText("По договору", "Килешеү буйынса")
}

private fun taxiDriverCancelledInstant(iso: String?): Instant? {
    val value = iso?.trim().orEmpty()
    if (value.isEmpty()) return null
    return runCatching { Instant.parse(value) }.getOrNull()
        ?: runCatching { OffsetDateTime.parse(value).toInstant() }.getOrNull()
        ?: runCatching { LocalDateTime.parse(value.removeSuffix("Z")).toInstant(ZoneOffset.UTC) }.getOrNull()
}

internal fun taxiDriverCancelledTime(iso: String?): String? = taxiDriverCancelledInstant(iso)
    ?.atZone(ZoneId.systemDefault())
    ?.format(DateTimeFormatter.ofPattern("HH:mm"))

internal fun taxiDriverCancelledRequiredWaitMinutes(waitingStartedAt: String?, noShowAt: String?): Int? {
    val start = taxiDriverCancelledInstant(waitingStartedAt) ?: return null
    val end = taxiDriverCancelledInstant(noShowAt) ?: return null
    val seconds = Duration.between(start, end).seconds
    if (seconds <= 0L) return null
    return ceil(seconds / 60.0).toInt().coerceAtLeast(1)
}
