package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Schedule
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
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
private fun ManualBookingToggle(label: String, checked: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge)
            .toggleable(value = checked, enabled = enabled, role = Role.Switch, onValueChange = onChange),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label, modifier = Modifier.weight(1f), style = CanonBody, color = CanonText)
        Switch(checked = checked, enabled = enabled, onCheckedChange = null)
    }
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
) {
    val paused = booking.pausedMeetingPoints.isNotEmpty()
    if (booking.baggageSurchargeRequested || paused) {
        if (booking.baggageSurchargeRequested) {
            DriverPendingBaggageFareCard(booking.bookingId, generation, enabled && !paused,
                isCurrent = { ApiClient.isCurrentSession(generation) }, onConfirm = onConfirmBaggage)
        }
        DeclineBookingButton(booking.passengerName, onDecline, Modifier.fillMaxWidth(), enabled = enabled)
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
