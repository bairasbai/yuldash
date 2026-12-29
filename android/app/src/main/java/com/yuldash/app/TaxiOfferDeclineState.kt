package com.yuldash.app

import java.time.OffsetDateTime
import java.time.format.DateTimeParseException

/** Отказ скрывает версию, а неизвестный исход разрешает только новый опрос. */
internal class TaxiOfferDeclineState {
    var current: Pair<Int, String?>? = null
        private set
    var pollRevision: Long = 0
        private set

    fun begin(version: Pair<Int, String?>): Pair<Int, String?> {
        current = version
        pollRevision++
        return version
    }

    fun clear() {
        if (current == null) return
        current = null
        pollRevision++
    }

    fun failed(version: Pair<Int, String?>, status: Int?) {
        if (current === version && (status == null || status <= 0 || status == 408 || status == 429 || status >= 500)) {
            clear()
        }
    }
}

private val taxiOfferDeadlineFormat = Regex("""\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(Z|[+-]\d{2}:\d{2})?""")

/** Некорректный или истёкший срок закрывает предложение без команды отказа. */
internal fun instantOfferRemainingMillis(offerExpiresAt: String?, nowMillis: Long): Long {
    val value = offerExpiresAt?.trim()?.uppercase() ?: return 0L
    val match = taxiOfferDeadlineFormat.matchEntire(value) ?: return 0L
    val timestamp = if (match.groups[1] == null) "${value}Z" else value
    val expiresAt = try {
        OffsetDateTime.parse(timestamp).toInstant().toEpochMilli()
    } catch (_: DateTimeParseException) {
        return 0L
    }
    return if (expiresAt > nowMillis) expiresAt - nowMillis else 0L
}
