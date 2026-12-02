package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.temporal.ChronoUnit

internal class RideTimetableInputException : IllegalArgumentException()

internal fun firstRideDeparture(dates: List<String>): String = dates.minByOrNull {
    parseRideDeparture(it) ?: LocalDateTime.MIN
}.orEmpty()

internal fun boardingOffsets(departure: String, times: List<String>): List<Int>? {
    if (times.all(String::isBlank)) return emptyList()
    val start = parseRideDeparture(departure) ?: return null
    var previous = 0L
    val offsets = times.map { value ->
        val time = parseRideDeparture(value) ?: return null
        val minutes = ChronoUnit.MINUTES.between(start, time)
        if (minutes <= previous || minutes > Int.MAX_VALUE) return null
        previous = minutes
        minutes.toInt()
    }
    return offsets
}

internal fun boardingTimeLabel(departureIso: String, minutes: Int = 0): String {
    val millis = parseIsoUtcMillis(departureIso) ?: return ""
    val time = LocalDateTime.ofInstant(
        Instant.ofEpochMilli(millis).plusSeconds(minutes.toLong() * 60L),
        ZoneId.systemDefault(),
    )
    return formatRideDeparture(time.toLocalDate(), time.toLocalTime())
}

@Composable
internal fun boardingTimetableError() = appText(
    "Укажи время каждой остановки по порядку, после выезда.",
    "Һәр туҡталыштың ваҡытын сығыуҙан һуң, тәртип буйынса күрһәт.",
)

@Composable
internal fun RideTimetableEditor(
    stops: List<String>,
    departure: String,
    values: List<String>,
    series: Boolean = false,
    onValues: (List<String>) -> Unit,
) {
    if (stops.none(String::isNotBlank)) return
    var editingIndex by rememberSaveable { mutableIntStateOf(-1) }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        Text(appText("Время посадки на остановках", "Туҡталыштарҙа ултырыу ваҡыты"), style = CanonBodyStrong, color = CanonText)
        if (departure.isBlank()) {
            Text(appText("Сначала укажи время выезда.", "Тәүҙә юлға сығыу ваҡытын күрһәт."), style = CanonCaption, color = CanonMuted)
        } else {
            Text(
                appText("Укажи дату и время для всех остановок или оставь все поля пустыми.",
                    "Бөтә туҡталыштарҙың көнөн һәм ваҡытын күрһәт, йәки бөтә яланды буш ҡалдыр."),
                style = CanonCaption, color = CanonMuted,
            )
            if (series) Text(appText("Укажи время остановок для первого рейса. Остальные повторят его расписание.",
                "Беренсе сәфәрҙең туҡталыш ваҡыттарын күрһәт. Ҡалған сәфәрҙәр шул теҙмә буйынса барасаҡ."),
                style = CanonCaption, color = CanonMuted)
            stops.forEachIndexed { index, stop ->
                if (stop.isBlank()) return@forEachIndexed
                val label = values.getOrNull(index).orEmpty().ifBlank { appText("Указать время", "Ваҡытты күрһәтеү") }
                OutlinedButton(onClick = { editingIndex = index }, modifier = Modifier.fillMaxWidth(), shape = CanonItemShape) {
                    Text("$stop · $label", style = CanonBody)
                }
            }
            if (values.any(String::isNotBlank)) {
                TextButton(onClick = { onValues(emptyList()) }) {
                    Text(appText("Очистить время остановок", "Туҡталыштарҙың ваҡытын таҙартыу"), style = CanonBody)
                }
            }
        }
    }
    if (departure.isNotBlank() && stops.getOrNull(editingIndex)?.isNotBlank() == true) {
        val index = editingIndex
        RideDeparturePicker(
            initialValue = values.getOrNull(index).orEmpty().ifBlank { departure },
            onDismiss = { editingIndex = -1 },
            onConfirm = { value ->
                onValues(stops.indices.map { i -> if (i == index) value else values.getOrNull(i).orEmpty() })
                editingIndex = -1
            },
        )
    }
}
