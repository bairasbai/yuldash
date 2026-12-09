package com.yuldash.app.data

import java.util.UUID

/** One attempt owns its bytes and endpoint until it is discarded or acknowledged. */
internal class BookingChatAttachment(private val bytes: ByteArray, val voice: Boolean) {
    private val key = UUID.randomUUID().toString()
    private var retryV1: Boolean? = null

    suspend fun upload(owner: Long, isActive: () -> Boolean): Result<String> {
        val supported = retryV1?.let { Result.success(it) } ?: ApiClient.chatMediaRetrySupported(owner)
        return supported.fold(onSuccess = { enabled ->
            if (!isActive()) return ApiClient.staleSession()
            retryV1 = enabled
            ApiClient.uploadBookingChatMedia(bytes, voice, owner, key.takeIf { enabled })
        }, onFailure = { Result.failure(it) })
    }

    fun canRetry(error: Throwable): Boolean = retryV1 != false &&
        (error !is ApiException || error.status !in 400..499 || error.status == 408 || error.status == 429 ||
            error.detailCode == "chat_media_retry_unavailable")
}

private suspend fun ApiClient.chatMediaRetrySupported(owner: Long): Result<Boolean> =
    authorized("GET", "/upload/chat-media/capabilities", null, owner, freshRead = true)
        .map { it.optBoolean("retry_v1") }
        .recoverCatching { failure ->
            if (failure is ApiException && failure.status == 404) false else throw failure
        }

private suspend fun ApiClient.uploadBookingChatMedia(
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
