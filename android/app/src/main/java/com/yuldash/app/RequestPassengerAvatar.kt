package com.yuldash.app

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.semantics.hideFromAccessibility
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage
import coil.compose.AsyncImagePainter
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

@Composable
internal fun RequestFeedPassengerAvatar(raw: String, name: String) {
    val photo = requestPassengerAvatar(raw)
    key(photo) {
        var failed by remember { mutableStateOf(false) }
        SmallAvatarContent(
            photo = if (failed) null else photo,
            initial = name.trimStart(),
            size = 46,
            modifier = Modifier.semantics { hideFromAccessibility() },
            onError = { failed = true },
        )
    }
}

@Composable
internal fun SmallAvatarContent(
    photo: String?,
    initial: String,
    size: Int,
    modifier: Modifier = Modifier,
    onError: ((AsyncImagePainter.State.Error) -> Unit)? = null,
) {
    Box(modifier.size(size.dp).background(CanonMint, CircleShape), contentAlignment = Alignment.Center) {
        if (photo == null) {
            Text(initial.take(1).uppercase().ifBlank { "?" }, color = CanonGreen2, fontWeight = FontWeight.Bold, fontSize = (size / 2.6f).sp)
        } else {
            AsyncImage(
                model = photo, contentDescription = null, onError = onError,
                modifier = Modifier.size(size.dp).clip(CircleShape), contentScale = ContentScale.Crop,
            )
        }
    }
}
