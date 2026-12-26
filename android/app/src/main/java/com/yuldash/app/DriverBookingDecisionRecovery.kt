package com.yuldash.app

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.material3.Scaffold
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.BOOKING_BAGGAGE_UNAVAILABLE
import com.yuldash.app.data.CommandIntent
import com.yuldash.app.data.BookingDecisionApi
import com.yuldash.app.data.BookingDecisionAction
import com.yuldash.app.data.BookingDecisionFailure
import com.yuldash.app.data.BookingDecisionOutcome
import com.yuldash.app.data.BookingDecision
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.Outbox
import com.yuldash.app.data.OutboxAction
import kotlinx.coroutines.async
import kotlinx.coroutines.launch

/** Один запрос посадки, исправления или неявки на бронь, даже если строку прокрутили за экран. */
internal class DriverCabinetBoardingActions {
    private var pending by mutableStateOf(emptySet<Int>())

    fun isPending(bookingId: Int): Boolean = bookingId in pending

    fun start(bookingId: Int): Boolean {
        if (isPending(bookingId)) return false
        pending = pending + bookingId
        return true
    }

    fun finish(bookingId: Int) {
        pending = pending - bookingId
    }

    suspend fun markNoShow(
        bookingId: Int,
        generation: Long,
        blocked: () -> Boolean,
        send: (suspend (Int) -> Result<BookingDecisionOutcome>)?,
    ): Result<BookingDecisionOutcome> {
        if (blocked() || !start(bookingId)) return Result.failure(BookingDecisionFailure(CommandIntent.Problem.Superseded))
        try {
            return send?.invoke(bookingId)
                ?: BookingDecisionApi.decide(generation, bookingId, BookingDecisionAction.NoShow).onSuccess {
                    if (it.noShow && ApiClient.isCurrentSession(generation)) DriverGpsActions.closed(bookingId)
                }
        } finally {
            finish(bookingId)
        }
    }
}

internal data class DriverDecisionUi(
    val blocked: (Int) -> Boolean,
    val confirm: (Int) -> Unit,
    val confirmAssisted: (Int) -> Unit,
    val confirmChildRestraint: (Int, com.yuldash.app.data.ChildRestraintConfirmation) -> Unit,
    val confirmBaggage: (Int, String) -> Unit,
    val decline: (Int) -> Unit,
    val noShow: suspend (Int) -> Result<BookingDecisionOutcome>,
    val driverStatus: suspend (Int, BookingDecisionAction) -> Result<BookingDecisionOutcome>,
    val hasPending: Boolean,
    val recovery: (@Composable () -> Unit)?,
)

@Composable
internal fun rememberDriverDecisionRecovery(
    generation: Long,
    onlyBookingId: Int? = null,
    onRecovered: suspend (Int, BookingDecisionOutcome) -> Unit = { _, _ -> },
    onResult: () -> Unit,
): DriverDecisionUi {
    val scope = rememberCoroutineScope()
    val currentBooking by rememberUpdatedState(onlyBookingId)
    val context = LocalContext.current.applicationContext
    val outboxRevision = Outbox.version.value
    val applyRecovered by rememberUpdatedState(onRecovered)
    val language = LocalAppLanguage.current
    var pending by remember(generation, onlyBookingId) { mutableStateOf<List<BookingDecision>>(emptyList()) }
    var legacy by remember(generation, onlyBookingId) { mutableStateOf<List<OutboxAction>>(emptyList()) }
    var legacyUnconfirmed by remember(generation, onlyBookingId) { mutableStateOf(false) }
    var busy by remember(generation, onlyBookingId) { mutableStateOf(false) }
    var loadFailed by remember(generation, onlyBookingId) { mutableStateOf(false) }
    var loaded by remember(generation, onlyBookingId) { mutableStateOf(false) }
    var reload by remember(generation, onlyBookingId) { mutableIntStateOf(0) }
    var outcome by remember(generation, onlyBookingId) { mutableStateOf<BookingDecisionOutcome?>(null) }
    var failure by remember(generation, onlyBookingId) { mutableStateOf<Throwable?>(null) }
    var replyLanguage by remember(generation, onlyBookingId) { mutableStateOf(language) }

    fun isCurrent() = ApiClient.isCurrentSession(generation) && currentBooking == onlyBookingId

    suspend fun refresh() {
        val saved = BookingDecisionApi.pending(generation)
        if (!isCurrent()) return
        val old = Outbox.pendingLegacyDriverStages(context, generation)
        if (!isCurrent()) return
        val decisions = saved.getOrNull()
        val oldStages = old.getOrNull()
        if (decisions == null || oldStages == null) {
            loadFailed = true
            return
        }
        pending = decisions.filter { onlyBookingId == null || it.bookingId == onlyBookingId }
        legacy = oldStages.filter { onlyBookingId == null || it.bookingId == onlyBookingId }
        loaded = true
        loadFailed = false
    }

    LaunchedEffect(generation, onlyBookingId, reload, outboxRevision) { refresh() }

    suspend fun run(
        id: Int,
        action: BookingDecisionAction,
        recovering: Boolean = false,
        request: suspend () -> Result<BookingDecisionOutcome>,
    ): Result<BookingDecisionOutcome> {
        val stale = BookingDecisionFailure(CommandIntent.Problem.Superseded)
        if (busy || !isCurrent() || (onlyBookingId != null && id != onlyBookingId)) return Result.failure(stale)
        busy = true
        outcome = null
        failure = null
        replyLanguage = language
        val ticket = OfflineTripSnapshots.ticket()?.takeIf { it.owner.generation == generation }
        try {
            val result = request()
            if (!isCurrent()) return Result.failure(stale)
            result.onSuccess {
                val status = it.bookingStatus
                if (action != BookingDecisionAction.NoShow && action.driverStatus == null && (status == "done" || status == "cancelled")) {
                    OfflineTripSnapshots.terminal(ticket, id, status)
                }
                if (!isCurrent()) return Result.failure(stale)
                if (it.noShow || it.childRestraintRefusal || it.appliedDriverStatus == "done") DriverGpsActions.closed(id)
                outcome = it
                if (it.state != CommandIntent.State.Unknown) onResult()
                if (recovering && it.state == CommandIntent.State.Applied) applyRecovered(id, it)
            }.onFailure {
                failure = it
                if ((it as? BookingDecisionFailure)?.problem == CommandIntent.Problem.Changed) onResult()
            }
            refresh()
            return result
        } finally {
            busy = false
        }
    }

    fun launch(id: Int, action: BookingDecisionAction, recovering: Boolean = false, request: suspend () -> Result<BookingDecisionOutcome>) {
        scope.launch { run(id, action, recovering, request) }
    }

    fun reviewOld(action: OutboxAction, close: Boolean) {
        if (busy || !isCurrent()) return
        busy = true
        legacyUnconfirmed = false
        outcome = null
        failure = null
        scope.launch {
            try {
                val checked = Outbox.reviewLegacyDriverStage(context, generation, action, close)
                if (!isCurrent()) return@launch
                checked.onSuccess { legacyUnconfirmed = !it; if (it) onResult() }.onFailure { failure = it }
                refresh()
            } finally {
                busy = false
            }
        }
    }

    val recovery: (@Composable () -> Unit)? = if (pending.isNotEmpty() || legacy.isNotEmpty() || outcome != null || failure != null || loadFailed) {
        {
            Column {
                if (loadFailed) {
                    Text(appText("Не удалось открыть сохранённые решения.", "Һаҡланған ҡарарҙарҙы асып булманы."), style = CanonCaption)
                    TextButton(onClick = { reload++ }, enabled = !busy) {
                        Text(appText("Повторить проверку", "Тикшереүҙе ҡабатлау"))
                    }
                }
                pending.forEach { decision ->
                    val label = when (decision.action) {
                        BookingDecisionAction.Confirm, BookingDecisionAction.ConfirmAssisted -> appText("Подтверждение брони", "Бронды раҫлау")
                        BookingDecisionAction.ConfirmChildRestraint -> appText("Подтверждение кресел и бустеров", "Ултырғыстарҙы һәм бустерҙарҙы раҫлау")
                        BookingDecisionAction.ConfirmBaggage -> appText("Подтверждение багажа и брони", "Багажды һәм бронды раҫлау")
                        BookingDecisionAction.NoShow -> appText("Отметка о неявке", "Килмәү билдәһе")
                        BookingDecisionAction.ChildRestraintRefusal -> childRestraintIncidentLabel()
                        BookingDecisionAction.Boarded -> appText("Отметка о посадке", "Ултырыу билдәһе")
                        BookingDecisionAction.DriverDone -> appText("Отметка о завершении", "Тамамлау билдәһе")
                        else -> appText("Отклонение брони", "Бронды кире ҡағыу")
                    }
                    Text("$label №${decision.bookingId}", style = CanonBodyStrong)
                    TextButton(enabled = !busy, onClick = { launch(decision.bookingId, decision.action, recovering = true) {
                        BookingDecisionApi.check(generation, decision, close = false)
                    } }) { Text(appText("Проверить запрос", "Һорауҙы тикшереү")) }
                    TextButton(enabled = !busy, onClick = { launch(decision.bookingId, decision.action, recovering = true) {
                        BookingDecisionApi.repeat(generation, decision)
                    } }) { Text(appText("Повторить тот же запрос", "Шул уҡ һорауҙы ҡабатлау")) }
                    TextButton(enabled = !busy, onClick = { launch(decision.bookingId, decision.action, recovering = true) {
                        BookingDecisionApi.check(generation, decision, close = true)
                    } }) { Text(appText("Закрыть запрос", "Һорауҙы ябыу")) }
                }
                legacy.forEach { action ->
                    val label = if (action.payload == "boarded") appText("Прежняя отметка о посадке", "Элекке ултырыу билдәһе")
                        else appText("Прежняя отметка о завершении", "Элекке тамамлау билдәһе")
                    Text("$label №${action.bookingId}", style = CanonBodyStrong)
                    TextButton(enabled = !busy, onClick = { reviewOld(action, close = false) }) {
                        Text(appText("Проверить статус", "Торошон тикшереү"))
                    }
                    TextButton(enabled = !busy, onClick = { reviewOld(action, close = true) }) {
                        Text(appText("Закрыть запись на телефоне", "Телефондағы яҙманы ябыу"))
                    }
                }
                if (legacyUnconfirmed && legacy.isNotEmpty()) {
                    Text(appText("Сервер пока не подтвердил прежнюю отметку.", "Сервер элекке билдәне әлегә раҫламаны."), style = CanonCaption)
                }
                val useServerText = LocalAppLanguage.current == replyLanguage
                outcome?.let { Text(driverDecisionMessage(it, useServerText), style = CanonCaption) }
                failure?.let { Text(driverDecisionError(it, useServerText), style = CanonCaption) }
            }
        }
    } else null
    val blocked: (Int) -> Boolean = { id ->
        !loaded || loadFailed || busy || pending.any { it.bookingId == id } || legacy.any { it.bookingId == id }
    }
    val performStage: suspend (Int, BookingDecisionAction) -> Result<BookingDecisionOutcome> = { id, action ->
        if (blocked(id)) Result.failure(BookingDecisionFailure(CommandIntent.Problem.Superseded))
        else scope.async { run(id, action) { BookingDecisionApi.decide(generation, id, action) } }.await()
    }
    return DriverDecisionUi(
        blocked = blocked,
        confirm = { id -> launch(id, BookingDecisionAction.Confirm) { BookingDecisionApi.decide(generation, id, BookingDecisionAction.Confirm) } },
        confirmAssisted = { id -> launch(id, BookingDecisionAction.ConfirmAssisted) {
            BookingDecisionApi.decide(generation, id, BookingDecisionAction.ConfirmAssisted)
        } },
        confirmChildRestraint = { id, confirmation -> launch(id, BookingDecisionAction.ConfirmChildRestraint) {
            BookingDecisionApi.decide(generation, id, BookingDecisionAction.ConfirmChildRestraint, childRestraint = confirmation)
        } },
        confirmBaggage = { id, version -> launch(id, BookingDecisionAction.ConfirmBaggage) {
            BookingDecisionApi.decide(generation, id, BookingDecisionAction.ConfirmBaggage, baggageVersion = version)
        } },
        decline = { id -> launch(id, BookingDecisionAction.Decline) { BookingDecisionApi.decide(generation, id, BookingDecisionAction.Decline) } },
        noShow = { id -> performStage(id, BookingDecisionAction.NoShow) },
        driverStatus = performStage,
        hasPending = pending.isNotEmpty() || legacy.isNotEmpty(),
        recovery = recovery,
    )
}

@Composable
internal fun RevealPendingDriverDecision(listState: LazyListState, bookingId: Int?, show: Boolean) {
    LaunchedEffect(listState, bookingId, show) {
        if (show) {
            listState.requestScrollToItem(0)
        }
    }
}

@Composable
internal fun DriverTripRecoveryScreen(decisions: DriverDecisionUi, onBack: () -> Unit) {
    Scaffold(topBar = { ScreenTopBar(appText("Проверить действие", "Ғәмәлде тикшереү"), onBack) }) { padding ->
        Column(Modifier.padding(padding).padding(horizontal = CanonSpace.lg)) {
            decisions.recovery?.invoke()
        }
    }
}

internal fun driverStatusAction(status: String): BookingDecisionAction? = when (status) {
    "boarded" -> BookingDecisionAction.Boarded
    "done" -> BookingDecisionAction.DriverDone
    else -> null
}

internal suspend fun DriverDecisionUi.sendDriverStatus(id: Int, action: BookingDecisionAction): Result<BookingDecisionOutcome> =
    driverStatus(id, action).mapCatching { result ->
        result.driverStatusRefusal?.let { throw it }
        val expected = if (action == BookingDecisionAction.Boarded) "onboard" else "done"
        if (result.appliedDriverStatus != action.driverStatus || result.bookingStatus != expected) {
            val problem = if (result.state == CommandIntent.State.Unknown) CommandIntent.Problem.Unknown else CommandIntent.Problem.Changed
            throw BookingDecisionFailure(problem)
        }
        result
    }

@Composable
private fun driverDecisionMessage(result: BookingDecisionOutcome, useServerText: Boolean): String = when (result.state) {
    CommandIntent.State.Unknown -> appText("Решение пока неизвестно. Его можно повторить или закрыть.", "Ҡарар әлегә билдәһеҙ. Уны ҡабатларға йәки ябырға мөмкин.")
    CommandIntent.State.Closed -> appText("Запрос закрыт. Можно ответить заново.", "Һорау ябылды. Яңынан яуап бирергә мөмкин.")
    CommandIntent.State.Rejected -> childRestraintRejectionText(result.rejectionCode)
        ?: result.rejectionMessage?.takeIf { useServerText }
        ?: appText("Сервер отклонил действие. Проверь статус брони.", "Сервер ғәмәлде кире ҡаҡты. Бронь торошон тикшер.")
    CommandIntent.State.Applied -> when (result.bookingStatus) {
        "confirmed" -> if (result.appliedDriverStatus == "boarded") appText("Посадка исправлена.", "Ултырыу төҙәтелде.")
            else appText("Бронь подтверждена.", "Бронь раҫланды.")
        "cancelled" -> when {
            result.childRestraintRefusal -> appText("Посадка отменена. Разбор открыт", "Ултыртыу кире алынды. Тикшереү асылды")
            result.noShow -> appText("Отмечена неявка. Место вернулось в поездку.", "Килмәгәнлек билдәләнде. Урын сәфәргә ҡайтты.")
            result.declined -> appText("Бронь отклонена.", "Бронь кире ҡағылды.")
            else -> appText("Бронь отменена.", "Бронь кире алынды.")
        }
        "onboard" -> appText("Пассажир уже в пути.", "Юлаусы инде юлда.")
        "done" -> appText("Поездка уже завершена.", "Сәфәр инде тамамланған.")
        "pending" -> appText("Бронь ждёт ответа.", "Бронь яуап көтә.")
        else -> appText("Бронь больше недоступна.", "Бронь бүтән асыҡ түгел.")
    }
}

@Composable
private fun driverDecisionError(error: Throwable, useServerText: Boolean): String {
    val failure = error as? BookingDecisionFailure
    if (failure?.rejectionCode == BOOKING_BAGGAGE_UNAVAILABLE) {
        return appText("Не удалось проверить доступность доплаты. Попробуй ещё раз.",
            "Өҫтәмә хаҡ мөмкинме — тикшереп булманы. Тағы ҡабатла.")
    }
    return when (failure?.problem) {
        CommandIntent.Problem.Changed -> appText("Статус брони изменился. Проверь список.", "Бронь торошо үҙгәрҙе. Исемлекте тикшер.")
        CommandIntent.Problem.Expired -> appText("Срок повтора истёк. Проверь или закрой запрос.", "Ҡабатлау ваҡыты үтте. Һорауҙы тикшер йәки яп.")
        CommandIntent.Problem.Unknown -> appText("Ответ потерялся. Проверь решение.", "Яуап юғалды. Ҡарарҙы тикшер.")
        else -> {
            val fallback = appText("Не удалось проверить решение. Попробуй ещё раз.", "Ҡарарҙы тикшереп булманы. Тағы ҡабатла.")
            if (useServerText) serverSaid(error, fallback) else fallback
        }
    }
}
