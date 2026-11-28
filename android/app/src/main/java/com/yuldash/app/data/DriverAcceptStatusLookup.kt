package com.yuldash.app.data

import kotlinx.coroutines.CancellationException

internal enum class DriverAcceptStatus {
    Pending, Assigned, Finished, Unknown, Unavailable, SessionChanged,
}

/** Read status only. In particular Unknown never means that Accept failed. */
internal suspend fun lookupDriverAcceptStatus(
    orderId: Int,
    offerExpiresAt: String,
    sameOwner: () -> Boolean,
    read: suspend (Int, String) -> Result<String>,
): DriverAcceptStatus {
    if (!sameOwner()) return DriverAcceptStatus.SessionChanged
    if (orderId <= 0 || offerExpiresAt.length !in 1..40) return DriverAcceptStatus.Unavailable
    val state = try {
        val response = read(orderId, offerExpiresAt)
        val error = response.exceptionOrNull()
        if (error is CancellationException) throw error
        response.getOrNull()
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (_: Exception) {
        null
    }
    if (!sameOwner()) return DriverAcceptStatus.SessionChanged
    return when (state) {
        "pending" -> DriverAcceptStatus.Pending
        "assigned" -> DriverAcceptStatus.Assigned
        "finished" -> DriverAcceptStatus.Finished
        "unknown" -> DriverAcceptStatus.Unknown
        else -> DriverAcceptStatus.Unavailable
    }
}
