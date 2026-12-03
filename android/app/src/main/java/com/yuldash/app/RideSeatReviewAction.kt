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
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.RideSeatReviewDto
import kotlinx.coroutines.launch

@Composable
internal fun RideSeatReviewAction(
    ride: Ride,
    confirm: suspend (Int, Long, Long) -> Result<RideSeatReviewDto> = { id, version, generation ->
        ApiClient.confirmRideSeatReview(id, version, generation)
    },
    refresh: suspend (Int, Long) -> Result<RideSeatReviewDto?> = { id, generation ->
        ApiClient.getRide(id, generation).map { it.seatReview }
    },
) {
    val id = ride.id.toIntOrNull() ?: return
    if (ride.boardingClosed || ride.hasDeparted) return
    val generation = ApiClient.queueSessionGeneration()
    var review by remember(id, generation, ride.seatReview) { mutableStateOf(ride.seatReview) }
    var busy by remember(id, generation) { mutableStateOf(false) }
    var error by remember(id, generation) { mutableStateOf<Throwable?>(null) }
    val current = review ?: return
    val scope = rememberCoroutineScope()

    Column {
        Text(appText("Свободных мест на всём маршруте — ${current.seats}",
            "Бөтә маршрут буйынса буш урындар — ${current.seats}"), style = CanonCaption, color = CanonMuted)
        if (current.confirmed) {
            Text(appText("Число мест подтверждено", "Урындар һаны раҫланды"), style = CanonCaption, color = CanonMuted)
        } else {
            OutlinedButton(
                onClick = {
                    busy = true
                    error = null
                    scope.launch {
                        try {
                            confirm(id, current.termsVersion, generation).onSuccess { review = it }.onFailure {
                                error = it
                                if ((it as? ApiException)?.status == 409) {
                                    refresh(id, generation).onSuccess { updated -> review = updated }
                                }
                            }
                        } finally {
                            busy = false
                        }
                    }
                },
                enabled = !busy,
                shape = CanonItemShape,
                modifier = Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge),
            ) {
                Text(if (busy) appText("Подтверждаем…", "Раҫлайбыҙ…")
                    else appText("Подтвердить число мест", "Урындар һанын раҫлау"), style = CanonBody)
            }
        }
        error?.let {
            Text(serverSaid(it, appText("Не получилось подтвердить места. Повтори.",
                "Урындарҙы раҫлап булманы. Ҡабатла.")), style = CanonCaption, color = CanonRed)
        }
    }
}
