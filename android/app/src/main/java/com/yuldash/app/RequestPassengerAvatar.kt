package com.yuldash.app

import com.yuldash.app.data.ApiClient
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/** Публичный аватар пассажира. Путь /media/... сервер отдаёт от корня API. */
internal fun requestPassengerAvatar(
    raw: String,
    apiBase: String = ApiClient.apiBase(),
    webBase: String = BuildConfig.YULDASH_WEB_BASE_URL,
): String? {
    val value = raw.trim()
    if (raw.any { it == '\\' || it.code < 32 || it.code == 127 } || value.startsWith("//")) return null
    if (!value.startsWith("/") && !value.startsWith("https://", true) && !value.startsWith("http://", true)) return null
    val api = apiBase.toHttpUrlOrNull() ?: return null
    val target = api.resolve(value) ?: return null
    if (target.username.isNotEmpty() || target.password.isNotEmpty()) return null
    val trusted = listOfNotNull(api, webBase.toHttpUrlOrNull()).any { origin ->
        target.scheme == origin.scheme && target.host == origin.host && target.port == origin.port
    }
    return if (trusted) target.toString() else null
}
