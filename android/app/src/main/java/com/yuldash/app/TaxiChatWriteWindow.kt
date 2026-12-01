package com.yuldash.app

import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneOffset

internal fun taxiChatDeadline(status: String, until: String?): Long? {
    if (status != "done" || until.isNullOrBlank()) return null
    return runCatching { OffsetDateTime.parse(until).toInstant().toEpochMilli() }.getOrNull()
        ?: runCatching { LocalDateTime.parse(until).toInstant(ZoneOffset.UTC).toEpochMilli() }.getOrNull()
}

internal fun taxiChatCanWrite(status: String, deadline: Long?, now: Long): Boolean = when (status) {
    "accepted", "arriving", "onboard" -> true
    "done" -> deadline != null && now < deadline
    else -> false
}
