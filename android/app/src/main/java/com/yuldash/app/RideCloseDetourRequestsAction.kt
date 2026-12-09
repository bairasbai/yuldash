package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.closeRideDetourRequests
import com.yuldash.app.data.getDriverRideForDetourClosure
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

@Composable
internal fun RideCloseDetourRequestsAction(ride: Ride) {
    val rideId = ride.id.toIntOrNull()?.takeIf { it > 0 } ?: return
    val owner by ApiClient.sessionChanges.collectAsState()
    if (!ApiClient.isCurrentSession(owner) || !isOwnRide(ride)) return

    key(rideId, owner) {
        var localClosedAt by remember { mutableStateOf<String?>(null) }
        var unavailable by remember(ride.canCloseDetourRequests) { mutableStateOf(false) }
        var review by remember(ride.canCloseDetourRequests, ride.hasDeparted, ride.detourRequestsClosedAt) { mutableStateOf(false) }
        var busy by remember { mutableStateOf(false) }
        var failed by remember { mutableStateOf(false) }
        val scope = rememberCoroutineScope()
        val closed = localClosedAt != null || ride.detourRequestsClosedAt != null
        val canSubmit by rememberUpdatedState(!closed && !unavailable && !ride.hasDeparted && ride.canCloseDetourRequests)
        val action = appText("Закрыть заявки на заезд", "Өҫтәмә инеүгә ғаризаларҙы ябыу")

        AnimatedVisibility(visible = closed) {
            Text(appText("Новые заявки на заезд закрыты", "Өҫтәмә инеүгә яңы ғаризалар ябылды"),
                style = CanonCaption, color = CanonMuted)
        }
        if (canSubmit) {
            OutlinedButton(
                onClick = { review = true; failed = false },
                enabled = !busy,
                shape = CanonItemShape,
                modifier = Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge),
            ) {
                Text(action, style = CanonBody)
            }
            if (review) {
                AlertDialog(
                    onDismissRequest = { if (!busy) review = false },
                    title = { Text(action, style = CanonTitle, color = CanonText) },
                    shape = CanonCardShape,
                    containerColor = CanonSurface,
                    text = {
                        Column {
                            Text(appText(
                                "Ранее поданные заявки сохранятся. Открыть приём заново для этого рейса нельзя.",
                                "Алдан бирелгән ғаризалар һаҡланасаҡ. Был рейсҡа ҡабул итеүҙе яңынан асып булмай.",
                            ), style = CanonBody, color = CanonText)
                            if (failed) {
                                Text(appText("Не получилось закрыть заявки. Повтори.",
                                    "Ғаризаларҙы ябып булманы. Ҡабатла."), style = CanonCaption, color = CanonRed)
                            }
                        }
                    },
                    confirmButton = {
                        TextButton(
                            enabled = !busy,
                            modifier = Modifier.heightIn(min = CanonSpace.huge),
                            onClick = {
                                if (!busy && canSubmit && ApiClient.isCurrentSession(owner)) {
                                    busy = true
                                    failed = false
                                    scope.launch {
                                        try {
                                            val result = ApiClient.closeRideDetourRequests(rideId, owner)
                                            if (!isActive || !ApiClient.isCurrentSession(owner)) return@launch
                                            val error = result.exceptionOrNull()
                                            val readback = if (error != null && error.needsDetourClosureReadback()) {
                                                ApiClient.getDriverRideForDetourClosure(rideId, owner)
                                            } else null
                                            if (!isActive || !ApiClient.isCurrentSession(owner)) return@launch
                                            val fresh = readback?.getOrNull()
                                            val stamp = result.getOrNull() ?: fresh?.detourRequestsClosedAt
                                            if (stamp != null) {
                                                localClosedAt = stamp
                                                review = false
                                            } else if (readback?.isSuccess == true && (fresh?.canCloseDetourRequests != true || fresh.hasDeparted)) {
                                                unavailable = true
                                                review = false
                                            } else {
                                                failed = true
                                            }
                                        } finally {
                                            busy = false
                                        }
                                    }
                                }
                            },
                        ) {
                            Text(if (busy) appText("Закрываем…", "Ябабыҙ…")
                                else appText("Закрыть", "Ябыу"), style = CanonBody)
                        }
                    },
                    dismissButton = {
                        TextButton(
                            enabled = !busy,
                            modifier = Modifier.heightIn(min = CanonSpace.huge),
                            onClick = { review = false },
                        ) {
                            Text(appText("Отмена", "Кире алыу"), style = CanonBody)
                        }
                    },
                )
            }
        }
    }
}

private fun Throwable.needsDetourClosureReadback(): Boolean =
    this !is ApiException || status in setOf(404, 408, 409) || status in 500..599
