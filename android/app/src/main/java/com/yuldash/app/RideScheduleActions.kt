package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.BookingScheduleOfferDto
import com.yuldash.app.data.BookingDetailsDto
import com.yuldash.app.data.answerBookingSchedule
import com.yuldash.app.data.rescheduleRide
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneId
import kotlinx.coroutines.launch

private val ufaClock = ZoneId.of("Asia/Yekaterinburg")

private fun scheduleTime(iso: String): String {
    val millis = parseIsoUtcMillis(iso) ?: return "—"
    val date = LocalDateTime.ofInstant(Instant.ofEpochMilli(millis), ufaClock)
    return formatRideDeparture(date.toLocalDate(), date.toLocalTime())
}

@Composable
internal fun DriverScheduleDialog(ride: Ride, onDismiss: () -> Unit, onChanged: () -> Unit) {
    val rideId = ride.id.toIntOrNull() ?: return
    val version = ride.termsVersion ?: return
    val scope = rememberCoroutineScope()
    val owner = remember(rideId) { ApiClient.queueSessionGeneration() }
    var departure by remember(rideId) { mutableStateOf(scheduleTime(ride.departAtIso)) }
    var stops by remember(rideId) { mutableStateOf(emptyList<String>()) }
    var picker by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf("") }
    val needsTimetable = ride.waypoints.isNotEmpty() && ride.stopBoardingMinutes.size != ride.waypoints.size
    val wrongTime = appText("Проверь новое время выезда и остановок.", "Яңы сығыу һәм туҡталыш ваҡыттарын тикшер.")
    val sendFailed = appText("Не получилось перенести выезд. Попробуй ещё раз.",
        "Сығыу ваҡытын үҙгәртеп булманы. Ҡабатлап ҡара.")

    if (picker) {
        RideDeparturePicker(initialValue = departure, onDismiss = { picker = false }, onConfirm = {
            departure = it
            picker = false
        })
        return
    }
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() }, shape = CanonCardShape, containerColor = CanonSurface,
        title = { Text(appText("Перенести выезд", "Сығыу ваҡытын үҙгәртеү"), style = CanonTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                Text(appText("Новый выезд по Уфе", "Өфө буйынса яңы сығыу ваҡыты"), style = CanonBodyStrong)
                OutlinedButton(onClick = { picker = true }, enabled = !busy, shape = CanonItemShape) {
                    Text(departure, style = CanonBody)
                }
                if (needsTimetable) RideTimetableEditor(ride.waypoints, departure, stops) { stops = it }
                Text(
                    appText("При сдвиге больше чем на 30 минут пассажиры смогут согласиться или отменить бронь без штрафа.",
                        "Сығыу 30 минуттан күберәк үҙгәрһә, юлсылар ризалаша йәки бронде штрафһыҙ кире ала ала."),
                    style = CanonCaption, color = CanonMuted,
                )
                AnimatedVisibility(message.isNotEmpty()) { Text(message, color = CanonRed, style = CanonCaption) }
            }
        },
        confirmButton = {
            TextButton(enabled = !busy, onClick = {
                val next = parseRideDeparture(departure)
                val offsets = if (needsTimetable) boardingOffsets(departure, ride.waypoints.indices.map {
                    stops.getOrNull(it).orEmpty()
                }) else emptyList()
                if (next == null || offsets == null) {
                    message = wrongTime
                    return@TextButton
                }
                busy = true
                message = ""
                scope.launch {
                    rescheduleRide(rideId, next.atZone(ufaClock).toOffsetDateTime().toString(), version, offsets, owner)
                        .onSuccess { if (ApiClient.isCurrentSession(owner)) onChanged() }
                        .onFailure { if (ApiClient.isCurrentSession(owner)) message = (it as? ApiException)?.message ?: sendFailed }
                    busy = false
                }
            }) {
                Text(if (busy) appText("Сохраняем…", "Һаҡлайбыҙ…") else appText("Сохранить", "Һаҡлау"), style = CanonButton)
            }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = onDismiss) { Text(appText("Назад", "Артҡа")) } },
    )
}

@Composable
private fun PassengerScheduleCard(bookingId: Int, offer: BookingScheduleOfferDto, owner: Long,
                                   isCurrent: () -> Boolean, onChanged: () -> Unit) {
    val scope = rememberCoroutineScope()
    var busy by remember(bookingId, offer.version) { mutableStateOf(false) }
    var message by remember(bookingId, offer.version) { mutableStateOf("") }
    val sendFailed = appText("Не получилось отправить ответ. Попробуй ещё раз.",
        "Яуапты ебәреп булманы. Ҡабатлап ҡара.")

    fun answer(accept: Boolean) {
        if (busy || !isCurrent()) return
        busy = true
        message = ""
        scope.launch {
            answerBookingSchedule(bookingId, offer.version, accept, owner)
                .onSuccess { if (isCurrent()) onChanged() }
                .onFailure {
                    if (!isCurrent()) return@onFailure
                    if ((it as? ApiException)?.status == 409) onChanged()
                    message = (it as? ApiException)?.message ?: sendFailed
                }
            busy = false
        }
    }

    Surface(Modifier.fillMaxWidth(), shape = CanonItemShape, color = CanonSurface) {
        Column(Modifier.padding(CanonSpace.md), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
            Text(appText("Водитель перенёс выезд", "Йөрөтөүсе сығыу ваҡытын үҙгәртте"), style = CanonBodyStrong)
            Text(
                appText("Выезд по Уфе", "Өфө буйынса сығыу ваҡыты") +
                    " · ${scheduleTime(offer.agreedDepartAt)} → ${scheduleTime(offer.newDepartAt)}",
                style = CanonBody,
            )
            Text(appText("Новая посадка по Уфе", "Өфө буйынса яңы ултырыу ваҡыты") +
                " · ${scheduleTime(offer.newPickupAt)}", style = CanonBody)
            Text(
                if (offer.holdsSeat) appText(
                    "Если не ответишь до нового времени посадки, бронь отменится без штрафа и неявки.",
                    "Яңы ултырыу ваҡытына тиклем яуап бирмәһәң, бронь штрафһыҙ һәм килмәү билдәһенән тыш кире алынасаҡ.",
                ) else appText(
                    "Ответь до ${scheduleTime(offer.replyUntil)} по Уфе. Заявка пока не занимает место.",
                    "Өфө ваҡыты менән ${scheduleTime(offer.replyUntil)} тиклем яуап бир. Заявка әлегә урын алмай.",
                ),
                style = CanonCaption, color = CanonMuted,
            )
            AnimatedVisibility(message.isNotEmpty()) { Text(message, style = CanonCaption, color = CanonRed) }
            OutlinedButton(onClick = { answer(true) }, enabled = !busy, shape = CanonItemShape,
                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) {
                Text(appText("Согласен", "Ризамын"), style = CanonButton)
            }
            TextButton(onClick = { answer(false) }, enabled = !busy, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) {
                Text(appText("Отменить бесплатно", "Бушлай кире алыу"), style = CanonButton)
            }
        }
    }
}

internal fun LazyListScope.passengerScheduleItem(
    details: BookingDetailsDto?, owner: Long, isCurrent: () -> Boolean, onChanged: () -> Unit,
) {
    val booking = details?.takeIf { it.role == "passenger" } ?: return
    val offer = booking.scheduleOffer ?: return
    item(key = "schedule-offer") { PassengerScheduleCard(booking.bookingId, offer, owner, isCurrent, onChanged) }
}
