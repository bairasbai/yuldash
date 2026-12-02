package com.yuldash.app

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import kotlinx.coroutines.launch

@Composable
internal fun RideDepartureAction(ride: Ride, onDepartRide: suspend (Int) -> Result<Unit>) {
    if (!ride.directBookingPolicyV52) return
    val id = ride.id.toIntOrNull() ?: return
    var review by rememberSaveable(id) { mutableStateOf(false) }
    var busy by remember(id) { mutableStateOf(false) }
    var recorded by rememberSaveable(id) { mutableStateOf(false) }
    var failure by remember(id) { mutableStateOf<Throwable?>(null) }
    val scope = rememberCoroutineScope()
    if (ride.hasDeparted || recorded) {
        Text(appText("Рейс выехал", "Рейс юлға сыҡты"), style = CanonCaption, color = CanonMuted)
        return
    }
    OutlinedButton(
        onClick = { review = true },
        shape = CanonItemShape,
        modifier = Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge),
    ) {
        Text(appText("Отметить выезд", "Юлға сығыуҙы билдәләү"), style = CanonBody)
    }
    if (!review) return
    AlertDialog(
        onDismissRequest = { if (!busy) review = false },
        shape = CanonCardShape,
        containerColor = CanonSurface,
        title = { Text(appText("Рейс уже выехал?", "Рейс юлға сыҡтымы?"), style = CanonTitle, color = CanonText) },
        text = {
            Column {
                Text(appText("Все заявки, которые ждут подтверждения, закроются.",
                    "Раҫлауҙы көткән бөтә заявкалар ябыласаҡ."), style = CanonBody, color = CanonText)
                failure?.let {
                    val fallback = appText("Не получилось отметить выезд. Проверь сеть и повтори.",
                        "Юлға сығыуҙы билдәләп булманы. Селтәрҙе тикшер ҙә ҡабатла.")
                    Text(serverSaid(it, fallback), style = CanonCaption, color = CanonRed)
                }
            }
        },
        confirmButton = {
            TextButton(enabled = !busy, onClick = {
                busy = true
                failure = null
                scope.launch {
                    try {
                        onDepartRide(id).onSuccess { recorded = true; review = false }.onFailure { failure = it }
                    } finally {
                        busy = false
                    }
                }
            }) {
                Text(if (busy) appText("Отмечаем…", "Билдәләйбеҙ…")
                    else appText("Подтвердить выезд", "Юлға сығыуҙы раҫлау"), style = CanonBody)
            }
        },
        dismissButton = {
            TextButton(enabled = !busy, onClick = { review = false; failure = null }) {
                Text(appText("Ещё стоим", "Әле торабыҙ"), style = CanonBody)
            }
        },
    )
}
