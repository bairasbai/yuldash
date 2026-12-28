package com.yuldash.app.data

import org.json.JSONObject
import java.time.LocalDateTime
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.time.temporal.TemporalQueries

/** Активный шаринг поездки близкому (B7c): id для отзыва, к какому контакту, готовая live-ссылка. */
data class TripShareDto(
    val id: Int,
    val contactId: Int,
    val link: String? = null,
    val expiresAtMs: Long? = null, // null — старый ответ без срока, 0 — повреждённый срок, доступ закрыт.
)

/** Сервер отдаёт ISO с дробными секундами. Без смещения это UTC, не часовой пояс телефона. */
internal fun serverDeadlineMs(value: String?): Long? {
    if (value.isNullOrBlank()) return null
    return runCatching {
        val parsed = DateTimeFormatter.ISO_DATE_TIME.parse(value)
        val offset = parsed.query(TemporalQueries.offset()) ?: ZoneOffset.UTC
        LocalDateTime.from(parsed).toInstant(offset).toEpochMilli()
    }.getOrNull()
}

/** Разбор TripShare с сервера → id/contact_id/token + готовый live-URL (или null, старый сервер). */
internal fun parseTripShare(j: JSONObject): TripShareDto? {
    val id = j.optInt("id", 0)
    if (id == 0) return null
    return TripShareDto(
        id = id,
        contactId = j.optInt("contact_id", 0),
        link = j.optString("token", "").takeIf { it.isNotBlank() }?.let { "${ApiClient.apiBase()}/t/$it" },
        expiresAtMs = if (j.isNull("expires_at")) null else serverDeadlineMs(j.opt("expires_at") as? String) ?: 0L,
    )
}
