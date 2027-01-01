package com.yuldash.app

/** Сервер обычно шлёт наивный UTC ISO, но принимаем также Z/offset и безопасно отвергаем мусор. */
internal fun isoUtcToEpochMs(iso: String): Long? {
    val value = iso.trim()
    if (value.isEmpty()) return null
    return runCatching { java.time.Instant.parse(value).toEpochMilli() }.getOrNull()
        ?: runCatching { java.time.OffsetDateTime.parse(value).toInstant().toEpochMilli() }.getOrNull()
        ?: runCatching {
            java.time.LocalDateTime.parse(value.removeSuffix("Z"))
                .toInstant(java.time.ZoneOffset.UTC).toEpochMilli()
        }.getOrNull()
}

/**
 * Остаток серверного окна оффера. null/пустая/битая дата = 0: в спорной ситуации заказ
 * не принимаем, потому что сервер мог уже отдать его другому водителю.
 */
internal fun instantOfferRemainingMillis(offerExpiresAt: String?, nowMillis: Long): Long {
    val expiresAt = offerExpiresAt?.let(::isoUtcToEpochMs) ?: return 0L
    if (expiresAt <= nowMillis) return 0L
    return expiresAt - nowMillis
}

/** Целые секунды для UI, округлённые вверх, чтобы «1 с» не исчезала раньше дедлайна. */
internal fun instantOfferSecondsLeft(offerExpiresAt: String?, nowMillis: Long): Int {
    val remaining = instantOfferRemainingMillis(offerExpiresAt, nowMillis)
    if (remaining <= 0L) return 0
    val seconds = remaining / 1_000L + if (remaining % 1_000L == 0L) 0L else 1L
    return seconds.coerceAtMost(Int.MAX_VALUE.toLong()).toInt()
}
