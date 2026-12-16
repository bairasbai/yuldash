package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.RideDto
import com.yuldash.app.data.getRideSeriesReview
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

private val seriesTime = DateTimeFormatter.ofPattern("dd.MM.yyyy, HH:mm")
    .withZone(ZoneId.of("Asia/Yekaterinburg"))

internal fun rideSeriesDateLabel(value: String): String =
    parseIsoUtcMillis(value)?.let { seriesTime.format(Instant.ofEpochMilli(it)) }.orEmpty()

@Composable
internal fun RideSeriesReviewDialog(ride: Ride, owner: Long, onDismiss: () -> Unit, onProceed: () -> Unit) {
    val rideId = ride.id.toIntOrNull() ?: return
    var attempt by remember(rideId, owner) { mutableIntStateOf(0) }
    var result by remember(rideId, owner, attempt) { mutableStateOf<Result<List<RideDto>>?>(null) }
    LaunchedEffect(rideId, owner, attempt) {
        val reply = ApiClient.getRideSeriesReview(rideId, owner)
        if (ApiClient.isCurrentSession(owner)) result = reply
    }
    val dates = result?.getOrNull()
    val selected = dates?.firstOrNull { it.id == rideId }
    val canProceed = selected != null && selected.termsVersion == ride.termsVersion &&
        parseIsoUtcMillis(selected.departAt) == parseIsoUtcMillis(ride.departAtIso) &&
        selected.seatsBooked == ride.seatsBooked && selected.hasBookings == ride.hasBookings
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = CanonSurface,
        shape = CanonCardShape,
        title = { Text(appText("Будущие даты серии", "Теҙмәләге алдағы көндәр"), style = CanonTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                when {
                    result == null -> {
                        CircularProgressIndicator(color = CanonGreen2)
                        Text(appText("Загружаем даты…", "Көндәрҙе тейәйбеҙ…"), style = CanonCaption)
                    }
                    dates == null -> {
                        Text(appText("Не получилось загрузить даты.", "Көндәрҙе тейәп булманы."), color = CanonRed, style = CanonCaption)
                        TextButton(onClick = { attempt += 1 }) { Text(appText("Повторить", "Ҡабатлау"), style = CanonButton) }
                    }
                    dates.isEmpty() -> Text(appText("Будущих рейсов в этой серии нет.", "Был теҙмәлә алдағы сәфәрҙәр юҡ."), style = CanonBody)
                    else -> {
                        Text(appText("Время выезда по Уфе", "Өфө буйынса сығыу ваҡыты"), style = CanonCaption)
                        dates.forEach { row ->
                            Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
                                val label = rideSeriesDateLabel(row.departAt)
                                Text(
                                    if (row.id == rideId) appText("$label · выбранный рейс", "$label · һайланған сәфәр") else label,
                                    style = if (row.id == rideId) CanonBodyStrong else CanonBody,
                                )
                                Text(
                                    if (row.hasBookings == true) appText("Есть брони", "Брондәр бар")
                                    else appText("Без броней", "Брондәр юҡ"),
                                    color = CanonMuted, style = CanonCaption,
                                )
                            }
                        }
                        Text(
                            if (canProceed) appText(
                                "Для другой даты открой её карточку в кабинете.",
                                "Башҡа көн өсөн кабинетта уның карточкаһын ас.",
                            ) else appText(
                                "Данные выбранного рейса изменились. Обнови кабинет.",
                                "Һайланған сәфәр мәғлүмәттәре үҙгәрҙе. Кабинетты яңырт.",
                            ),
                            color = CanonMuted, style = CanonCaption,
                        )
                    }
                }
            }
        },
        confirmButton = {
            if (canProceed) TextButton(onClick = {
                if (ApiClient.isCurrentSession(owner)) onProceed()
            }) { Text(appText("Продолжить для этого рейса", "Ошо сәфәр өсөн дауам итеү"), style = CanonButton) }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text(appText("Назад", "Артҡа"), style = CanonButton) }
        },
    )
}
