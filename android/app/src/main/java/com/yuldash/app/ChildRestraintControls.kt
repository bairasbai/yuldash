package com.yuldash.app

import androidx.compose.animation.AnimatedContent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Remove
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.BookingChildRestraintMode
import com.yuldash.app.data.ChildRestraintCapabilities
import com.yuldash.app.data.ChildRestraintConfirmation
import com.yuldash.app.data.ChildRestraintCount
import com.yuldash.app.data.DriverBookingDto
import com.yuldash.app.data.DriverChildRestraint
import com.yuldash.app.data.updateRideChildRestraintStock
import kotlinx.coroutines.launch

internal data class ChildRestraintSelection(
    val mode: BookingChildRestraintMode?,
    val count: ChildRestraintCount,
    val mixed: Boolean,
    val available: Boolean?,
    val checkFailed: Boolean,
    val stock: ChildRestraintCount?,
    val select: (BookingChildRestraintMode) -> Unit,
    val selectMixed: () -> Unit,
    val changeCount: (ChildRestraintCount) -> Unit,
    val checkAgain: () -> Unit,
) {
    val request get() = count.takeIf { mode == BookingChildRestraintMode.Driver }
    val visible get() = available != false || mode != null
    val requiresDriver get() = mode == BookingChildRestraintMode.Driver
    val canBookWithoutRestraint get() =
        !mixed && (mode == null || mode == BookingChildRestraintMode.NotNeeded) && childRestraintReady(available, mode)
    fun canUseBaggageFare() = mode == null || mode == BookingChildRestraintMode.NotNeeded
    fun ready(travelers: Int, baggageFare: Boolean = false) = !mixed && (!baggageFare || canUseBaggageFare()) &&
        childRestraintReady(available, mode, request, stock, travelers)
}

internal fun restraintTravelerLimit(ride: Ride?, seats: Int, baggageSeats: Int, forAnother: Boolean): Int =
    if (!forAnother && ride?.travelerCountAvailable == true) seats - baggageSeats else 1

@Composable
internal fun rememberChildRestraintSelection(
    ride: Ride?, creating: Boolean, revision: Long, generation: Long, guest: RestoredGuestBooking?, isCurrent: () -> Boolean,
): ChildRestraintSelection {
    var mode by rememberSaveable(ride?.id, revision, generation) { mutableStateOf(guest?.childRestraintMode) }
    var mixed by rememberSaveable(ride?.id, revision, generation) { mutableStateOf(false) }
    var seats by rememberSaveable(ride?.id, revision, generation) { mutableIntStateOf(guest?.childRestraintRequest?.seats ?: 0) }
    var boosters by rememberSaveable(ride?.id, revision, generation) { mutableIntStateOf(guest?.childRestraintRequest?.boosters ?: 0) }
    val check = creating && ride?.directBookingPolicyV52 == true
    var attempt by remember(revision, check) { mutableIntStateOf(0) }
    var result by remember(generation, revision, check, attempt) { mutableStateOf<Result<ChildRestraintCapabilities>?>(null) }
    LaunchedEffect(generation, revision, check, attempt) {
        if (check && isCurrent()) {
            val refreshed = ApiClient.bookingChildRestraintCapabilities(generation)
            if (isCurrent()) result = refreshed
        }
    }
    val capabilities = result?.getOrNull()
    val stock = ride?.childRestraintStock?.takeIf { capabilities?.driver == true && it.total > 0 }
    return ChildRestraintSelection(
        mode, ChildRestraintCount(seats, boosters), mixed, if (check) capabilities?.choice else false,
        result?.isFailure == true, stock,
        select = {
            mixed = false
            mode = it
        },
        selectMixed = {
            mixed = true
            mode = null
        },
        changeCount = { count ->
            seats = count.seats
            boosters = count.boosters
        },
        checkAgain = { attempt++ },
    )
}

@Composable
internal fun DriverRestraintRequestFields(selection: ChildRestraintSelection, travelers: Int, enabled: Boolean) {
    val stock = selection.stock
    if (stock == null) {
        Text(appText("Запрос кресла у водителя сейчас недоступен. Выбери другой вариант.",
            "Әле йөрөтөүсенән ултырғыс һорап булмай. Башҡа вариантты һайла."), style = CanonCaption, color = CanonMuted)
        return
    }
    val count = selection.count
    ChildRestraintCounters(count, stock, travelers, enabled, selection.changeCount)
    val message = if (count.fits(stock, travelers)) appText(
        "Водитель проверит, подходят ли устройства, и подтвердит бронь.",
        "Йөрөтөүсе ултырғыстарҙың яраҡлылығын тикшереп, бронде раҫлаясаҡ.",
    ) else appText("Укажи нужные кресла и бустеры по числу пассажиров.",
        "Кәрәкле ултырғыстарҙы һәм бустерҙарҙы юлсылар һанына ҡарап күрһәт.")
    Text(message, style = CanonCaption, color = CanonMuted)
}

@Composable
internal fun ChildRestraintCounters(
    value: ChildRestraintCount, maximum: ChildRestraintCount, totalLimit: Int, enabled: Boolean,
    onChange: (ChildRestraintCount) -> Unit,
) {
    val canIncrease = enabled && value.total < totalLimit
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        ChildRestraintCounter(appText("Кресла", "Ултырғыстар"), value.seats, enabled, canIncrease && value.seats < maximum.seats) {
            onChange(value.copy(seats = it))
        }
        ChildRestraintCounter(appText("Бустеры", "Бустерҙар"), value.boosters, enabled, canIncrease && value.boosters < maximum.boosters) {
            onChange(value.copy(boosters = it))
        }
    }
}

@Composable
private fun ChildRestraintCounter(label: String, count: Int, enabled: Boolean, canIncrease: Boolean, onChange: (Int) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label, Modifier.weight(1f), style = CanonBody, color = CanonText)
        IconButton(enabled = enabled && count > 0, onClick = { onChange(count - 1) }) {
            Icon(Icons.Default.Remove, appText("Уменьшить · $label", "Кәметеү · $label"))
        }
        AnimatedContent(targetState = count, label = "childRestraintCount") {
            Text(it.toString(), style = CanonBodyStrong, color = CanonText)
        }
        IconButton(enabled = canIncrease, onClick = { onChange(count + 1) }) {
            Icon(Icons.Default.Add, appText("Увеличить · $label", "Арттырыу · $label"))
        }
    }
}

@Composable
private fun childRestraintCountsLabel(count: ChildRestraintCount): String = appText(
    "Кресла · ${count.seats}   Бустеры · ${count.boosters}",
    "Ултырғыстар · ${count.seats}   Бустерҙар · ${count.boosters}",
)

@Composable
internal fun ChildRestraintCountsText(count: ChildRestraintCount) {
    Text(childRestraintCountsLabel(count), style = CanonCaption, color = CanonMuted)
}

@Composable
internal fun childRestraintRejectionText(code: String?): String? = when (code) {
    "child_restraint_capacity_taken" -> appText("На этом участке не хватает подходящих кресел или бустеров.",
        "Был участкала яраҡлы ултырғыс йәки бустер етмәй.")
    "child_restraint_stock_unavailable" -> appText("Кресла и бустеры для этой машины пока не подтверждены.",
        "Был машина өсөн ултырғыстар һәм бустерҙар әлегә раҫланмаған.")
    "child_restraint_driver_confirmation_unavailable" -> appText("Водитель пока не может подтвердить кресло для этой брони.",
        "Йөрөтөүсе был бронь өсөн балалар ултырғысын әлегә раҫлай алмай.")
    "child_restraint_request_count" -> appText("Укажи нужные кресла и бустеры по числу пассажиров.",
        "Кәрәкле ултырғыстарҙы һәм бустерҙарҙы юлсылар һанына ҡарап күрһәт.")
    else -> null
}

@Composable
internal fun DriverRestraintNotice(detail: DriverChildRestraint) {
    Text(if (detail.confirmed) appText("Устройства подтверждены", "Ултырғыстар һәм бустерҙар раҫланды")
        else appText("Запрос устройств ждёт подтверждения", "Ултырғыстар һәм бустерҙар раҫлауҙы көтә"),
        style = CanonCaption, color = CanonMuted)
    ChildRestraintCountsText(detail.request)
}

@Composable
internal fun DriverRestraintBookingActions(
    booking: DriverBookingDto, enabled: Boolean, onConfirm: ((Int, ChildRestraintConfirmation) -> Unit)?,
    onDecline: () -> Unit,
) {
    val version = booking.driverChildRestraint?.takeUnless { it.confirmed }?.termsVersion
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
        if (version != null && onConfirm != null) {
            Button(enabled = enabled, onClick = {
                onConfirm(booking.bookingId, ChildRestraintConfirmation(version, booking.boardingAssistance))
            }, modifier = Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge), shape = CanonFieldShape) {
                Text(if (booking.boardingAssistance) appText("Подтверждаю подходящие устройства и помогу при посадке",
                    "Яраҡлы ултырғыстарҙы һәм бустерҙарҙы раҫлайым, ултырырға ярҙам итәсәкмен")
                    else appText("Подтверждаю подходящие устройства", "Яраҡлы ултырғыстарҙы һәм бустерҙарҙы раҫлайым"),
                    style = CanonBodyStrong)
            }
        } else {
            Text(appText("Обнови заявки, чтобы подтвердить кресла и бустеры.",
                "Ултырғыстарҙы һәм бустерҙарҙы раҫлау өсөн заявкаларҙы яңырт."), style = CanonCaption, color = CanonMuted)
        }
        DeclineBookingButton(booking.passengerName, onDecline, Modifier.fillMaxWidth(), enabled = enabled)
    }
}

@Composable
internal fun rememberDriverRestraintStockSlot(
    rides: List<Ride>, generation: Long, ridesReload: Int, onRefresh: () -> Unit,
): (@Composable (Ride) -> Unit)? {
    val eligible = rides.any { it.canConfigureChildRestraint() }
    var retry by remember(generation, eligible) { mutableIntStateOf(0) }
    var result by remember(generation, eligible, ridesReload, retry) { mutableStateOf<Result<ChildRestraintCapabilities>?>(null) }
    LaunchedEffect(generation, eligible, ridesReload, retry) {
        if (eligible) result = ApiClient.bookingChildRestraintCapabilities(generation)
    }
    if (!eligible || result?.getOrNull()?.driver == false) return null
    return { ride ->
        if (ride.canConfigureChildRestraint()) {
            when {
                result?.isFailure == true -> OutlinedButton(
                    onClick = { retry++ },
                    shape = CanonItemShape,
                    modifier = Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge),
                ) {
                    Text(appText("Не удалось загрузить настройки кресел. Повторить?",
                        "Ултырғыс көйләүҙәрен тейәп булманы. Ҡабатларғамы?"), style = CanonBody)
                }
                result == null -> Text(appText("Загружаем настройки кресел…", "Ултырғыс көйләүҙәрен тейәйбеҙ…"),
                    style = CanonCaption, color = CanonMuted)
                else -> DriverRestraintStockAction(ride, generation, onRefresh)
            }
        }
    }
}

private fun Ride.canConfigureChildRestraint(): Boolean =
    directBookingPolicyV52 && !hasDeparted && !boardingClosed

@Composable
internal fun DriverRestraintStockAction(ride: Ride, generation: Long, onRefresh: () -> Unit) {
    val rideId = ride.id.toIntOrNull() ?: return
    if (!ride.canConfigureChildRestraint()) return
    val initial = ride.childRestraintStock ?: ChildRestraintCount.Empty
    var saved by remember(generation, rideId, ride.termsVersion, initial) { mutableStateOf(initial) }
    var opened by remember(generation, rideId, ride.termsVersion) { mutableStateOf(false) }
    OutlinedButton(onClick = { opened = true }, enabled = ApiClient.isCurrentSession(generation),
        shape = CanonItemShape, modifier = Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge)) {
        Text(appText("Настроить кресла и бустеры", "Ултырғыстарҙы һәм бустерҙарҙы көйләү"), style = CanonBody)
    }
    if (saved.total > 0) ChildRestraintCountsText(saved)
    if (opened) DriverRestraintStockDialog(rideId, generation, ride.termsVersion, saved,
        onClose = { opened = false }, onRefresh = { opened = false; onRefresh() },
        onSaved = { saved = it; opened = false; onRefresh() })
}

@Composable
private fun DriverRestraintStockDialog(
    rideId: Int, generation: Long, version: Long, initial: ChildRestraintCount,
    onClose: () -> Unit, onRefresh: () -> Unit, onSaved: (ChildRestraintCount) -> Unit,
) {
    var stock by remember { mutableStateOf(initial) }
    var busy by remember { mutableStateOf(false) }
    var failure by remember { mutableStateOf<Throwable?>(null) }
    val scope = rememberCoroutineScope()
    AlertDialog(
        onDismissRequest = { if (!busy) onClose() },
        shape = CanonCardShape, containerColor = CanonSurface,
        title = { Text(appText("Кресла и бустеры для рейса", "Рейс өсөн ултырғыстар һәм бустерҙар"), style = CanonTitle) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                val max = ChildRestraintCount.MaxPerKind
                ChildRestraintCounters(stock, ChildRestraintCount(max, max), max + max, !busy) { stock = it }
                failure?.let {
                    Text(serverSaid(it, appText("Не удалось сохранить. Проверь связь и повтори.",
                        "Һаҡлап булманы. Бәйләнеште тикшер ҙә ҡабатла.")), style = CanonCaption, color = CanonRed)
                    TextButton(enabled = !busy, onClick = onRefresh) {
                        Text(appText("Обновить рейс", "Рейсты яңыртыу"))
                    }
                }
            }
        },
        dismissButton = {
            TextButton(enabled = !busy, onClick = onClose) { Text(appText("Закрыть", "Ябыу")) }
        },
        confirmButton = {
            TextButton(enabled = !busy, onClick = {
                if (!ApiClient.isCurrentSession(generation)) return@TextButton
                val selected = stock
                busy = true
                failure = null
                scope.launch {
                    try {
                        val result = updateRideChildRestraintStock(generation, rideId, version, selected)
                        ApiClient.runIfCurrentSession(generation) { result.onSuccess { onSaved(selected) }.onFailure { failure = it } }
                    } finally {
                        busy = false
                    }
                }
            }) {
                Text(if (busy) appText("Сохраняем…", "Һаҡлайбыҙ…") else appText("Сохранить", "Һаҡларға"))
            }
        },
    )
}

@Composable
internal fun DriverChildRestraintAndBoardingActions(
    ride: Ride, stock: (@Composable (Ride) -> Unit)?, onDepartRide: suspend (Int) -> Result<Unit>,
) {
    stock?.invoke(ride)
    RideBoardingActions(ride, onDepartRide)
}
