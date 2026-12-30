package com.yuldash.app.data

import android.os.SystemClock
import org.json.JSONObject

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
    role: String?,
    generation: Long,
    includePhone: Boolean = false,
): Result<CompletedBookingContact> {
    val started = SystemClock.elapsedRealtime()
    val query = if (includePhone) "?include_phone=true" else ""
    return authorized(
        "GET", "/bookings/$bookingId/completed-contact$query", null, owner = generation,
        freshRead = true, retryOnNetwork = false,
    ).mapCatching { body ->
        val receivedRole = body.opt("role") as? String
        require(body.opt("booking_id") == bookingId &&
            (receivedRole == "passenger" || receivedRole == "driver") &&
            (role == null || receivedRole == role))
        val deadline = parseCompletedContactDeadline(body, started)
        val canSend = body.opt("can_send_message") == true && deadline != null
        CompletedBookingContact(
            canSendMessage = canSend,
            phone = (body.opt("phone") as? String)?.takeIf { includePhone && canSend && completedContactPhonePattern.matches(it) },
            deadlineElapsedMs = deadline,
        )
    }
}

internal suspend fun ApiClient.sendCompletedBookingMessage(
    bookingId: Int,
    text: String,
    requestKey: String,
    owner: Long,
    canSend: () -> Boolean,
): Result<Unit> = authorized(
    "POST", "/bookings/$bookingId/messages", JSONObject().put("text", text),
    owner = owner, idempotencyKey = requestKey, oneShot = true,
    retryOnNetwork = false, withoutAuthReplay = true,
    admitWire = { isCurrentSession(owner) && canSend() },
).mapCatching {
    val message = parseBookingSendReceipt(it, requestKey)
    check(message.id > 0 && message.senderId == myUserId() &&
        (it.opt("hidden_for_me") == true || it.opt("booking_id") == bookingId)) { "Unconfirmed booking message" }
}
