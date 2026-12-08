package com.yuldash.app.data

internal suspend fun ApiClient.chatMediaRetrySupported(owner: Long): Result<Boolean> =
    authorized("GET", "/upload/chat-media/capabilities", null, owner, freshRead = true)
        .map { it.optBoolean("retry_v1") }
        .recoverCatching { failure ->
            if (failure is ApiException && failure.status == 404) false else throw failure
        }

internal suspend fun ApiClient.uploadBookingChatMedia(
    bytes: ByteArray, voice: Boolean, owner: Long, requestKey: String?,
): Result<String> {
    val path = if (voice) "/voice" else "/upload/chat-photo"
    val ext = if (voice) "m4a" else "jpg"
    val filename = if (voice) "voice.m4a" else "photo.jpg"
    val route = if (requestKey == null) path else "$path/commands/v1"
    return callMultipart(route, bytes, ext, filename, expectedGeneration = owner, idempotencyKey = requestKey)
        .mapCatching { result ->
            result.optString("url").also { check(it.isNotBlank()) { "Missing attachment URL" } }
        }
}
