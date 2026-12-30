package com.yuldash.app.data

import android.os.SystemClock

internal data class CompletedBookingContact(
    val canSendMessage: Boolean,
    val phone: String?,
    val deadlineElapsedMs: Long?,
) {
    fun currentPhone(nowElapsedMs: Long = SystemClock.elapsedRealtime()): String? =
        phone?.takeIf { deadlineElapsedMs != null && nowElapsedMs < deadlineElapsedMs }
}

private val completedContactPhonePattern = Regex("""\+?[0-9]{10,15}""")

internal suspend fun ApiClient.getCompletedBookingContact(
    bookingId: Int,
    role: String,
    generation: Long,
    includePhone: Boolean = false,
): Result<CompletedBookingContact> {
    val started = SystemClock.elapsedRealtime()
    val query = if (includePhone) "?include_phone=true" else ""
    return authorized(
        "GET", "/bookings/$bookingId/completed-contact$query", null, owner = generation,
        freshRead = true, retryOnNetwork = false,
    ).mapCatching { body ->
        require(body.opt("booking_id") == bookingId && body.opt("role") == role)
        val deadline = parseCompletedContactDeadline(body, started)
        val canSend = body.opt("can_send_message") == true && deadline != null
        CompletedBookingContact(
            canSendMessage = canSend,
            phone = (body.opt("phone") as? String)?.takeIf { includePhone && canSend && completedContactPhonePattern.matches(it) },
            deadlineElapsedMs = deadline,
        )
    }
}
