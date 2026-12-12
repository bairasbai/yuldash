package com.yuldash.app

import android.app.DatePickerDialog
import android.app.TimePickerDialog
import android.content.Context
import android.content.res.Configuration
import android.view.ContextThemeWrapper
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.ReturnTripOption
import com.yuldash.app.data.ReturnTripPlan
import com.yuldash.app.data.ReturnTripPlanRequest
import com.yuldash.app.data.ReturnTripStatus
import com.yuldash.app.data.ReturnTripTiming
import com.yuldash.app.data.getReturnTripPlan
import com.yuldash.app.data.returnTripInstant
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import java.time.Instant
import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

private val returnUfaZone = ZoneId.of("Asia/Yekaterinburg")
private val returnDayFormat = DateTimeFormatter.ofPattern("dd.MM.uuuu", Locale.ROOT)
private val returnTimeFormat = DateTimeFormatter.ofPattern("HH:mm", Locale.ROOT)
private const val returnPlaceMaxLength = 120

@Composable
internal fun ReturnTripPlanCard(
    route: NearbyWatchRoute,
    owner: Long,
    seats: Int,
    verifiedOnly: Boolean,
    conditions: Set<String>,
    accepts: () -> Boolean,
    onOpenRide: (Ride) -> Unit,
    onOpenBooking: (Int) -> Unit,
    onSupport: () -> Unit,
) {
    val from = route.to?.trim().orEmpty()
    val to = route.from?.trim().orEmpty()
    if (from.isEmpty() || to.isEmpty() || from.equals(to, ignoreCase = true)) return
    val scope = rememberCoroutineScope()
    val currentAccepts by rememberUpdatedState(accepts)
    val context = LocalContext.current
    val language = LocalAppLanguage.current
    val today = LocalDate.now(returnUfaZone)
    var expanded by remember { mutableStateOf(false) }
    var day by remember { mutableStateOf(route.day?.let { runCatching { LocalDate.parse(it) }.getOrNull() } ?: today) }
    var earliest by remember { mutableStateOf<LocalTime?>(null) }
    var deadline by remember { mutableStateOf<LocalTime?>(null) }
    var extraPickup by remember { mutableStateOf("") }
    var extraDropoff by remember { mutableStateOf("") }
    var checking by remember { mutableStateOf(false) }
    var opening by remember { mutableStateOf(false) }
    var result by remember { mutableStateOf<ReturnTripPlan?>(null) }
    var error by remember { mutableStateOf<ReturnPlanError?>(null) }
    val busy = checking || opening

    fun editForm(change: () -> Unit) {
        if (checking || opening || !currentAccepts()) return
        change()
        result = null
        error = null
    }

    fun submit() {
        if (checking || opening || !currentAccepts() || ApiClient.queueSessionGeneration() != owner) return
        val start = earliest
        val finish = deadline
        result = null
        if (start == null || finish == null || !validReturnWindow(day, start, finish, Instant.now())) {
            error = ReturnPlanError.Window
            return
        }
        val request = ReturnTripPlanRequest(from, to, day, start, finish, extraPickup, extraDropoff, seats, verifiedOnly, conditions)
        error = null
        checking = true
        scope.launch {
            val response = ApiClient.getReturnTripPlan(request, owner)
            ensureActive()
            checking = false
            if (currentAccepts()) ApiClient.runIfUnchangedSession(owner) {
                response.onSuccess { result = it }.onFailure {
                    error = when ((it as? ApiException)?.detailCode) {
                        "return_window" -> ReturnPlanError.Window
                        "return_stops" -> ReturnPlanError.Stops
                        else -> ReturnPlanError.Unavailable
                    }
                }
            }
        }
    }

    fun openOption(option: ReturnTripOption) {
        if (checking || opening || !currentAccepts() || ApiClient.queueSessionGeneration() != owner) return
        val bookingId = option.bookingId
        if (bookingId != null) {
            ApiClient.runIfCurrentSession(owner) { onOpenBooking(bookingId) }
            return
        }
        opening = true
        error = null
        scope.launch {
            val ride = ApiClient.getRide(option.rideId, expectedGeneration = owner).getOrNull()?.toUiRide()
                ?.let { matchReturnOption(it, option, seats) }
            ensureActive()
            opening = false
            if (currentAccepts()) ApiClient.runIfUnchangedSession(owner) {
                if (ride == null) error = ReturnPlanError.RideChanged else onOpenRide(ride)
            }
        }
    }

    Column(
        Modifier.fillMaxWidth().padding(horizontal = CanonSpace.lg, vertical = CanonSpace.xs),
        verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
    ) {
        AppButton(
            text = if (expanded) appText("Свернуть план возвращения", "Ҡайтыу планын йыйырға")
                else appText("Нужна поездка обратно", "Кире яҡҡа сәфәр кәрәк"),
            onClick = {
                if (!checking && !opening && currentAccepts()) ApiClient.runIfUnchangedSession(owner) { expanded = !expanded }
            },
            enabled = !busy,
            style = AppButtonStyle.Secondary,
        )
        AnimatedVisibility(
            visible = expanded,
            enter = fadeIn(tween(CanonMotion.QUICK)) + expandVertically(tween(CanonMotion.NORMAL)),
            exit = fadeOut(tween(CanonMotion.QUICK)) + shrinkVertically(tween(CanonMotion.NORMAL)),
        ) {
            Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                Text(appText("Возвращение в тот же день", "Шул уҡ көндә ҡайтыу"), color = CanonText, style = CanonBodyStrong)
                Text("$from → $to", color = CanonMuted, style = CanonBody)
                ReturnPlanPicker(appText("Дата по Уфе", "Өфө буйынса көн"), day.format(returnDayFormat), !busy) {
                    pickReturnDate(context, language, day, today) { next -> editForm { day = next } }
                }
                ReturnPlanPicker(
                    appText("Посадка не раньше", "Ултырыу ваҡыты, иртәрәк түгел"),
                    earliest?.format(returnTimeFormat), !busy,
                ) {
                    pickReturnTime(context, language, earliest ?: LocalTime.now(returnUfaZone)) { next ->
                        editForm { earliest = next }
                    }
                }
                ReturnPlanPicker(
                    appText("Вернуться до", "Ошо ваҡытҡа тиклем ҡайтырға"),
                    deadline?.format(returnTimeFormat), !busy,
                ) {
                    pickReturnTime(context, language, deadline ?: earliest ?: LocalTime.now(returnUfaZone)) { next ->
                        editForm { deadline = next }
                    }
                }
                Text(
                    appText("Другие остановки можно указать. Если есть тёзки, добавь район.",
                        "Башҡа туҡталыштарҙы күрһәтергә мөмкин. Бер исемле булһа, районын өҫтә."),
                    color = CanonMuted, style = CanonCaption,
                )
                ReturnStopInput(
                    appText("Другая остановка посадки", "Ултырыу өсөн башҡа туҡталыш"),
                    extraPickup, !busy,
                ) { next ->
                    editForm { extraPickup = next }
                }
                ReturnStopInput(
                    appText("Другая остановка высадки", "Төшөү өсөн башҡа туҡталыш"),
                    extraDropoff, !busy,
                ) { next ->
                    editForm { extraDropoff = next }
                }
                AppButton(
                    appText("Проверить обратный рейс", "Кире рейсты тикшерергә"),
                    ::submit, loading = checking, enabled = !opening,
                )
                error?.let {
                    Text(it.label(), style = CanonBody, color = CanonRed,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                }
                result?.let { plan ->
                    ReturnPlanResult(plan, day, opening, ::openOption) {
                        if (currentAccepts()) ApiClient.runIfUnchangedSession(owner, onSupport)
                    }
                }
            }
        }
    }
}

internal fun validReturnWindow(day: LocalDate, start: LocalTime, finish: LocalTime, now: Instant): Boolean =
    start < finish && day.atTime(finish).atZone(returnUfaZone).toInstant() > now

internal fun matchReturnOption(ride: Ride, option: ReturnTripOption, seats: Int): Ride? {
    if (ride.id.toIntOrNull() != option.rideId || ride.hasDeparted || ride.boardingClosed) return null
    if (option.pickupFromStart != (ride.from == option.pickupStop) ||
        option.dropoffAtEnd != (ride.to == option.dropoffStop)) return null
    if (!segmentReady(ride, option.pickupStop, option.dropoffStop)) return null
    if (bookableSeats(ride, option.pickupStop, option.dropoffStop) < seats) return null
    if (option.pickupAt != null && returnStopTime(ride, option.pickupStop) != option.pickupAt) return null
    if (option.dropoffAt != null && !option.dropoffAtEnd && returnStopTime(ride, option.dropoffStop) != option.dropoffAt) return null
    return ride.copy(
        matchedStop = option.pickupStop.takeUnless { option.pickupFromStart },
        matchedFromStart = option.pickupFromStart,
        matchedDropoffStop = option.dropoffStop.takeUnless { option.dropoffAtEnd },
        matchedToEnd = option.dropoffAtEnd,
    )
}

private fun returnStopTime(ride: Ride, stop: String): Instant? {
    val departure = returnTripInstant(ride.departAtIso) ?: return null
    if (ride.from == stop) return departure
    val stops = pickupStops(ride)
    if (stops.size != ride.stopBoardingMinutes.size) return null
    return ride.stopBoardingMinutes.getOrNull(stops.indexOf(stop))?.let { departure.plusSeconds(it * 60L) }
}

@Composable
private fun ReturnPlanPicker(label: String, value: String?, enabled: Boolean, onClick: () -> Unit) {
    Text(label, color = CanonText, style = CanonCaption)
    AppButton(
        value ?: appText("Выбрать время", "Ваҡыт һайларға"),
        onClick, style = AppButtonStyle.Secondary, enabled = enabled,
        modifier = Modifier.semantics { contentDescription = label + (value?.let { " $it" } ?: "") },
    )
}

@Composable
private fun ReturnStopInput(label: String, value: String, enabled: Boolean, onChange: (String) -> Unit) {
    OutlinedTextField(
        value = value, onValueChange = { if (it.length <= returnPlaceMaxLength) onChange(it) },
        label = { Text(label) }, textStyle = CanonBody, singleLine = true,
        enabled = enabled, modifier = Modifier.fillMaxWidth(), shape = CanonFieldShape,
    )
}

@Composable
private fun ReturnPlanResult(
    plan: ReturnTripPlan,
    day: LocalDate,
    opening: Boolean,
    onOpen: (ReturnTripOption) -> Unit,
    onSupport: () -> Unit,
) {
    Column(
        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        verticalArrangement = Arrangement.spacedBy(CanonSpace.xs),
    ) {
        val title = when (plan.status) {
            ReturnTripStatus.Confirmed -> appText("Обратная бронь подтверждена", "Кире юлға бронь раҫланған")
            ReturnTripStatus.Pending -> appText("Бронь ждёт ответа", "Бронь яуап көтә")
            ReturnTripStatus.Available -> if (plan.partial) appText("Найден рейс по расписанию", "Расписание буйынса рейс табылды")
                else appText("Последний известный подходящий рейс", "Билдәле булған һуңғы яраҡлы рейс")
            ReturnTripStatus.NoOffer -> appText("Подходящих рейсов пока нет", "Әлегә яраҡлы рейстар юҡ")
            ReturnTripStatus.Incomplete -> appText("Не можем подтвердить, что получится вернуться вовремя",
                "Ваҡытында ҡайтып етеүҙе раҫлай алмайбыҙ")
        }
        Text(title, color = CanonText, style = CanonBodyStrong)
        plan.trip?.let { option ->
            Text("${option.pickupStop} → ${option.dropoffStop}", color = CanonText, style = CanonBody)
            option.pickupAt?.let { returnOptionTime(it, day) }?.let {
                Text(appText("Посадка $it по Уфе", "Өфө буйынса $it ултырыу"), color = CanonMuted, style = CanonCaption)
            }
            option.dropoffAt?.let { returnOptionTime(it, day) }?.let {
                Text(appText("Высадка $it по расписанию, по Уфе", "Расписание буйынса Өфө ваҡыты менән $it төшөү"),
                    color = CanonMuted, style = CanonCaption)
            }
            val timing = when (option.timing) {
                ReturnTripTiming.Fits -> null
                ReturnTripTiming.Late -> appText("По расписанию позже твоего срока", "Расписание буйынса һинең срогыңдан һуңыраҡ")
                ReturnTripTiming.OutsideWindow -> appText("Посадка вне твоего интервала", "Ултырыу ваҡыты һин һайлаған аралыҡтан ситтә")
                ReturnTripTiming.Unknown -> if (plan.status == ReturnTripStatus.Incomplete) null else appText(
                    "Не можем подтвердить, что получится вернуться вовремя", "Ваҡытында ҡайтып етеүҙе раҫлай алмайбыҙ",
                )
            }
            timing?.let { Text(it, color = CanonText, style = CanonCaption) }
            if (plan.status == ReturnTripStatus.Available && plan.partial) Text(
                appText("Выдача неполная. Могут быть и другие рейсы.", "Эҙләү һөҙөмтәһе тулы түгел. Башҡа рейстар ҙа булыуы мөмкин."),
                color = CanonMuted, style = CanonCaption,
            )
            val openText = if (option.bookingId != null) appText("Открыть бронь", "Бронде асырға")
                else appText("Открыть поездку", "Сәфәрҙе асырға")
            AppButton(openText, { onOpen(option) }, style = AppButtonStyle.Secondary, loading = opening)
        }
        if (plan.status == ReturnTripStatus.NoOffer || plan.status == ReturnTripStatus.Incomplete || plan.trip?.timing != ReturnTripTiming.Fits) {
            AppButton(appText("Написать в поддержку", "Ярҙам хеҙмәтенә яҙырға"), onSupport, style = AppButtonStyle.Secondary)
        }
    }
}

private fun returnOptionTime(time: Instant, day: LocalDate): String {
    val ufaTime = time.atZone(returnUfaZone)
    val clock = ufaTime.format(returnTimeFormat)
    return if (ufaTime.toLocalDate() == day) clock else "${ufaTime.format(returnDayFormat)} $clock"
}

private enum class ReturnPlanError {
    Window, Stops, Unavailable, RideChanged;

    @Composable fun label(): String = when (this) {
        Window -> appText("Проверь дату и время возвращения. Посадка должна быть раньше крайнего срока.",
            "Ҡайтыу көнөн һәм ваҡытын тикшер. Ултырыу ваҡыты һуңғы сиктән иртәрәк булырға тейеш.")
        Stops -> appText("Уточни названия остановок и район, если есть тёзки.",
            "Туҡталыштарҙың исемен һәм бер исемле булһа, районын аныҡла.")
        Unavailable -> appText("Не удалось проверить обратный рейс. Попробуй ещё раз.",
            "Кире рейсты тикшереп булманы. Тағы бер тапҡыр ҡара.")
        RideChanged -> appText("Не удалось подтвердить прежний участок. Проверь обратный рейс ещё раз.",
            "Элекке участканы раҫлап булманы. Кире рейсты тағы бер тапҡыр тикшер.")
    }
}

private fun returnPickerContext(context: Context, language: AppLanguage): Context {
    val locale = Locale.forLanguageTag(if (language == AppLanguage.Ba) "ba" else "ru")
    val config = Configuration(context.resources.configuration).apply { setLocale(locale) }
    return ContextThemeWrapper(context, 0).apply { applyOverrideConfiguration(config) }
}

private fun pickReturnDate(context: Context, language: AppLanguage, day: LocalDate, today: LocalDate, onSelect: (LocalDate) -> Unit) {
    DatePickerDialog(
        returnPickerContext(context, language), R.style.Theme_Yuldash_DatePicker,
        { _, year, month, value -> onSelect(LocalDate.of(year, month + 1, value)) },
        day.year, day.monthValue - 1, day.dayOfMonth,
    ).apply { datePicker.minDate = today.atStartOfDay(ZoneId.systemDefault()).toInstant().toEpochMilli() }.show()
}

private fun pickReturnTime(context: Context, language: AppLanguage, time: LocalTime, onSelect: (LocalTime) -> Unit) {
    TimePickerDialog(
        returnPickerContext(context, language), R.style.Theme_Yuldash_DatePicker,
        { _, hour, minute -> onSelect(LocalTime.of(hour, minute)) }, time.hour, time.minute, true,
    ).show()
}
