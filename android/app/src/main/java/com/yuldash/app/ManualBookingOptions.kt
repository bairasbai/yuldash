package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Schedule
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Switch
import androidx.compose.material3.TextButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import com.yuldash.app.data.BookingChildRestraintMode
import com.yuldash.app.data.ChildRestraintCount
import com.yuldash.app.data.DriverChildRestraint
import com.yuldash.app.data.DriverBookingDto
import com.yuldash.app.data.ApiClient

@Composable
internal fun ManualBookingOptions(
    largeBaggage: Boolean,
    onLargeBaggageChange: (Boolean) -> Unit,
    routeDetour: Boolean,
    onRouteDetourChange: (Boolean) -> Unit,
    enabled: Boolean,
    showManualNotice: Boolean = largeBaggage || routeDetour,
    detourChangeEnabled: Boolean = enabled,
) {
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        ManualBookingToggle(appText("Крупный багаж", "Ҙур багаж"), largeBaggage, enabled, onLargeBaggageChange)
        ManualBookingToggle(appText("Нужен заезд с маршрута", "Юлдан ситкә инеү кәрәк"), routeDetour, detourChangeEnabled, onRouteDetourChange)
        if (showManualNotice) Text(
            appText("Водитель должен подтвердить заявку. Место будет за тобой после подтверждения.",
                "Йөрөтөүсе заявканы раҫларға тейеш. Урын раҫлауҙан һуң һиңә ҡала."),
            style = CanonCaption, color = CanonMuted,
        )
    }
}

@Composable
internal fun BoardingAssistanceOption(selected: Boolean, available: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        ManualBookingToggle(appText("Нужна помощь при посадке", "Ултырырға ярҙам кәрәк"), selected, enabled, onChange)
        if (selected) Text(
            if (available) appText("Помощь бесплатна. Место будет за тобой после согласия водителя.",
                "Ярҙәм бушлай. Йөрөтөүсе ризалашҡас, урын һиңә ҡала.")
            else appText("Просьба о помощи сейчас недоступна. Чтобы продолжить, сними отметку.",
                "Әлегә ярҙам һорап булмай. Дауам итеү өсөн тамғаны ал."),
            style = CanonCaption, color = CanonMuted,
        )
    }
}

@Composable
internal fun ManualBookingToggle(label: String, checked: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge)
            .toggleable(value = checked, enabled = enabled, role = Role.Switch, onValueChange = onChange),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label, modifier = Modifier.weight(1f), style = CanonBody, color = CanonText)
        Switch(checked = checked, enabled = enabled, onCheckedChange = null)
    }
}

internal fun childRestraintReady(
    available: Boolean?, mode: BookingChildRestraintMode?, request: ChildRestraintCount? = null,
    stock: ChildRestraintCount? = null, travelers: Int = 1,
): Boolean = available != null && available == (mode != null) &&
    (mode != BookingChildRestraintMode.Driver || (stock != null && request?.fits(stock, travelers) == true))

@Composable
internal fun childRestraintUnavailableText(): String =
    appText("Выбор детского кресла пока недоступен.", "Балалар ултырғысын һайлау әлегә мөмкин түгел.")

@Composable
internal fun ChildRestraintOptions(
    selection: ChildRestraintSelection, travelers: Int, enabled: Boolean, baggageFare: Boolean,
) {
    val mode = selection.mode
    val available = selection.available
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        Text(appText("Детское кресло", "Балалар ултырғысы"), style = CanonBody, color = CanonText)
        if (available == true || mode != null) {
            Column(Modifier.selectableGroup()) {
                for (option in BookingChildRestraintMode.entries) {
                    val selected = mode == option
                    val canChoose = option != BookingChildRestraintMode.Driver || selection.stock != null
                    if (!canChoose && !selected) continue
                    ChildRestraintChoiceRow(childRestraintChoiceText(option), selected,
                        enabled && available == true && canChoose) { selection.select(option) }
                }
                if (travelers > 1) ChildRestraintChoiceRow(
                    appText("Часть своих, часть у водителя", "Бер өлөшө үҙебеҙҙеке, бер өлөшө йөрөтөүселә"),
                    selection.mixed, enabled && available == true, selection.selectMixed,
                )
            }
        }
        if (selection.mixed) Text(appText(
            "В одной заявке пока нельзя совместить свои кресла с креслами водителя. Выбери, кто предоставит все нужные кресла и бустеры.",
            "Бер заявкала үҙ ултырғыстарыңды йөрөтөүсенеке менән берләштереп булмай. Кәрәкле ултырғыстарҙы һәм бустерҙарҙы кем биререн һайла.",
        ), style = CanonCaption, color = CanonMutedStrong)
        if (baggageFare && !selection.canUseBaggageFare()) Text(appText(
            "Бронь с доплатой за багаж можно оформить, только если кресло не нужно.",
            "Йөк өсөн өҫтәмә түләүле бронде ултырғыс кәрәкмәгәндә генә рәсмиләштереп була.",
        ), style = CanonCaption, color = CanonMutedStrong)
        if (mode == BookingChildRestraintMode.Driver) DriverRestraintRequestFields(selection, travelers, enabled)
        if (available != true) {
            val status = when {
                selection.checkFailed -> appText("Не удалось проверить, доступен ли выбор кресла.",
                    "Ултырғы һайлап буламы икәнен тикшереп булманы.")
                available == null -> appText("Проверяем, доступен ли выбор кресла…", "Ултырғы һайлап буламы икәнен тикшерәбеҙ…")
                else -> childRestraintUnavailableText()
            }
            Text(status, style = CanonCaption, color = CanonMuted)
            if (selection.checkFailed || available == false) {
                TextButton(onClick = selection.checkAgain, enabled = enabled, modifier = Modifier.heightIn(min = CanonSpace.huge)) {
                    Text(appText("Повторить проверку", "Тағы тикшерергә"), style = CanonBody, color = CanonGreen)
                }
            }
        }
    }
}

@Composable
private fun ChildRestraintChoiceRow(label: String, selected: Boolean, enabled: Boolean, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge)
            .selectable(selected, enabled = enabled, role = Role.RadioButton, onClick = onClick),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
    ) {
        RadioButton(selected, onClick = null, enabled = enabled)
        Text(label, modifier = Modifier.weight(1f), style = CanonBody, color = CanonText)
    }
}

@Composable
internal fun ChildRestraintNotice(mode: BookingChildRestraintMode, forDriver: Boolean = false, detail: DriverChildRestraint? = null) {
    if (mode == BookingChildRestraintMode.Driver && detail != null) {
        DriverRestraintNotice(detail)
        return
    }
    val text = if (forDriver && mode == BookingChildRestraintMode.Own) {
        appText("Пассажир берёт своё кресло/бустер", "Юлсы үҙенең ултырғысын йәки бустерын ала")
    } else childRestraintChoiceText(mode)
    Text(text, style = CanonCaption, color = CanonMuted)
}

@Composable
private fun childRestraintChoiceText(mode: BookingChildRestraintMode): String = when (mode) {
    BookingChildRestraintMode.NotNeeded -> appText("Кресло не требуется", "Ултырғыс кәрәкмәй")
    BookingChildRestraintMode.Own -> appText("Беру своё кресло/бустер", "Үҙемдең ултырғысымды йәки бустерымды алам")
    BookingChildRestraintMode.Driver -> appText("Нужно кресло или бустер водителя", "Йөрөтөүсенең ултырғысы йәки бустеры кәрәк")
}

@Composable
internal fun PendingBookingNotice(expiresAt: String?) {
    val text = if (expiresAt == null) appText(
        "Водитель уже получил запрос. Пока он решает, бронь можно отменить.",
        "Йөрөтөүсе һорауҙы алды. Ул ҡарар иткәнсе бронде кире алырға була.",
    ) else appText(
        "Место будет за тобой после подтверждения. Ждём ответ до ${formatDepart(expiresAt)}.",
        "Урын раҫлауҙан һуң һиңә ҡала. Яуапты ${formatDepart(expiresAt)} ҡәҙәр көтәбеҙ.",
    )
    InfoCard(
        title = appText("Ждём ответа водителя", "Йөрөтөүсенең яуабын көтәбеҙ"),
        text = text,
        icon = Icons.Default.Schedule,
    )
}

@Composable
internal fun ManualBookingDriverDetails(booking: DriverBookingDto) {
    booking.manualRequestExpiresAt?.let { expiresAt ->
        val date = formatDepart(expiresAt)
        Text(appText("Подтверди до $date", "$date ҡәҙәр раҫла"), style = CanonCaption, color = CanonMuted)
    }
    if (booking.largeBaggage) Text(appText("Крупный багаж", "Ҙур багаж"), style = CanonCaption, color = CanonMuted)
    if (booking.routeDetour) Text(appText("Нужен заезд с маршрута", "Юлдан ситкә инеү кәрәк"), style = CanonCaption, color = CanonMuted)
    if (booking.boardingAssistance) BoardingAssistanceNotice()
    booking.childRestraintMode?.let { ChildRestraintNotice(it, forDriver = true, detail = booking.driverChildRestraint) }
    booking.composition?.let { (travelers, baggageSeats) -> BookingCompositionSummary(travelers, baggageSeats) }
}

@Composable
internal fun BoardingAssistanceNotice() {
    Text(appText("Нужна помощь при посадке", "Ултырырға ярҙам кәрәк"), style = CanonCaption, color = CanonMuted)
}

@Composable
internal fun ConfirmDriverBookingButton(assisted: Boolean, enabled: Boolean, modifier: Modifier, onClick: () -> Unit) {
    Button(
        onClick = onClick, enabled = enabled, modifier = modifier.heightIn(min = CanonSpace.huge),
        shape = CanonFieldShape, colors = ButtonDefaults.buttonColors(containerColor = CanonGreen2),
    ) {
        Text(if (assisted) appText("Подтвердить и помочь", "Раҫлау һәм ярҙам итеү")
            else appText("Подтвердить", "Раҫлау"), fontWeight = FontWeight.Bold)
    }
}

@Composable
internal fun PendingDriverBookingActions(
    booking: DriverBookingDto, generation: Long, enabled: Boolean,
    onConfirm: () -> Unit, onConfirmBaggage: (String) -> Unit, onDecline: () -> Unit,
    onConfirmChildRestraint: ((Int, com.yuldash.app.data.ChildRestraintConfirmation) -> Unit)? = null,
) {
    val paused = booking.pausedMeetingPoints.isNotEmpty()
    if (booking.baggageSurchargeRequested || paused) {
        if (booking.baggageSurchargeRequested) {
            DriverPendingBaggageFareCard(booking.bookingId, generation, enabled && !paused,
                isCurrent = { ApiClient.isCurrentSession(generation) }, onConfirm = onConfirmBaggage)
        }
        DeclineBookingButton(booking.passengerName, onDecline, Modifier.fillMaxWidth(), enabled = enabled)
    } else if (booking.childRestraintMode == BookingChildRestraintMode.Driver) {
        DriverRestraintBookingActions(booking, enabled, onConfirmChildRestraint, onDecline)
    } else {
        ManualBookingDriverActions(booking.passengerName, booking.boardingAssistance, enabled, onConfirm, onDecline)
    }
}

@Composable
internal fun ManualBookingDriverActions(
    passengerName: String,
    assisted: Boolean,
    enabled: Boolean,
    onConfirm: () -> Unit,
    onDecline: () -> Unit,
) {
    if (LocalDensity.current.fontScale > 1f) {
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            ConfirmDriverBookingButton(assisted, enabled, Modifier.fillMaxWidth(), onConfirm)
            DeclineBookingButton(passengerName, onDecline, Modifier.fillMaxWidth(), enabled = enabled)
        }
    } else {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            ConfirmDriverBookingButton(assisted, enabled, Modifier.weight(1f), onConfirm)
            DeclineBookingButton(passengerName, onDecline, Modifier.weight(1f), enabled = enabled)
        }
    }
}
