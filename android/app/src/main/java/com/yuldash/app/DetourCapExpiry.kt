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
internal fun rememberDetourCapExpired(offer: DetourCapOffer?): Boolean = rememberDetourCapExpiredAt(offer?.expiresAt)

@Composable
internal fun rememberDetourCapExpiredAt(deadline: Instant?): Boolean {
    var expired by remember(deadline) { mutableStateOf(deadline?.isAfter(Instant.now()) == false) }
    LaunchedEffect(deadline) {
        if (deadline != null) {
            while (deadline.isAfter(Instant.now())) {
                delay(Duration.between(Instant.now(), deadline).toMillis().coerceAtLeast(1))
            }
            expired = true
        }
    }
    return expired || deadline?.isAfter(Instant.now()) == false
}
