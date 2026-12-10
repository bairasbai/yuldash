package com.yuldash.app

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import com.yuldash.app.data.DetourCapOffer
import java.time.Duration
import java.time.Instant
import kotlinx.coroutines.delay

internal fun DetourCapOffer.isExpired(): Boolean = !expiresAt.isAfter(Instant.now())

@Composable
internal fun rememberDetourCapExpired(offer: DetourCapOffer?): Boolean {
    val deadline = offer?.expiresAt
    var expired by remember(deadline) { mutableStateOf(offer?.isExpired() == true) }
    LaunchedEffect(deadline) {
        if (deadline != null) {
            while (deadline.isAfter(Instant.now())) {
                delay(Duration.between(Instant.now(), deadline).toMillis().coerceAtLeast(1))
            }
            expired = true
        }
    }
    return expired || offer?.isExpired() == true
}
