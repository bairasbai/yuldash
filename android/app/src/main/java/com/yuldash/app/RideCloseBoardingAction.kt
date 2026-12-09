package com.yuldash.app

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import com.yuldash.app.data.ApiClient
import kotlinx.coroutines.launch

@Composable
internal fun RideBoardingActions(ride: Ride, onDepartRide: suspend (Int) -> Result<Unit>) {
    RideDepartureAction(ride, onDepartRide)
    RideBookingAvailabilityActions(ride)
}

@Composable
internal fun RideBookingAvailabilityActions(ride: Ride) {
    var closed by rememberSaveable(ride.id) { mutableStateOf(false) }
    RideCloseBoardingAction(ride, onClosed = { closed = true })
    if (!closed) RideSeatReviewAction(ride)
    RideCloseDetourRequestsAction(ride)
}

@Composable
internal fun RideCloseBoardingAction(
    ride: Ride,
    onClosed: () -> Unit = {},
    onClose: suspend (Int) -> Result<Unit> = { id -> ApiClient.closeRideBoarding(id) },
) {
    val id = ride.id.toIntOrNull() ?: return
    if (ride.category == "parcel") return

    var closed by rememberSaveable(id) { mutableStateOf(false) }
    var busy by remember(id) { mutableStateOf(false) }
    var error by remember(id) { mutableStateOf<Throwable?>(null) }
    val scope = rememberCoroutineScope()

    if (ride.boardingClosed || closed) {
        Text(appText("Посадка закрыта", "Ултыртыу ябылған"), style = CanonCaption, color = CanonMuted)
        return
    }
    if (ride.hasDeparted) return

    Column {
        OutlinedButton(
            onClick = {
                busy = true
                error = null
                scope.launch {
                    try {
                        onClose(id).onSuccess { closed = true; onClosed() }.onFailure { error = it }
                    } finally {
                        busy = false
                    }
                }
            },
            enabled = !busy,
            shape = CanonItemShape,
            modifier = Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge),
        ) {
            Text(if (busy) appText("Закрываем…", "Ябабыҙ…")
                else appText("Закрыть посадку", "Ултыртыуҙы ябыу"), style = CanonBody)
        }
        error?.let {
            Text(serverSaid(it, appText("Не получилось закрыть посадку. Повтори.",
                "Ултыртыуҙы ябып булманы. Ҡабатла.")), style = CanonCaption, color = CanonRed)
        }
    }
}
