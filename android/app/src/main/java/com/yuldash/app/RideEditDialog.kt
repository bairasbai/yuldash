package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow

@Composable
internal fun RideEditDialog(
    ride: Ride,
    onDismiss: () -> Unit,
    onSave: (Int, Int?, String?, Boolean?, Boolean?, List<Int>?, Long?, List<Int>?, Boolean) -> Unit,
    onRescheduled: () -> Unit = {},
) {
    var reschedule by rememberSaveable(ride.id) { mutableStateOf(false) }
    if (reschedule) {
        DriverScheduleDialog(ride, onDismiss = { reschedule = false }, onChanged = onRescheduled)
        return
    }
    var priceText by remember(ride.id) { mutableStateOf(ride.price.toString()) }
    var commentText by remember(ride.id) { mutableStateOf("") }
    var backMaxTwo by remember(ride.id) { mutableStateOf(ride.backMaxTwo) }
    var frontSeatAvailable by remember(ride.id) { mutableStateOf(ride.frontSeatAvailable) }
    val stopPrices = rememberStopPricesEdit(ride)
    val departure = boardingTimeLabel(ride.departAtIso)
    val bookedSeats = ride.seatsBooked ?: (ride.seatsTotal - ride.seats).coerceAtLeast(0)
    val canEditTimes = departure.isNotBlank() && !ride.hasDeparted && (ride.canEditStopTimetable ?: (bookedSeats == 0))
    val originalTimes = ride.stopBoardingMinutes.map { boardingTimeLabel(ride.departAtIso, it) }
    var boardingTimes by rememberSaveable(ride.id) { mutableStateOf(ArrayList(originalTimes)) }
    var invalidTimetable by rememberSaveable(ride.id) { mutableStateOf(false) }
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = CanonSurface,
        shape = CanonCardShape,
        title = { Text(appText("Изменить поездку", "Сәфәрҙе үҙгәртеү"), style = CanonTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
                Text("${ride.from} → ${ride.to}", color = CanonMuted, style = CanonCaption, maxLines = 2, overflow = TextOverflow.Ellipsis)
                OutlinedTextField(
                    value = priceText,
                    onValueChange = { priceText = it.filter(Char::isDigit).take(6) },
                    label = { Text(appText("Цена, ₽", "Хаҡ, ₽")) },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth(),
                )
                RideEditStopPrices(ride, priceText.toIntOrNull() ?: ride.price, stopPrices)
                if (ride.canReschedule) TextButton(onClick = { reschedule = true }) {
                    Text(appText("Перенести выезд", "Сығыу ваҡытын үҙгәртеү"), style = CanonButton)
                }
                if (canEditTimes) {
                    RideTimetableEditor(ride.waypoints, departure, boardingTimes) {
                        boardingTimes = ArrayList(it)
                        invalidTimetable = false
                    }
                    if (invalidTimetable) Text(boardingTimetableError(), style = CanonCaption, color = CanonRed)
                } else if (ride.waypoints.isNotEmpty() && ride.canEditStopTimetable == false) {
                    Text(appText("Время посадки сейчас изменить нельзя.", "Ултырыу ваҡытын хәҙер үҙгәртеп булмай."),
                        style = CanonCaption, color = CanonMuted)
                }
                OutlinedTextField(
                    value = commentText,
                    onValueChange = { if (it.length <= 2000) commentText = it },
                    label = { Text(appText("Комментарий (по желанию)", "Аңлатма (теләк буйынса)")) },
                    placeholder = { Text(appText("Напр. заеду через Темясово", "Мәҫ. Темәс аша үтәм")) },
                    minLines = 2,
                    maxLines = 4,
                    modifier = Modifier.fillMaxWidth(),
                )
                Text(
                    if (ride.canPriceNewBookingsOnly) appText(
                        "Повышенная цена действует только для новых броней.",
                        "Юғарыраҡ хаҡ яңы броньдарға ғына ҡағыла.",
                    ) else appText("Если поездку уже забронировали — цену можно только снизить.", "Әгәр сәфәр брондалған булһа — хаҡты кәметергә генә була."),
                    color = CanonMuted, style = CanonCaption,
                )
                SeatOptionsToggles(backMaxTwo, frontSeatAvailable, { backMaxTwo = it }, { frontSeatAvailable = it })
            }
        },
        confirmButton = {
            TextButton(
                onClick = {
                    val id = ride.id.toIntOrNull()
                    if (id != null) {
                        val price = priceText.toIntOrNull()
                        val newStopPrices = stopPrices.editToSend(ride, price ?: ride.price)
                        if (stopPrices.invalid) return@TextButton
                        val newTimetable = if (canEditTimes && boardingTimes != originalTimes) {
                            boardingOffsets(departure, boardingTimes) ?: run {
                                invalidTimetable = true
                                return@TextButton
                            }
                        } else null
                        onSave(id, price?.takeIf { it != ride.price }, commentText.trim().takeIf { it.isNotEmpty() },
                            backMaxTwo.takeIf { it != ride.backMaxTwo }, frontSeatAvailable.takeIf { it != ride.frontSeatAvailable },
                            newStopPrices, ride.termsVersion, newTimetable, ride.canPriceNewBookingsOnly)
                    }
                    onDismiss()
                },
                colors = ButtonDefaults.textButtonColors(contentColor = CanonGreen2),
            ) { Text(appText("Сохранить", "Һаҡлау"), style = CanonButton) }
        },
        dismissButton = {
            TextButton(onClick = onDismiss, colors = ButtonDefaults.textButtonColors(contentColor = CanonMuted)) {
                Text(appText("Отмена", "Баш тартыу"))
            }
        },
    )
}
