package com.yuldash.app

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.RideDeparturePreparation
import com.yuldash.app.data.RideDeparturePreparationApi
import com.yuldash.app.data.departurePreparationNeeded
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
internal fun RideDepartureAction(ride: Ride, onDepartRide: suspend (Int) -> Result<Unit>) {
    if (!ride.directBookingPolicyV52) return
    val id = ride.id.toIntOrNull() ?: return
    val owner by ApiClient.sessionChanges.collectAsState()
    val generation = owner
    val signedIn = ApiClient.isCurrentSession(generation)
    var review by rememberSaveable(id, generation) { mutableStateOf(false) }
    var busy by remember(id, generation) { mutableStateOf(false) }
    var recorded by rememberSaveable(id, generation) { mutableStateOf(false) }
    var failure by remember(id, generation) { mutableStateOf<Throwable?>(null) }
    var preparation by remember(id, generation) { mutableStateOf<RideDeparturePreparation?>(null) }
    var checked by remember(id, generation) { mutableStateOf(false) }
    var checking by remember(id, generation) { mutableStateOf(false) }
    var checkFailed by remember(id, generation) { mutableStateOf(false) }
    var prepareFailed by remember(id, generation) { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    fun current() = ApiClient.queueSessionGeneration() == generation &&
        (!signedIn || ApiClient.isCurrentSession(generation))
    suspend fun refresh() {
        if (checking || busy || !current()) return
        checking = true
        try {
            RideDeparturePreparationApi.driverState(id, generation)
                .onSuccess {
                    if (current()) {
                        preparation = it
                        checked = true
                        checkFailed = false
                    }
                }
                .onFailure { if (current()) checkFailed = true }
        } finally {
            checking = false
        }
    }
    val pending = preparation == RideDeparturePreparation.PassengerChoicePending
    val required = preparation == RideDeparturePreparation.Required
    fun prepareEarlyDeparture() {
        if (preparation != RideDeparturePreparation.Required || checkFailed || prepareFailed) return
        busy = true
        scope.launch {
            try {
                if (!current()) return@launch
                RideDeparturePreparationApi.prepare(id, generation)
                    .onSuccess { if (current()) preparation = it }
                    .onFailure { if (current()) prepareFailed = true }
            } finally {
                busy = false
            }
        }
    }
    fun recordDeparture() {
        if ((signedIn && !checked) || preparation == RideDeparturePreparation.Required ||
            preparation == RideDeparturePreparation.PassengerChoicePending || checkFailed || prepareFailed) return
        busy = true
        failure = null
        scope.launch {
            try {
                if (!current()) return@launch
                onDepartRide(id).onSuccess {
                    if (current()) {
                        recorded = true
                        review = false
                    }
                }.onFailure { error ->
                    if (current()) {
                        val stage = error.departurePreparationNeeded()
                        if (stage == null) failure = error else preparation = stage
                    }
                }
            } finally {
                busy = false
            }
        }
    }
    val active = review && !recorded && !ride.hasDeparted
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(id, generation, active, signedIn) {
        if (active && signedIn) refresh()
    }
    LaunchedEffect(id, generation, active, pending, lifecycle) {
        if (!active || !signedIn || !pending) return@LaunchedEffect
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (current() && preparation == RideDeparturePreparation.PassengerChoicePending) {
                delay(PENDING_BOOKING_REFRESH_MS)
                refresh()
            }
        }
    }
    if (ride.hasDeparted || recorded) {
        Text(appText("Рейс выехал", "Рейс юлға сыҡты"), style = CanonCaption, color = CanonMuted)
        return
    }
    OutlinedButton(
        onClick = {
            if (current()) {
                preparation = null
                checked = false
                failure = null
                checkFailed = false
                prepareFailed = false
                review = true
            }
        },
        shape = CanonItemShape,
        modifier = Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge),
    ) {
        Text(appText("Отметить выезд", "Юлға сығыуҙы билдәләү"), style = CanonBody)
    }
    if (!review) return
    AlertDialog(
        onDismissRequest = { if (!busy && !checking) review = false },
        shape = CanonCardShape,
        containerColor = CanonSurface,
        title = {
            Text(
                if (required || pending) appText("Ранний выезд", "Иртә юлға сығыу")
                else appText("Рейс уже выехал?", "Рейс юлға сыҡтымы?"),
                style = CanonTitle, color = CanonText,
            )
        },
        text = {
            Column {
                Text(
                    when {
                        pending -> appText("Ждём выбор пассажиров по согласованному заезду.",
                            "Килешелгән өҫтәмә инеү буйынса юлсыларҙың һайлауын көтәбеҙ.")
                        required -> appText("Для заезда не набралось нужное число пассажиров. Дай пассажирам выбрать, как поехать.",
                            "Өҫтәмә инеү өсөн кәрәкле һанда юлсы йыйылманы. Юлсыларға нисек барыуҙы һайларға мөмкинлек бир.")
                        signedIn && !checked && !checkFailed -> appText("Проверяем условия выезда…",
                            "Юлға сығыу шарттарын тикшерәбеҙ…")
                        else -> appText("Все заявки, которые ждут подтверждения, закроются.",
                            "Раҫлауҙы көткән бөтә заявкалар ябыласаҡ.")
                    },
                    style = CanonBody, color = CanonText,
                )
                if (checkFailed) Text(
                    appText("Не получилось проверить условия выезда.", "Юлға сығыу шарттарын тикшереп булманы."),
                    style = CanonCaption, color = CanonRed,
                )
                if (prepareFailed) Text(
                    appText("Не получилось подтвердить подготовку. Проверь условия ещё раз.",
                        "Әҙерлекте раҫлап булманы. Шарттарҙы тағы бер тикшер."),
                    style = CanonCaption, color = CanonRed,
                )
                failure?.let {
                    val fallback = appText("Не получилось отметить выезд. Проверь сеть и повтори.",
                        "Юлға сығыуҙы билдәләп булманы. Селтәрҙе тикшер ҙә ҡабатла.")
                    Text(serverSaid(it, fallback), style = CanonCaption, color = CanonRed)
                }
            }
        },
        confirmButton = {
            val retryCheck = pending || checkFailed || prepareFailed
            TextButton(
                enabled = !busy && !checking && (!signedIn || checked || retryCheck),
                onClick = {
                    if (current() && !busy && !checking) {
                        when {
                            retryCheck -> scope.launch {
                                refresh()
                                if (current() && !checkFailed) prepareFailed = false
                            }
                            required -> prepareEarlyDeparture()
                            else -> recordDeparture()
                        }
                    }
                },
            ) {
                Text(
                    when {
                        checking -> appText("Проверяем…", "Тикшерәбеҙ…")
                        retryCheck -> appText("Проверить ещё раз", "Тағы бер тикшерергә")
                        required && busy -> appText("Готовим выезд…", "Юлға сығыуҙы әҙерләйбеҙ…")
                        required -> appText("Подготовить ранний выезд", "Иртә юлға сығыуҙы әҙерләргә")
                        busy -> appText("Отмечаем…", "Билдәләйбеҙ…")
                        else -> appText("Подтвердить выезд", "Юлға сығыуҙы раҫлау")
                    },
                    style = CanonBody,
                )
            }
        },
        dismissButton = {
            TextButton(enabled = !busy && !checking, onClick = { review = false }) {
                Text(appText("Ещё стоим", "Әле торабыҙ"), style = CanonBody)
            }
        },
    )
}
