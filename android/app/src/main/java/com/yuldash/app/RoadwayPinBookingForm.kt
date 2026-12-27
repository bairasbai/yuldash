package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.Checkbox
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.minimumInteractiveComponentSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.RoadwayBookingReceipt
import com.yuldash.app.data.RoadwayPinApi
import com.yuldash.app.data.RoadwayPinOptions
import com.yuldash.app.data.RoadwayPinQuote
import com.yuldash.app.data.RoadwayPinRole
import com.yuldash.app.data.RoadwayPinVersion
import com.yuldash.app.data.RoadwayPoint
import kotlinx.coroutines.launch

internal data class RoadwayBookingConsent(
    val quote: RoadwayPinQuote, val seats: Int, val payMethod: String, val frontSeat: Boolean, val mode: String?,
)

internal class RoadwayPinFormState {
    var available by mutableStateOf(false)
    var active by mutableStateOf(false)
    var busy by mutableStateOf(false)
    var mapRole by mutableStateOf<RoadwayPinRole?>(null)
    var error by mutableStateOf<String?>(null)
    var quote by mutableStateOf<RoadwayPinQuote?>(null)
        private set
    var consent by mutableStateOf<RoadwayBookingConsent?>(null)
    private var version by mutableStateOf<RoadwayPinVersion?>(null)
    private var anchors by mutableStateOf(emptyList<RoadwayPoint>())
    private var stops by mutableStateOf(emptyMap<RoadwayPinRole, List<RoadwayPoint>>())
    private var selections by mutableStateOf(emptyMap<RoadwayPinRole, RoadwayPoint>())

    fun selected(role: RoadwayPinRole) = selections[role]
    fun options(role: RoadwayPinRole) = (stops[role].orEmpty() + anchors).filter { it.id != selected(otherRole(role))?.id }
    val canCheck: Boolean get() = selections.size == RoadwayPinRole.entries.size && selections.values.any { it.isStop }

    fun select(role: RoadwayPinRole, point: RoadwayPoint) {
        selections = selections + (role to point)
        error = null
        invalidateQuote()
    }

    fun applyLookup(role: RoadwayPinRole, options: RoadwayPinOptions) {
        if (version != null && version != options.version) {
            resetPoints()
            error = "roadway_pin_terms_changed"
        }
        version = options.version
        anchors = options.anchors
        stops = stops + (role to options.stops)
    }

    fun clearRole(role: RoadwayPinRole) {
        invalidateQuote()
        selections = selections - role
        stops = stops - role
        error = null
    }

    suspend fun checkQuote(rideId: Int, generation: Long) =
        RoadwayPinApi.quote(rideId, checkNotNull(version),
            checkNotNull(selected(RoadwayPinRole.Pickup)).id, checkNotNull(selected(RoadwayPinRole.Dropoff)).id, generation)

    fun showQuote(value: RoadwayPinQuote) {
        quote = value
        consent = null
    }

    fun failure(code: String) {
        if (roadwayTermsChanged(code)) resetPoints()
        error = code
    }

    fun exit() {
        resetPoints()
        error = null
        mapRole = null
        active = false
    }

    private fun resetPoints() {
        invalidateQuote()
        version = null
        anchors = emptyList()
        stops = emptyMap()
        selections = emptyMap()
    }

    fun invalidateQuote() {
        quote = null
        consent = null
    }
}

private fun otherRole(role: RoadwayPinRole) =
    if (role == RoadwayPinRole.Pickup) RoadwayPinRole.Dropoff else RoadwayPinRole.Pickup

internal fun roadwayTermsChanged(code: String?) =
    code in setOf("roadway_pin_catalog_changed", "roadway_pin_terms_changed", "roadway_pin_price_changed")

@Composable
internal fun rememberRoadwayPinForm(
    rideId: Int?, generation: Long, eligible: Boolean, recovery: BookingRecoveryState?, isCurrent: () -> Boolean,
): RoadwayPinFormState {
    val state = remember(rideId, generation) { RoadwayPinFormState() }
    val current by rememberUpdatedState(isCurrent)
    LaunchedEffect(rideId, generation, eligible) {
        if (rideId != null && eligible && current()) {
            state.available = RoadwayPinApi.available(generation) && current()
        } else {
            state.available = false
            state.exit()
        }
    }
    val rejection = recovery?.rejectionCode ?: recovery?.outcome?.rejectionCode
    LaunchedEffect(recovery?.slot?.key, recovery?.slot?.state, rejection) {
        if (state.active && rejection != null) state.failure(rejection)
    }
    return state
}

@Composable
internal fun RoadwayPinBookingMap(
    state: RoadwayPinFormState, ride: Ride, generation: Long, isCurrent: () -> Boolean,
    picker: RoadwayPinMapPicker,
) {
    val scope = rememberCoroutineScope()
    val current by rememberUpdatedState(isCurrent)
    val role = state.mapRole ?: return
    val rideId = ride.id.toIntOrNull() ?: return
    // Keep the scope above the dismissible dialog. The draft coordinates live only in this lookup.
    picker(role, ride, { state.mapRole = null }) pin@{ lat, lng ->
        if (!state.active || state.busy || !current()) return@pin
        state.mapRole = null
        state.clearRole(role)
        state.busy = true
        scope.launch {
            try {
                val result = RoadwayPinApi.lookup(rideId, role, lat, lng, generation)
                if (current() && state.active) result.onSuccess { state.applyLookup(role, it) }
                    .onFailure { state.failure(roadwayErrorCode(it)) }
            } finally {
                state.busy = false
            }
        }
    }
}

internal typealias RoadwayPinMapPicker = @Composable (RoadwayPinRole, Ride, () -> Unit, (Double, Double) -> Unit) -> Unit

internal val defaultRoadwayPinMapPicker: RoadwayPinMapPicker = { role, ride, dismiss, pin ->
    RoadwayPinMapDialog(role, ride, dismiss, pin)
}

@Composable
private fun RoadwayPinMapDialog(role: RoadwayPinRole, ride: Ride, onDismiss: () -> Unit, onPin: (Double, Double) -> Unit) {
    val initial = remember(ride.from, ride.to) { cityPoint(ride.from) ?: cityPoint(ride.to) }
    Dialog(onDismissRequest = onDismiss, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        PickupPickerOverlay(initial, onPin, onDismiss, hint = roadwayRoleLabel(role) + " · " +
            appText("Найти проверенные точки", "Тикшерелгән нөктәләрҙе табыу"))
    }
}

@Composable
internal fun RoadwayPinBookingCard(
    state: RoadwayPinFormState, ride: Ride, generation: Long, enabled: Boolean,
    seats: Int, payMethod: String, frontSeat: Boolean, mode: String?,
    onSeatsChange: (Int) -> Unit, isCurrent: () -> Boolean,
) {
    val rideId = ride.id.toIntOrNull() ?: return
    val scope = rememberCoroutineScope()
    val capable = state.active && enabled && !state.busy
    val current by rememberUpdatedState(isCurrent)
    val quote = state.quote
    val consent = quote?.let { RoadwayBookingConsent(it, seats, payMethod, frontSeat, mode) }
    LaunchedEffect(consent) { if (state.consent != consent) state.consent = null }
    AppCard {
        Column(Modifier.fillMaxWidth().padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Text(appText("Безопасная точка на трассе", "Трассала хәүефһеҙ нөктә"), style = CanonBodyStrong, color = CanonText)
            if (!state.active) {
                AppButton(appText("Найти проверенные точки", "Тикшерелгән нөктәләрҙе табыу"),
                    enabled = enabled, style = AppButtonStyle.Secondary, onClick = {
                        if (current()) {
                            state.active = true
                            state.mapRole = RoadwayPinRole.Pickup
                        }
                    })
            } else {
                RoadwayPinRole.entries.forEach { role ->
                    RoadwayPinRoleChoices(state, role, capable, isCurrent = { current() })
                }
                if (state.busy) RoadwayPinStatus(appText("Проверяем точки…", "Нөктәләрҙе тикшерәбеҙ…"))
                state.error?.let { RoadwayPinStatus(roadwayPinMessage(it), error = true) }
                if (!state.canCheck && !state.busy) {
                    Text(appText("Выбери посадку и высадку. Хотя бы одна точка должна быть проверенным карманом или остановкой.",
                        "Ултырыу һәм төшөү урындарын һайла. Кәм тигәндә бер нөктә тикшерелгән юл кеҫәһе йәки туҡталыш булырға тейеш."),
                        style = CanonCaption, color = CanonMuted)
                }
                AppButton(appText("Проверить точки и цену", "Нөктәләрҙе һәм хаҡты тикшереү"),
                    enabled = capable && state.canCheck, style = AppButtonStyle.Secondary, onClick = {
                        if (!current() || !state.canCheck || state.busy) return@AppButton
                        state.invalidateQuote()
                        state.error = null
                        state.busy = true
                        scope.launch {
                            try {
                                val result = state.checkQuote(rideId, generation)
                                if (current() && state.active) result.onSuccess(state::showQuote)
                                    .onFailure { state.failure(roadwayErrorCode(it)) }
                            } finally {
                                state.busy = false
                            }
                        }
                    })
                if (quote != null && consent != null) {
                    RoadwayPriceReview(quote, seats)
                    val available = roadwaySeatLimit(ride, quote)
                    BookingSeatCount(available, seats, quote.priceRub, enabled = capable, onChange = onSeatsChange, showPrice = false)
                    val accepted = state.consent == consent
                    Row(Modifier.fillMaxWidth().minimumInteractiveComponentSize().toggleable(accepted, enabled = capable && seats in 1..available,
                        role = Role.Checkbox, onValueChange = { acceptedNow -> if (current()) state.consent = consent.takeIf { acceptedNow } }),
                        verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(checked = accepted, onCheckedChange = null, enabled = capable && seats in 1..available)
                        Text(appText("Согласен с точками и ценой", "Нөктәләр һәм хаҡ менән ризамын"),
                            Modifier.padding(start = CanonSpace.sm, top = CanonSpace.md, bottom = CanonSpace.md),
                            style = CanonBody, color = CanonText)
                    }
                }
                AppButton(appText("Вернуться к обычной брони", "Ғәҙәти бронләүгә ҡайтыу"),
                    enabled = capable, style = AppButtonStyle.Secondary, onClick = { if (current()) state.exit() })
            }
        }
    }
}

@Composable
private fun RoadwayPinRoleChoices(state: RoadwayPinFormState, role: RoadwayPinRole, enabled: Boolean, isCurrent: () -> Boolean) {
    Column(Modifier.testTag("roadway-pin-${role.wire}"), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        Text(roadwayRoleLabel(role), style = CanonBodyStrong, color = CanonText)
        val mapLabel = when (role) {
            RoadwayPinRole.Pickup -> appText("Искать посадку на карте", "Ултырыу урынын картала эҙләү")
            RoadwayPinRole.Dropoff -> appText("Искать высадку на карте", "Төшөү урынын картала эҙләү")
        }
        AppButton(mapLabel, enabled = enabled, style = AppButtonStyle.Secondary,
            onClick = { if (isCurrent()) state.mapRole = role })
        state.options(role).forEach { point ->
            val selected = state.selected(role) == point
            Row(Modifier.fillMaxWidth().minimumInteractiveComponentSize().selectable(selected, enabled = enabled,
                role = Role.RadioButton, onClick = { if (isCurrent()) state.select(role, point) }), verticalAlignment = Alignment.CenterVertically) {
                RadioButton(selected, onClick = null, enabled = enabled)
                Text(roadwayPointLabel(point), Modifier.padding(start = CanonSpace.sm, top = CanonSpace.md, bottom = CanonSpace.md),
                    style = CanonBody, color = CanonText)
            }
        }
    }
}

internal fun roadwaySeatLimit(ride: Ride, quote: RoadwayPinQuote): Int {
    quote.availableSeats?.let { return it }
    val places = routePlaces(ride)
    fun RoadwayPoint.place() = places.firstOrNull { it == nameRu || it == nameBa }
    val from = quote.capacityFrom.place()
    val to = quote.capacityTo.place()
    return (if (from != null && to != null) bookableSeats(ride, from, to) else ride.seatsByLeg.maxOrNull() ?: ride.seats)
        .coerceIn(0, 8)
}

@Composable
private fun RoadwayPriceReview(quote: RoadwayPinQuote, seats: Int) {
    Text(roadwayRoleLabel(RoadwayPinRole.Pickup) + " · " + roadwayPointLabel(quote.pickup), style = CanonBodyStrong, color = CanonText)
    Text(roadwayRoleLabel(RoadwayPinRole.Dropoff) + " · " + roadwayPointLabel(quote.dropoff), style = CanonBodyStrong, color = CanonText)
    Text(appText("Цена за место", "Урын хаҡы") + " · " + fareAmount(quote.priceRub.toLong()), style = CanonBody, color = CanonText)
    Text(appText("Доплата за точку", "Нөктә өсөн өҫтәмә хаҡ") + " · " + fareAmount(quote.surchargeRub.toLong()), style = CanonBody, color = CanonText)
    val extraMeters = quote.extraMeters.replace('.', ',')
    Text(
        appText("Дополнительное расстояние · $extraMeters м", "Өҫтәмә ара · $extraMeters м"),
        style = CanonBody,
        color = CanonText,
    )
    Text(appText("Итого за места", "Урындарҙың дөйөм хаҡы") + " · " + fareAmount(quote.priceRub.toLong() * seats),
        style = CanonBodyStrong, color = CanonText)
}

@Composable
internal fun RoadwayConfirmedPoints(receipt: RoadwayBookingReceipt, pausedMeetingPoints: Set<String>) {
    val pickup = receipt.pickup.takeUnless { RoadwayPinRole.Pickup.wire in pausedMeetingPoints }
    val dropoff = receipt.dropoff.takeUnless { RoadwayPinRole.Dropoff.wire in pausedMeetingPoints }
    if (pickup == null && dropoff == null) return
    AppCard {
        Column(Modifier.fillMaxWidth().padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Text(appText("Безопасная точка на трассе", "Трассала хәүефһеҙ нөктә"), style = CanonBodyStrong, color = CanonText)
            if (pickup != null)
                Text(roadwayRoleLabel(RoadwayPinRole.Pickup) + " · " + roadwayPointLabel(pickup), style = CanonBody, color = CanonText)
            if (dropoff != null)
                Text(roadwayRoleLabel(RoadwayPinRole.Dropoff) + " · " + roadwayPointLabel(dropoff), style = CanonBody, color = CanonText)
        }
    }
}

@Composable
private fun roadwayRoleLabel(role: RoadwayPinRole) = when (role) {
    RoadwayPinRole.Pickup -> appText("Посадка", "Ултырыу")
    RoadwayPinRole.Dropoff -> appText("Высадка", "Төшөү")
}

@Composable
internal fun roadwayPointLabel(point: RoadwayPoint): String {
    val name = appText(point.nameRu, point.nameBa)
    val time = point.scheduledAt?.let { boardingTimeLabel(it) }.orEmpty()
    val kind = if (point.isStop) appText("Проверенная точка", "Тикшерелгән нөктә") else ""
    return listOf(name, kind, time).filter(String::isNotBlank).joinToString(" · ")
}

@Composable
private fun RoadwayPinStatus(message: String, error: Boolean = false) {
    Text(message, Modifier.semantics { liveRegion = LiveRegionMode.Polite }, style = CanonBody,
        color = if (error) CanonRed else CanonMuted)
}

private fun roadwayErrorCode(error: Throwable) =
    (error as? ApiException)?.detailCode?.takeIf { it.isNotBlank() } ?: "roadway_pin_error"

@Composable
internal fun roadwayPinMessage(code: String): String = when (code) {
    "roadway_pin_no_stops" -> appText("Рядом с пином нет проверенных точек. Попробуй другое место на карте.",
        "Пин янында тикшерелгән нөктәләр юҡ. Картала башҡа урынды һайла.")
    "roadway_pin_pair_unavailable" -> appText("Эту пару точек нельзя выбрать. Попробуй другие точки.",
        "Был ике нөктәне бергә һайлап булмай. Башҡа нөктәләрҙе һайла.")
    "roadway_pin_catalog_changed", "roadway_pin_terms_changed", "roadway_pin_price_changed" ->
        appText("Точки или цена изменились. Выбери точки и проверь цену снова.",
            "Нөктәләр йәки хаҡ үҙгәрҙе. Нөктәләрҙе һайлап, хаҡты яңынан тикшер.")
    "roadway_pin_unavailable", "roadway_pin_route_unavailable" -> appText("Подбор безопасных точек сейчас недоступен.",
        "Хәүефһеҙ нөктәләрҙе һайлау әлегә мөмкин түгел.")
    "roadway_pin_boarding_closed" -> appText("Посадка на эту поездку закрыта.", "Был сәфәргә ултырыу ябылған.")
    "roadway_pin_booking_conflict" -> appText("У тебя уже есть бронь на эту поездку.", "Был сәфәргә бронең бар инде.")
    else -> appText("Не получилось проверить безопасные точки. Попробуй ещё раз.",
        "Хәүефһеҙ нөктәләрҙе тикшереп булманы. Тағы бер тикшереп ҡара.")
}
