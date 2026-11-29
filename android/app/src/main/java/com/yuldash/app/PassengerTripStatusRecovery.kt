package com.yuldash.app

import android.content.Context
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.CommandIntent
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.Outbox
import com.yuldash.app.data.OutboxAction
import com.yuldash.app.data.PassengerTripStage
import com.yuldash.app.data.PassengerTripStatusApi
import com.yuldash.app.data.PassengerTripStatusOutcome
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private enum class PassengerStatusNote {
    Expired, Unconfirmed, Unseen, Applied, Gone, Rejected, Closed, LegacyForgotten, LegacyConfirmed, LegacyUnconfirmed,
}

private class PassengerTripStatusRecovery(
    private val context: Context,
    private val bookingId: Int,
    private val generation: Long,
    private val scope: CoroutineScope,
    private val current: () -> Boolean,
    private val canSubmit: () -> Boolean,
    private val arrivalReported: () -> Unit,
    private val changed: (String) -> Unit,
) {
    var busy by mutableStateOf(false)
        private set
    var loaded by mutableStateOf(false)
        private set
    var failed by mutableStateOf(false)
        private set
    var pending by mutableStateOf<CommandIntent.Slot?>(null)
        private set
    var legacy by mutableStateOf(emptyList<OutboxAction>())
        private set
    var note by mutableStateOf<PassengerStatusNote?>(null)
        private set
    var refusal by mutableStateOf<ApiException?>(null)
        private set

    private suspend fun read() {
        val slot = PassengerTripStatusApi.saved(bookingId, generation).getOrThrow()
        val rows = withContext(Dispatchers.IO) { Outbox.legacyPassengerStatuses(context, bookingId, generation) }
        if (!current()) return
        pending = slot?.takeIf { it.state == CommandIntent.State.Unknown }
        if (slot?.state == CommandIntent.State.Applied && PassengerTripStatusApi.stage(slot) == PassengerTripStage.Arrived) {
            arrivalReported()
        }
        legacy = rows
        loaded = true
        failed = false
    }

    suspend fun reload() {
        if (!current()) return
        try { read() } catch (cancel: kotlinx.coroutines.CancellationException) { throw cancel }
        catch (_: Exception) { if (current()) failed = true }
    }

    private fun run(action: suspend () -> Unit) {
        if (busy || !current()) return
        busy = true
        scope.launch {
            try {
                action()
            } catch (cancel: kotlinx.coroutines.CancellationException) {
                throw cancel
            } catch (error: Exception) {
                if (current()) note = if ((error as? CommandIntent.Failure)?.problem == CommandIntent.Problem.Expired) {
                    PassengerStatusNote.Expired
                } else {
                    PassengerStatusNote.Unconfirmed
                }
            } finally {
                if (current()) {
                    try { reload() } finally { busy = false }
                }
            }
        }
    }

    fun retryLoad() = run { }

    fun submit(stage: PassengerTripStage) {
        if (!canSubmit() || !loaded || failed || pending != null || legacy.isNotEmpty()) return
        run { accept(PassengerTripStatusApi.submit(bookingId, stage, generation).getOrThrow()) }
    }

    fun inspect(slot: CommandIntent.Slot, close: Boolean) =
        run { accept(PassengerTripStatusApi.check(slot, generation, close).getOrThrow()) }

    fun repeat(slot: CommandIntent.Slot) =
        run { accept(PassengerTripStatusApi.repeat(slot, generation).getOrThrow()) }

    private fun accept(result: PassengerTripStatusOutcome) {
        if (!current()) return
        refusal = result.refusal
        note = when (result.state) {
            CommandIntent.State.Unknown -> PassengerStatusNote.Unseen
            CommandIntent.State.Applied -> if (result.gone) PassengerStatusNote.Gone else PassengerStatusNote.Applied
            CommandIntent.State.Rejected -> PassengerStatusNote.Rejected
            CommandIntent.State.Closed -> PassengerStatusNote.Closed
        }
        result.bookingStatus?.let(changed)
    }

    fun reviewLegacy(forget: Boolean) = run {
        val rows = withContext(Dispatchers.IO) { Outbox.legacyPassengerStatuses(context, bookingId, generation) }
        val observed = if (forget) null else PassengerTripStatusApi
            .observeLegacy(bookingId, generation, rows.any { it.payload == "arrived" }).getOrThrow()
        if (current()) {
            val confirmed = rows.filter {
                forget || (it.payload == "done" && observed?.bookingStatus == "done") ||
                    (it.payload == "arrived" && observed?.arrivalReported == true)
            }
            withContext(Dispatchers.IO) {
                confirmed.forEach { check(Outbox.acknowledge(context, it, generation)) }
            }
            if (current()) {
                note = when {
                    forget -> PassengerStatusNote.LegacyForgotten
                    confirmed.size == rows.size -> PassengerStatusNote.LegacyConfirmed
                    else -> PassengerStatusNote.LegacyUnconfirmed
                }
                if (observed?.arrivalReported == true) arrivalReported()
                observed?.bookingStatus?.let(changed)
            }
        }
    }
}

@Composable
private fun passengerStatusNote(note: PassengerStatusNote, refusal: ApiException?): String = when (note) {
    PassengerStatusNote.Expired -> appText("Срок повтора прошёл. Можно проверить результат.", "Ҡабатлау ваҡыты үтте. Һөҙөмтәне тикшереп була.")
    PassengerStatusNote.Unconfirmed -> appText("Не удалось подтвердить результат.", "Һөҙөмтәне раҫлап булманы.")
    PassengerStatusNote.Unseen -> appText("Сервер пока не подтвердил отметку.", "Сервер билдәне әлегә раҫламаны.")
    PassengerStatusNote.Applied -> appText("Отметка сохранена.", "Билдә һаҡланды.")
    PassengerStatusNote.Gone -> appText("Отметка принята. Данные поездки уже недоступны.", "Билдә ҡабул ителде. Сәфәр мәғлүмәттәре хәҙер юҡ.")
    PassengerStatusNote.Rejected -> refusal?.let(::serverText) ?: appText("Сервер отклонил отметку.", "Сервер билдәне кире ҡаҡты.")
    PassengerStatusNote.Closed -> appText("Запрос закрыт.", "Һорау ябылды.")
    PassengerStatusNote.LegacyForgotten -> appText("Старая запись снята с очереди.", "Элекке яҙма сираттан алынды.")
    PassengerStatusNote.LegacyConfirmed -> appText("Статус поездки проверен.", "Сәфәр торошо тикшерелде.")
    PassengerStatusNote.LegacyUnconfirmed -> appText("Старый результат пока не подтверждён.", "Элекке һөҙөмтә әлегә раҫланмаған.")
}

@Composable
internal fun CancelledPassengerStatusRecoveryCard(bookingId: Int, generation: Long, isCurrentParent: () -> Boolean) {
    val revision by OfflineTripSnapshots.version.collectAsState()
    PassengerTripStatusRecoveryCard(bookingId, generation, "cancelled", false, isCurrent = {
        revision.let { OfflineTripSnapshots.terminal(bookingId) }?.let {
            it.owner.generation == generation && it.role == "passenger" && it.status == "cancelled" && isCurrentParent()
        } == true
    })
}

@Composable
internal fun PassengerTripStatusRecoveryCard(
    bookingId: Int, generation: Long, bookingStatus: String, forAnother: Boolean,
    isCurrent: () -> Boolean, canSubmit: () -> Boolean = { false }, onArrivalReported: () -> Unit = {},
    onChanged: (String) -> Unit = {},
) {
    val scope = rememberCoroutineScope()
    val context = LocalContext.current.applicationContext
    val current by rememberUpdatedState(isCurrent)
    val changed by rememberUpdatedState(onChanged)
    val allowsSubmit by rememberUpdatedState(canSubmit)
    val arrivalReported by rememberUpdatedState(onArrivalReported)
    val state = remember(bookingId, generation) {
        PassengerTripStatusRecovery(context, bookingId, generation, scope, { current() }, { allowsSubmit() },
            { arrivalReported() }) { changed(it) }
    }
    LaunchedEffect(state) { state.reload() }
    val pending = state.pending
    val canMark = bookingStatus == "onboard" && canSubmit() && state.loaded && !state.failed && pending == null && state.legacy.isEmpty()
    val loading = bookingStatus == "onboard" && !state.loaded && !state.failed
    if (!isCurrent() || (!canMark && !loading && pending == null && state.legacy.isEmpty() && !state.failed && state.note == null)) return
    Surface(shape = CanonCardShape, color = CanonSurface, modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Text(appText("Отметки поездки", "Сәфәр билдәләре"), style = CanonTitle, color = CanonText)
            if (loading || state.busy) LinearProgressIndicator(Modifier.fillMaxWidth(), color = CanonGreen2)
            if (state.failed) {
                Text(appText("Не удалось прочитать сохранённые отметки.", "Һаҡланған билдәләрҙе уҡып булманы."), style = CanonBody, color = CanonText)
                AppButton(appText("Повторить проверку", "Тикшереүҙе ҡабатлау"), state::retryLoad,
                    enabled = !state.busy, style = AppButtonStyle.Secondary)
            }
            if (canMark) {
                val arrival = if (forAnother) appText("Пассажир доехал", "Юлсы барып етте") else appText("Доехал", "Барып еттем")
                AppButton(arrival, { state.submit(PassengerTripStage.Arrived) }, enabled = !state.busy, style = AppButtonStyle.Secondary)
                AppButton(appText("Поездка завершена", "Сәфәр тамамланды"), { state.submit(PassengerTripStage.Done) }, enabled = !state.busy)
            }
            if (pending != null) {
                val action = if (PassengerTripStatusApi.stage(pending) == PassengerTripStage.Arrived)
                    appText("Отметка о прибытии", "Барып етеү билдәһе") else appText("Отметка о завершении", "Тамамлау билдәһе")
                Text(action, style = CanonBody, color = CanonText)
                AppButton(appText("Проверить результат", "Һөҙөмтәне тикшереү"), { state.inspect(pending, close = false) },
                    enabled = !state.busy, style = AppButtonStyle.Secondary)
                if (CommandIntent.canRetry(pending)) {
                    AppButton(appText("Повторить отправку", "Ебәреүҙе ҡабатлау"), { state.repeat(pending) },
                        enabled = !state.busy, style = AppButtonStyle.Secondary)
                }
                AppButton(appText("Закрыть запрос", "Һорауҙы ябыу"), { state.inspect(pending, close = true) },
                    enabled = !state.busy, style = AppButtonStyle.Secondary)
            }
            if (state.legacy.isNotEmpty()) {
                Text(appText("Есть отметка из прежней версии. Она могла сохраниться.", "Элекке версиянан билдә бар. Ул һаҡланған булыуы мөмкин."),
                    style = CanonBody, color = CanonText)
                AppButton(appText("Проверить старую отметку", "Элекке билдәне тикшереү"), { state.reviewLegacy(forget = false) },
                    enabled = !state.busy, style = AppButtonStyle.Secondary)
                AppButton(appText("Снять с очереди", "Сираттан алыу"), { state.reviewLegacy(forget = true) },
                    enabled = !state.busy, style = AppButtonStyle.Secondary)
            }
            state.note?.let { Text(passengerStatusNote(it, state.refusal), style = CanonBody, color = CanonText) }
        }
    }
}
