package com.yuldash.app

import android.widget.Toast
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.Modifier
import com.yuldash.app.data.Analytics
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.BookingDecision
import com.yuldash.app.data.BookingDecisionAction
import com.yuldash.app.data.BookingDecisionApi
import com.yuldash.app.data.BookingDecisionFailure
import com.yuldash.app.data.BookingDecisionOutcome
import com.yuldash.app.data.CommandIntent
import com.yuldash.app.data.PROMISED_RESTRAINT_REFUSAL_REASON
import com.yuldash.app.data.PassengerCancellationTerms
import com.yuldash.app.data.ShortfallJunctionTerms
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

@Stable
internal class TripCancellationWork(
    private val scope: CoroutineScope,
    private val onJunctionResolved: () -> Unit,
    private val routeCurrent: () -> Boolean,
) {
    var busy by mutableStateOf(false)
        private set
    var completion by mutableIntStateOf(0)
        private set

    fun current() = scope.isActive && routeCurrent()

    fun refreshJunction() { if (current()) onJunctionResolved() }

    fun launch(action: suspend () -> Unit): Boolean {
        if (busy || !current()) return false
        busy = true
        scope.launch {
            try {
                if (current()) action()
            } finally {
                busy = false
                completion++
            }
        }
        return true
    }
}

internal data class PassengerCancellationUi(
    val open: () -> Unit,
    val openShortfall: () -> Unit,
    val openJunction: (ShortfallJunctionTerms) -> Unit,
    val blocked: Boolean,
    val hasPending: Boolean,
    val content: (@Composable () -> Unit)?,
)

@Composable
internal fun shortfallJunctionLabel(side: String?): String = when (side) {
    "pickup" -> appText("Запасная остановка для посадки", "Ултырыу өсөн запас туҡталыш")
    "dropoff" -> appText("Запасная остановка для высадки", "Төшөү өсөн запас туҡталыш")
    else -> appText("Запасная остановка", "Запас туҡталыш")
}

@Composable
internal fun rememberActiveTripPassengerCancellation(
    generation: Long,
    bookingId: Int?,
    role: String,
    bookingStatus: String,
    isCurrent: () -> Boolean,
    onStatus: (String) -> Unit,
    onRetry: () -> Unit,
    work: TripCancellationWork?,
): PassengerCancellationUi? {
    if (bookingId == null || role != "passenger") return null
    val context = LocalContext.current
    val cancellationToast = passengerCancellationToast()
    return rememberPassengerCancellation(generation, bookingId,
        "confirmed".takeIf { activeTripShowsCancel(role, hasBooking = true, bookingStatus = bookingStatus) },
        isCurrent = isCurrent, work = work) { result ->
        val status = result?.bookingStatus
        status?.let(onStatus)
        when (status) {
            "cancelled" -> {
                Toast.makeText(context, cancellationToast(result), Toast.LENGTH_LONG).show()
            }
            "done" -> Unit
            else -> onRetry()
        }
    }
}

@Composable
internal fun ActiveTripCancellationRecovery(
    generation: Long,
    bookingId: Int,
    role: () -> String,
    isCurrent: () -> Boolean,
    work: TripCancellationWork?,
    onChanged: () -> Unit,
) {
    fun current(): Boolean {
        val currentRole = role()
        return isCurrent() && (currentRole.isBlank() || currentRole == "passenger")
    }
    TripAuthorityContent(::current) {
        val cancellation = rememberPassengerCancellation(generation, bookingId, isCurrent = ::current, work = work) {
            if (current()) onChanged()
        }
        if (cancellation.hasPending) cancellation.content?.invoke()
    }
}

@Composable
internal fun rememberPassengerCancellation(
    generation: Long,
    bookingId: Int? = null,
    status: String? = null,
    isCurrent: () -> Boolean = { true },
    work: TripCancellationWork? = null,
    onChanged: (BookingDecisionOutcome?) -> Unit,
): PassengerCancellationUi {
    val scope = rememberCoroutineScope()
    val current by rememberUpdatedState(isCurrent)
    val changed by rememberUpdatedState(onChanged)
    val liveStatus by rememberUpdatedState(status)
    var pending by remember(generation, bookingId) { mutableStateOf<List<BookingDecision>>(emptyList()) }
    var localBusy by remember(generation, bookingId) { mutableStateOf(false) }
    var loadError by remember(generation, bookingId) { mutableStateOf(false) }
    var reload by remember(generation, bookingId) { mutableIntStateOf(0) }
    var open by remember(generation, bookingId) { mutableStateOf(false) }
    var junction by remember(generation, bookingId) { mutableStateOf<ShortfallJunctionTerms?>(null) }
    var junctionOutcome by remember(generation, bookingId) { mutableStateOf(false) }
    var terms by remember(generation, bookingId) { mutableStateOf<PassengerCancellationTerms?>(null) }
    var checkShortfall by remember(generation, bookingId) { mutableStateOf(false) }
    var reason by remember(generation, bookingId) { mutableStateOf("") }
    var outcome by remember(generation, bookingId) { mutableStateOf<BookingDecisionOutcome?>(null) }
    var error by remember(generation, bookingId) { mutableStateOf<Throwable?>(null) }

    fun active() = scope.isActive && ApiClient.isCurrentSession(generation) && current()
    fun canSend() = work?.current() ?: active()
    fun busyNow() = localBusy || work?.busy == true
    val busy = busyNow()

    suspend fun refresh() {
        if (!active()) return
        val saved = BookingDecisionApi.pending(generation, passenger = true)
        if (!active()) return
        saved.onSuccess { rows ->
            pending = rows.filter { bookingId == null || it.bookingId == bookingId }
            loadError = false
        }.onFailure { loadError = true }
    }
    LaunchedEffect(generation, bookingId, reload, work?.completion) { refresh() }
    LaunchedEffect(status) {
        if (status == null || terms?.status?.let { it != status } == true) open = false
        if (status != "confirmed") junction = null
    }

    fun <T> run(request: suspend () -> Result<T>, surviveHold: Boolean = false, forJunction: Boolean = false, accept: (T) -> Unit) {
        if (busyNow() || !active()) return
        localBusy = true
        outcome = null
        junctionOutcome = forJunction
        error = null
        val perform: suspend () -> Unit = perform@{
            try {
                if (!active()) return@perform
                val result = request()
                if (!active()) return@perform
                result.onSuccess(accept).onFailure {
                    error = it
                    when ((it as? BookingDecisionFailure)?.problem) {
                        CommandIntent.Problem.Changed -> { open = false; changed(null) }
                        CommandIntent.Problem.Unknown -> open = false
                        else -> Unit
                    }
                }
                refresh()
            } finally { if (scope.isActive) localBusy = false }
        }
        if (surviveHold && work != null) {
            if (!work.launch(perform)) localBusy = false
        } else scope.launch { perform() }
    }

    fun prepare(shortfall: Boolean) {
        if (busyNow() || pending.isNotEmpty() || !active()) return
        val id = bookingId ?: return
        val stage = liveStatus ?: return
        if (shortfall && stage != "confirmed") return
        checkShortfall = shortfall
        open = true
        terms = null
        reason = ""
        run({ BookingDecisionApi.preparePassengerCancellation(generation, id, stage, shortfall) }) {
            if (open && liveStatus == it.status) terms = it
            else if (liveStatus != it.status) { open = false; changed(null) }
        }
    }

    fun apply(value: BookingDecisionOutcome, submitted: Boolean = false) {
        outcome = value
        if (value.state == CommandIntent.State.Unknown) return
        if (submitted && value.bookingStatus == "cancelled") Analytics.log("booking_cancel")
        changed(value)
    }

    fun runJunction(request: suspend () -> Result<BookingDecisionOutcome>) {
        run({
            request().onSuccess { if (it.state != CommandIntent.State.Unknown) work?.refreshJunction() }
        }, surviveHold = true, forJunction = true) { outcome = it }
    }

    fun openJunction(preview: ShortfallJunctionTerms) {
        if (work == null || !active() || busyNow() || pending.isNotEmpty() || liveStatus != "confirmed" ||
            preview.bookingId != bookingId) return
        open = false
        junction = preview
    }

    junction?.takeIf { status == "confirmed" }?.let { preview ->
        AlertDialog(
            onDismissRequest = { junction = null },
            containerColor = CanonSurface,
            shape = CanonCardShape,
            title = { Text(shortfallJunctionLabel(preview.requestedSide)) },
            text = {
                val side = if (preview.side == "pickup") appText("Посадка", "Ултырыу")
                    else appText("Высадка", "Төшөү")
                Text("$side · ${preview.stop}")
            },
            confirmButton = {
                TextButton(enabled = !busy, onClick = {
                    if (!active() || busyNow() || pending.isNotEmpty() || liveStatus != "confirmed") return@TextButton
                    junction = null
                    runJunction { BookingDecisionApi.chooseShortfallJunction(generation, preview, ::canSend) }
                }) { Text(appText("Перейти на запасную остановку", "Запас туҡталышҡа күсергә")) }
            },
            dismissButton = {
                TextButton(onClick = { junction = null }) { Text(appText("Оставить прежнюю точку", "Элекке урынды ҡалдырырға")) }
            },
        )
    }

    if (open && status != null) {
        val preview = terms?.takeIf { it.status == status }
        val restraintRefusal = reason == PROMISED_RESTRAINT_REFUSAL_REASON
        AlertDialog(
            onDismissRequest = { open = false },
            containerColor = CanonSurface,
            shape = CanonCardShape,
            title = {
                Text(if (checkShortfall || status == "pending") appText("Отменить бронь?", "Бронде кире алырғамы?")
                    else appText("Отменить поездку?", "Сәфәрҙе кире аларғамы?"))
            },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
                    Text(if (restraintRefusal) appText(
                        "Бронь отменится без штрафа. Водитель сможет ответить в разборе.",
                        "Бронь штрафһыҙ кире алынасаҡ. Йөрөтөүсе тикшереүҙә яуап бирә аласаҡ.",
                    ) else when (preview?.consequence) {
                        "driver_departed" -> appText("Водитель уже в пути. При отмене он получит уведомление, а место освободится.", "Йөрөтөүсе инде юлда. Кире алһаң, уға хәбәр барасаҡ һәм урын бушаясаҡ.")
                        "late" -> appText("До выезда осталось мало времени. При отмене водитель получит уведомление, а место освободится.", "Юлға сығырға аҙ ваҡыт ҡалды. Кире алһаң, йөрөтөүсе хәбәр аласаҡ һәм урын бушаясаҡ.")
                        "early" -> appText("Место освободится, а водитель получит уведомление.", "Урын бушаясаҡ, ә йөрөтөүсе хәбәр аласаҡ.")
                        "no_penalty" -> appText("Места освободятся. Штрафа не будет.", "Урындар бушаясаҡ. Штраф булмаясаҡ.")
                        else -> error?.let { passengerCancellationError(it) }
                            ?: appText("Проверяем условия отмены…", "Кире алыу шарттарын тикшерәбеҙ…")
                    })
                    if (!checkShortfall && preview?.status == "confirmed") {
                        Text(appText("Причина (по желанию)", "Сәбәбе (теләгәнсә)"), color = CanonMuted, style = CanonCaption)
                        listOf(
                            "plans_changed" to appText("Планы поменялись", "Пландар үҙгәрҙе"),
                            "found_other" to appText("Нашёл другой вариант", "Башҡа юл таптым"),
                            "driver_no_response" to appText("Водитель не отвечает", "Йөрөтөүсе яуап бирмәй"),
                        ).forEach { (code, label) ->
                            FilterChip(selected = reason == code, onClick = { reason = if (reason == code) "" else code },
                                label = { Text(label) }, enabled = !busy)
                        }
                        if (preview.promisedRestraintMeetingVersion != null) {
                            FilterChip(
                                selected = restraintRefusal,
                                onClick = { reason = if (restraintRefusal) "" else PROMISED_RESTRAINT_REFUSAL_REASON },
                                label = { Text(appText("Нет обещанного кресла", "Вәғәҙә ителгән ултырғыс юҡ")) },
                                enabled = !busy,
                            )
                        }
                    }
                }
            },
            confirmButton = {
                if (preview != null) TextButton(enabled = !busy, onClick = {
                    if (liveStatus != preview.status || !active() || busyNow()) return@TextButton
                    val chosen = reason
                    open = false
                    run({ BookingDecisionApi.cancelPassenger(generation, preview, chosen, ::canSend) },
                        surviveHold = preview.action == BookingDecisionAction.PassengerCancelShortfall) { apply(it, submitted = true) }
                }) {
                    Text(if (restraintRefusal) appText("Отменить и открыть разбор", "Кире алырға һәм тикшереү асырға")
                        else appText("Да, отменить", "Эйе, кире алырға"), color = CanonRed)
                }
                else if (error != null) TextButton(enabled = !busy, onClick = { prepare(checkShortfall) }) {
                    Text(appText("Повторить проверку", "Тикшереүҙе ҡабатлау"))
                }
            },
            dismissButton = { TextButton(onClick = { open = false }) { Text(appText("Оставить бронь", "Бронде ҡалдырырға")) } },
        )
    }

    val content: (@Composable () -> Unit)? = if (pending.isNotEmpty() || loadError || outcome != null || (error != null && !open)) {
        {
            Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
                if (loadError) {
                    Text(appText("Не удалось открыть сохранённые запросы отмены.", "Кире алыуҙың һаҡланған һорауҙарын асып булманы."), style = CanonCaption)
                    TextButton(onClick = { reload++ }, enabled = !busy) {
                        Text(appText("Повторить проверку", "Тикшереүҙе ҡабатлау"))
                    }
                }
                pending.forEach { row ->
                    val isJunction = row.action == BookingDecisionAction.PassengerShortfallJunction
                    val label = if (isJunction) shortfallJunctionLabel(row.junctionSide)
                        else appText("Запрос отмены брони", "Бронды кире алыу һорауы")
                    val id = row.bookingId
                    Text("$label №$id", style = CanonBodyStrong)
                    TextButton(enabled = !busy, onClick = {
                        if (isJunction) runJunction { BookingDecisionApi.check(generation, row, false) }
                        else run({ BookingDecisionApi.check(generation, row, false) }) { apply(it) }
                    }) {
                        Text(appText("Проверить запрос", "Һорауҙы тикшереү"))
                    }
                    TextButton(enabled = !busy, onClick = {
                        if (isJunction) runJunction { BookingDecisionApi.repeat(generation, row, ::canSend) }
                        else run({ BookingDecisionApi.repeat(generation, row, ::canSend) },
                            surviveHold = row.action.privateHold != null) { apply(it) }
                    }) {
                        Text(appText("Повторить тот же запрос", "Шул уҡ һорауҙы ҡабатлау"))
                    }
                    TextButton(enabled = !busy, onClick = {
                        if (isJunction) runJunction { BookingDecisionApi.check(generation, row, true) }
                        else run({ BookingDecisionApi.check(generation, row, true) }) { apply(it) }
                    }) {
                        Text(appText("Закрыть запрос", "Һорауҙы ябыу"))
                    }
                }
                if (!open) error?.let {
                    val message = if (junctionOutcome) appText("Не получилось проверить, сохранилось ли действие", "Ғәмәлдең һаҡланыуын тикшереп булманы")
                        else passengerCancellationError(it)
                    Text(message, style = CanonCaption)
                }
                outcome?.let {
                    if (!junctionOutcome) Text(passengerCancellationMessage(it), style = CanonCaption)
                    else if (it.state == CommandIntent.State.Rejected) Text(appText("Действие больше недоступно", "Ғәмәл хәҙер мөмкин түгел"), style = CanonCaption)
                }
            }
        }
    } else null
    return PassengerCancellationUi(
        { prepare(false) }, { prepare(true) }, ::openJunction, busy || pending.isNotEmpty(), pending.isNotEmpty(), content,
    )
}

@Composable
private fun passengerCancellationError(error: Throwable): String = when ((error as? BookingDecisionFailure)?.problem) {
    CommandIntent.Problem.Changed -> appText("Статус брони изменился. Проверь поездку.", "Бронь торошо үҙгәрҙе. Сәфәрҙе тикшер.")
    CommandIntent.Problem.Unknown -> appText("Результат отмены пока неизвестен. Проверь запрос.", "Кире алыу һөҙөмтәһе әлегә билдәһеҙ. Һорауҙы тикшер.")
    CommandIntent.Problem.Expired -> appText("Срок повтора истёк. Проверь или закрой запрос.", "Ҡабатлау ваҡыты үтте. Һорауҙы тикшер йәки яп.")
    else -> appText("Не получилось проверить отмену. Попробуй ещё раз.", "Кире алыуҙы тикшереп булманы. Тағы ҡабатла.")
}

@Composable
internal fun passengerCancellationToast(): (BookingDecisionOutcome?) -> String {
    val restraintRefusal = promisedRestraintRefusalMessage()
    val contactCancel = appText(
        "Договорились ехать? Заверши поездку в приложении — так работает защита и SOS 💚",
        "Барырға һөйләштегеҙме? Сәфәрҙе ҡушымтала тамамла — шулай яҡлау һәм SOS эшләй 💚",
    )
    val cancelled = appText("Поездка отменена", "Сәфәр кире алынды")
    return { outcome ->
        when {
            outcome?.childRestraintRefusal == true -> restraintRefusal
            outcome?.contactThenCancel == true -> contactCancel
            else -> cancelled
        }
    }
}

@Composable
private fun promisedRestraintRefusalMessage() =
    appText("Бронь отменена. Разбор открыт.", "Бронь кире алынды. Тикшереү асылды.")

@Composable
private fun passengerCancellationMessage(outcome: BookingDecisionOutcome): String = when (outcome.state) {
    CommandIntent.State.Unknown -> appText("Сервер ещё не видит запрос. Его можно повторить или закрыть.", "Сервер һорауҙы әлегә күрмәй. Уны ҡабатларға йәки ябырға мөмкин.")
    CommandIntent.State.Closed -> appText("Запрос закрыт. Можно начать отмену заново.", "Һорау ябылды. Кире алыуҙы яңынан башларға мөмкин.")
    CommandIntent.State.Rejected -> if (outcome.rejectionCode in setOf("cancel_terms_changed", "detour_shortfall_cancel_changed"))
        appText("Условия отмены изменились. Открой отмену заново.", "Кире алыу шарттары үҙгәрҙе. Кире алыуҙы яңынан ас.")
    else appText("Отмена отклонена. Проверь текущий статус брони.", "Кире алыу кире ҡағылды. Бронь торошон тикшер.")
    CommandIntent.State.Applied -> when (outcome.bookingStatus) {
        "done" -> appText("Поездка уже завершена.", "Сәфәр инде тамамланған.")
        "cancelled" -> when {
            outcome.childRestraintRefusal -> promisedRestraintRefusalMessage()
            outcome.contactThenCancel -> appText("Поездка отменена. Если договорились ехать, заверши поездку в приложении, чтобы работали защита и SOS.", "Сәфәр кире алынды. Барырға һөйләшкән булһаң, яҡлау һәм SOS эшләһен өсөн сәфәрҙе ҡушымтала тамамла.")
            else -> appText("Бронь отменена.", "Бронь кире алынды.")
        }
        else -> appText("Обнови поездки, чтобы увидеть текущий статус.", "Ағымдағы торошто күрер өсөн сәфәрҙәрҙе яңырт.")
    }
}
