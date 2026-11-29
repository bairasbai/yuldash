package com.yuldash.app

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.CommandIntent
import com.yuldash.app.data.BookingDecisionApi
import com.yuldash.app.data.BookingDecisionAction
import com.yuldash.app.data.BookingDecisionFailure
import com.yuldash.app.data.BookingDecisionOutcome
import com.yuldash.app.data.BookingDecision
import com.yuldash.app.data.OfflineTripSnapshots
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
    val decline: (Int) -> Unit,
    val noShow: suspend (Int) -> Result<BookingDecisionOutcome>,
    val recovery: (@Composable () -> Unit)?,
)

@Composable
internal fun rememberDriverDecisionRecovery(generation: Long, onResult: () -> Unit): DriverDecisionUi {
    val scope = rememberCoroutineScope()
    val language = LocalAppLanguage.current
    var pending by remember(generation) { mutableStateOf<List<BookingDecision>>(emptyList()) }
    var busy by remember(generation) { mutableStateOf(false) }
    var loadFailed by remember(generation) { mutableStateOf(false) }
    var loaded by remember(generation) { mutableStateOf(false) }
    var reload by remember(generation) { mutableIntStateOf(0) }
    var outcome by remember(generation) { mutableStateOf<BookingDecisionOutcome?>(null) }
    var failure by remember(generation) { mutableStateOf<Throwable?>(null) }
    var replyLanguage by remember(generation) { mutableStateOf(language) }

    suspend fun refresh() {
        val saved = BookingDecisionApi.pending(generation)
        if (!ApiClient.isCurrentSession(generation)) return
        saved.onSuccess { pending = it; loaded = true; loadFailed = false }.onFailure { loadFailed = true }
    }

    LaunchedEffect(generation, reload) { refresh() }

    suspend fun run(
        id: Int,
        action: BookingDecisionAction,
        request: suspend () -> Result<BookingDecisionOutcome>,
    ): Result<BookingDecisionOutcome> {
        val stale = BookingDecisionFailure(CommandIntent.Problem.Superseded)
        if (busy || !ApiClient.isCurrentSession(generation)) return Result.failure(stale)
        busy = true
        outcome = null
        failure = null
        replyLanguage = language
        val ticket = OfflineTripSnapshots.ticket()?.takeIf { it.owner.generation == generation }
        try {
            val result = request()
            if (!ApiClient.isCurrentSession(generation)) return Result.failure(stale)
            result.onSuccess {
                val status = it.bookingStatus
                if (action != BookingDecisionAction.NoShow && (status == "done" || status == "cancelled")) {
                    OfflineTripSnapshots.terminal(ticket, id, status)
                }
                if (!ApiClient.isCurrentSession(generation)) return Result.failure(stale)
                if (it.noShow) DriverGpsActions.closed(id)
                outcome = it
                if (it.state != CommandIntent.State.Unknown) onResult()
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

    fun launch(id: Int, action: BookingDecisionAction, request: suspend () -> Result<BookingDecisionOutcome>) {
        scope.launch { run(id, action, request = request) }
    }

    val recovery: (@Composable () -> Unit)? = if (pending.isNotEmpty() || outcome != null || failure != null || loadFailed) {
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
                        BookingDecisionAction.Confirm -> appText("Подтверждение брони", "Бронды раҫлау")
                        BookingDecisionAction.NoShow -> appText("Отметка о неявке", "Килмәү билдәһе")
                        else -> appText("Отклонение брони", "Бронды кире ҡағыу")
                    }
                    Text("$label №${decision.bookingId}", style = CanonBodyStrong)
                    TextButton(enabled = !busy, onClick = { launch(decision.bookingId, decision.action) {
                        BookingDecisionApi.check(generation, decision, close = false)
                    } }) { Text(appText("Проверить запрос", "Һорауҙы тикшереү")) }
                    TextButton(enabled = !busy, onClick = { launch(decision.bookingId, decision.action) {
                        BookingDecisionApi.repeat(generation, decision)
                    } }) { Text(appText("Повторить тот же запрос", "Шул уҡ һорауҙы ҡабатлау")) }
                    TextButton(enabled = !busy, onClick = { launch(decision.bookingId, decision.action) {
                        BookingDecisionApi.check(generation, decision, close = true)
                    } }) { Text(appText("Закрыть запрос", "Һорауҙы ябыу")) }
                }
                val useServerText = LocalAppLanguage.current == replyLanguage
                outcome?.let { Text(driverDecisionMessage(it, useServerText), style = CanonCaption) }
                failure?.let { Text(driverDecisionError(it, useServerText), style = CanonCaption) }
            }
        }
    } else null
    val blocked: (Int) -> Boolean = { id -> !loaded || loadFailed || busy || pending.any { it.bookingId == id } }
    return DriverDecisionUi(
        blocked = blocked,
        confirm = { id -> launch(id, BookingDecisionAction.Confirm) { BookingDecisionApi.decide(generation, id, BookingDecisionAction.Confirm) } },
        decline = { id -> launch(id, BookingDecisionAction.Decline) { BookingDecisionApi.decide(generation, id, BookingDecisionAction.Decline) } },
        noShow = { id ->
            if (blocked(id)) Result.failure(BookingDecisionFailure(CommandIntent.Problem.Superseded))
            else scope.async {
                run(id, BookingDecisionAction.NoShow) {
                    BookingDecisionApi.decide(generation, id, BookingDecisionAction.NoShow)
                }
            }.await()
        },
        recovery = recovery,
    )
}

@Composable
private fun driverDecisionMessage(result: BookingDecisionOutcome, useServerText: Boolean): String = when (result.state) {
    CommandIntent.State.Unknown -> appText("Решение пока неизвестно. Его можно повторить или закрыть.", "Ҡарар әлегә билдәһеҙ. Уны ҡабатларға йәки ябырға мөмкин.")
    CommandIntent.State.Closed -> appText("Запрос закрыт. Можно ответить заново.", "Һорау ябылды. Яңынан яуап бирергә мөмкин.")
    CommandIntent.State.Rejected -> result.rejectionMessage?.takeIf { useServerText }
        ?: appText("Сервер отклонил действие. Проверь статус брони.", "Сервер ғәмәлде кире ҡаҡты. Бронь торошон тикшер.")
    CommandIntent.State.Applied -> when (result.bookingStatus) {
        "confirmed" -> appText("Бронь подтверждена.", "Бронь раҫланды.")
        "cancelled" -> when {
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
