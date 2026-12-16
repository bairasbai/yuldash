package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.DriverRefusalApi
import com.yuldash.app.data.DriverRefusalCommand
import com.yuldash.app.data.DriverRefusalDecision
import com.yuldash.app.data.DriverRefusalReceipt
import com.yuldash.app.data.DriverRefusalState
import com.yuldash.app.data.DriverRefusalTarget
import com.yuldash.app.data.FallbackActor
import java.io.IOException
import java.util.UUID
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

private enum class RefusalRecovery { Recorded, Repeat, Changed, Unknown }

private fun Throwable?.isRefusalAccessDenied() = this is ApiException && (status == 401 || status == 403)

private data class RefusalChoice(val target: DriverRefusalTarget, val command: DriverRefusalCommand)

internal class DriverRefusalCard(
    val content: @Composable () -> Unit,
    val keepCancelledScreen: Boolean,
)

@Composable
internal fun rememberDriverRefusalCard(
    bookingId: Int,
    generation: Long,
    actor: FallbackActor,
    authorized: Boolean,
    actionsAllowed: Boolean,
    revision: Int?,
    isCurrent: () -> Boolean,
    canAct: () -> Boolean,
    onOutcome: (DriverRefusalReceipt) -> Unit,
): DriverRefusalCard = key(bookingId, generation, actor) {
    val session by ApiClient.sessionChanges.collectAsState()
    val ownerId = ApiClient.myUserId()
    val scope = rememberCoroutineScope()
    val latestCurrent by rememberUpdatedState(isCurrent)
    val latestCanAct by rememberUpdatedState(canAct)
    val latestAuthorized by rememberUpdatedState(authorized)
    val latestActionsAllowed by rememberUpdatedState(actionsAllowed)
    val latestOutcome by rememberUpdatedState(onOutcome)
    fun current() = latestAuthorized && scope.isActive && ownerId != null && ApiClient.myUserId() == ownerId &&
        session == generation && ApiClient.isCurrentSession(generation) && latestCurrent()
    fun enabled() = current() && latestActionsAllowed && latestCanAct()

    var state by remember(bookingId, generation, ownerId, actor) { mutableStateOf<DriverRefusalState?>(null) }
    var saved by remember(bookingId, generation, ownerId, actor) { mutableStateOf<DriverRefusalCommand?>(null) }
    var savedRead by remember(bookingId, generation, ownerId, actor) { mutableStateOf(false) }
    var receipt by remember(bookingId, generation, ownerId, actor) { mutableStateOf<DriverRefusalReceipt?>(null) }
    var recovery by remember(bookingId, generation, ownerId, actor) { mutableStateOf<RefusalRecovery?>(null) }
    var changedReceipt by remember(bookingId, generation, ownerId, actor) { mutableStateOf<DriverRefusalReceipt?>(null) }
    var busy by remember(bookingId, generation, ownerId, actor) { mutableStateOf(false) }
    var readFailed by remember(bookingId, generation, ownerId, actor) { mutableStateOf(false) }
    var picked by remember(bookingId, generation, ownerId, actor, revision) { mutableStateOf<RefusalChoice?>(null) }

    suspend fun preview(): Result<DriverRefusalState?> {
        val fresh = if (enabled()) DriverRefusalApi.state(bookingId, generation) else Result.success(null)
        if (current()) {
            readFailed = fresh.isFailure && enabled()
            state = fresh.getOrNull().takeIf { enabled() }
            if (picked?.command?.permitted(state) != true) picked = null
        }
        return fresh
    }

    fun observe(exact: DriverRefusalReceipt) {
        receipt = exact
        if (exact.decision != null && changedReceipt != exact) {
            changedReceipt = exact
            latestOutcome(exact)
        }
    }

    suspend fun reconcile(command: DriverRefusalCommand): RefusalRecovery {
        var exact = DriverRefusalApi.receipt(bookingId, command.id, generation)
        val firstReceiptFailure = exact.exceptionOrNull()
        if (!current()) return RefusalRecovery.Unknown
        if (firstReceiptFailure.isRefusalAccessDenied()) {
            receipt = null
            return RefusalRecovery.Changed
        }
        if (exact.isSuccess && exact.getOrNull()?.decision != receipt?.decision) {
            if (command.decision == DriverRefusalDecision.Cancel) recovery = RefusalRecovery.Unknown
            receipt = null
        }
        val fresh = preview()
        if (!current()) return RefusalRecovery.Unknown
        val permitted = enabled() && command.permitted(fresh.getOrNull())
        if (!permitted && exact.isSuccess && (exact.getOrNull() == null ||
                command.decision != null && exact.getOrNull()?.decision == null)) {
            // The original request can commit after the first read.
            exact = DriverRefusalApi.receipt(bookingId, command.id, generation)
            if (!current()) return RefusalRecovery.Unknown
            if (exact.exceptionOrNull().isRefusalAccessDenied()) {
                receipt = null
                return RefusalRecovery.Changed
            }
        }
        val found = exact.getOrNull()
        if (found != null) {
            if (!command.matches(found)) {
                receipt = null
                return RefusalRecovery.Unknown
            }
            if (command.decision == null || found.decision != null) {
                observe(found)
                return if (command.decision == null || command.decision == found.decision) RefusalRecovery.Recorded
                else RefusalRecovery.Changed
            }
        }
        val transientFailure = firstReceiptFailure is IOException ||
            firstReceiptFailure is ApiException && firstReceiptFailure.status in 500..599
        if (transientFailure && command.decision == DriverRefusalDecision.Cancel &&
            receipt?.let { command.matches(it) && it.decision == DriverRefusalDecision.Cancel } == true
        ) {
            return RefusalRecovery.Recorded
        }
        receipt = null
        return when {
            exact.isFailure || fresh.isFailure -> RefusalRecovery.Unknown
            permitted -> RefusalRecovery.Repeat
            fresh.getOrNull() != null -> RefusalRecovery.Changed
            else -> RefusalRecovery.Unknown
        }
    }

    suspend fun refresh() {
        if (!current() || busy) return
        busy = true
        try {
            val previous = DriverRefusalApi.saved(bookingId, actor, generation)
            if (!current()) return
            if (previous.isFailure) {
                state = null
                readFailed = enabled() || saved != null
                savedRead = true
                return
            }
            val command = previous.getOrNull()
            if (command != saved) {
                saved = command
                receipt = null
                recovery = null
            }
            savedRead = true
            if (command == null) preview() else {
                val result = reconcile(command)
                if (current()) recovery = result
            }
        } finally {
            busy = false
        }
    }

    fun submit(command: DriverRefusalCommand, repeat: Boolean) {
        if (!enabled() || busy || command.actor != actor || !command.permitted(state)) return
        val previous = saved
        if (repeat && (previous != command || recovery != RefusalRecovery.Repeat)) return
        if (!repeat && previous != null && recovery !in setOf(RefusalRecovery.Recorded, RefusalRecovery.Changed)) return
        picked = null
        busy = true
        scope.launch {
            try {
                if (repeat) {
                    val result = reconcile(command)
                    if (!current()) return@launch
                    recovery = result
                    if (result != RefusalRecovery.Repeat) return@launch
                } else {
                    val fresh = preview()
                    if (!enabled()) return@launch
                    if (!command.permitted(fresh.getOrNull())) {
                        if (fresh.isSuccess) recovery = RefusalRecovery.Changed
                        return@launch
                    }
                    val write = DriverRefusalApi.replace(bookingId, actor, generation, previous, command)
                    if (!current()) return@launch
                    if (write.isFailure) {
                        state = null
                        readFailed = true
                        return@launch
                    }
                    saved = command
                    receipt = null
                }
                recovery = RefusalRecovery.Unknown
                if (!enabled()) return@launch
                val answer = DriverRefusalApi.send(bookingId, command, generation, ::enabled)
                if (!current()) return@launch
                val exact = answer.getOrNull()
                if (exact == null) {
                    val result = reconcile(command)
                    if (current()) recovery = result
                } else {
                    observe(exact)
                    recovery = RefusalRecovery.Recorded
                    preview()
                }
            } finally {
                busy = false
            }
        }
    }

    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(bookingId, generation, ownerId, actor, revision, authorized, actionsAllowed, lifecycle) {
        if (!authorized) return@LaunchedEffect
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (isActive && current()) {
                refresh()
                delay(PENDING_BOOKING_REFRESH_MS)
            }
        }
    }

    val content: @Composable () -> Unit = {
        if (authorized && current()) {
            val pending = state?.pending.takeIf { actionsAllowed }
            val targets = state?.targets.orEmpty().filter { actionsAllowed && actor == FallbackActor.Driver }
            val canShowChoice = enabled() && (saved == null || recovery in setOf(RefusalRecovery.Recorded, RefusalRecovery.Changed))
            val ready = canShowChoice && !busy
            val repeat = saved?.takeIf { recovery == RefusalRecovery.Repeat && enabled() && it.permitted(state) }
            val selected = picked?.takeIf { canShowChoice && it.command.permitted(state) }
            if (selected != null) {
                DriverRefusalConfirmation(selected, confirmEnabled = !busy, onDismiss = { picked = null }) {
                    submit(selected.command, repeat = false)
                }
            }
            val visible = pending != null || targets.isNotEmpty() || saved != null || readFailed || busy && enabled() ||
                actionsAllowed && recovery == RefusalRecovery.Changed
            Box(Modifier.tripAuthorityDraw(::current)) {
                AnimatedVisibility(visible) {
                    if (!visible) return@AnimatedVisibility
                    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
                        val status = Modifier.semantics { liveRegion = LiveRegionMode.Polite }
                        val exact = receipt
                        when {
                            busy -> Text(appText("Проверяем отказ от заезда…", "Өҫтәмә инеүҙән баш тартыуҙы тикшерәбеҙ…"),
                                modifier = status, style = CanonCaption, color = CanonMuted)
                            recovery == RefusalRecovery.Unknown || repeat != null || readFailed ->
                                Text(appText("Не получилось проверить действие", "Ғәмәлде тикшереп булманы"),
                                    modifier = status, style = CanonCaption, color = CanonText)
                            recovery == RefusalRecovery.Changed && exact == null ->
                                Text(appText("Условия изменились", "Шарттар үҙгәрҙе"), modifier = status,
                                    style = CanonCaption, color = CanonText)
                        }
                        if (exact?.decision != null) DriverRefusalReceiptText(exact)
                        if (readFailed || recovery == RefusalRecovery.Unknown || repeat != null) {
                            AppButton(appText("Проверить ещё раз", "Тағы бер тикшерергә"),
                                { scope.launch { refresh() } }, enabled = !busy, style = AppButtonStyle.Secondary)
                        }
                        if (repeat != null) {
                            AppButton(appText("Повторить это действие", "Ошо ғәмәлде ҡабатларға"),
                                { submit(repeat, repeat = true) }, enabled = !busy, style = AppButtonStyle.Secondary)
                        }
                        if (pending != null) {
                            Text(if (actor == FallbackActor.Driver) appText("Ждём ответа пассажира", "Юлсының яуабын көтәбеҙ")
                            else appText("Водитель отказался от согласованного заезда", "Йөрөтөүсе килешелгән өҫтәмә инеүҙән баш тартты"),
                                style = CanonBodyStrong, color = CanonText)
                            Text(detourOwnerKindText(pending.target.kind), style = CanonCaption, color = CanonText)
                            if (actor == FallbackActor.Passenger && state?.canChoose == true) {
                                if (DriverRefusalDecision.Junction in pending.choices) {
                                    DriverRefusalJunctionTerms(pending.target)
                                    AppButton(refusalLabel(DriverRefusalDecision.Junction), {
                                        picked = RefusalChoice(pending.target, pending.answer(DriverRefusalDecision.Junction))
                                    }, enabled = ready)
                                }
                                if (DriverRefusalDecision.Cancel in pending.choices) {
                                    AppButton(refusalLabel(DriverRefusalDecision.Cancel), {
                                        picked = RefusalChoice(pending.target, pending.answer(DriverRefusalDecision.Cancel))
                                    }, enabled = ready, style = AppButtonStyle.Secondary)
                                }
                            }
                        } else if (exact != null && exact.decision == null) {
                            Text(appText("Отказ сохранён", "Баш тартыу һаҡланды") + " · " + detourOwnerKindText(exact.kind),
                                modifier = status, style = CanonCaption, color = CanonText)
                        }
                        targets.forEach { target ->
                            AppButton(refusalLabel(null) + " · " + detourOwnerKindText(target.kind), {
                                state?.let { picked = RefusalChoice(target, target.refuse(UUID.randomUUID().toString(), it.revision)) }
                            }, enabled = ready, style = AppButtonStyle.Secondary)
                        }
                    }
                }
            }
        }
    }
    val cancelCommand = saved?.takeIf { it.decision == DriverRefusalDecision.Cancel }
    val confirmedCancel = cancelCommand != null &&
        receipt?.let { cancelCommand.matches(it) && it.decision == DriverRefusalDecision.Cancel } == true
    val unresolvedCancel = cancelCommand != null &&
        recovery != RefusalRecovery.Recorded && recovery != RefusalRecovery.Changed
    DriverRefusalCard(
        content,
        keepCancelledScreen = actor == FallbackActor.Passenger && current() &&
            (!savedRead || confirmedCancel || unresolvedCancel),
    )
}

@Composable
private fun refusalLabel(decision: DriverRefusalDecision?) = when (decision) {
    null -> appText("Не смогу выполнить согласованный заезд", "Килешелгән өҫтәмә инеүҙе үтәй алмаясаҡмын")
    DriverRefusalDecision.Junction -> appText("Поехать от развилки", "Юл айырсағынан барыу")
    DriverRefusalDecision.Cancel -> appText("Отменить бронь без штрафа", "Бронде штрафһыҙ кире алырға")
}

@Composable
private fun DriverRefusalJunctionTerms(target: DriverRefusalTarget) {
    Text(target.junctionStop.orEmpty() + " · " + kopToRub(rideshareRubToKop(target.basePriceRubles.toLong())),
        style = CanonCaption, color = CanonText)
    Text(appText("Без доплаты за заезд", "Өҫтәмә инеү өсөн өҫтәп түләүһеҙ"), style = CanonCaption, color = CanonMuted)
}

@Composable
private fun DriverRefusalReceiptText(receipt: DriverRefusalReceipt) {
    val title = if (receipt.decision == DriverRefusalDecision.Junction) {
        appText("Развилка подтверждена", "Юл айырсағы раҫланды")
    } else appText("Бронь отменена без штрафа", "Бронь штрафһыҙ кире алынды")
    Text(title + " · " + detourOwnerKindText(receipt.kind),
        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }, style = CanonBodyStrong, color = CanonText)
    if (receipt.decision == DriverRefusalDecision.Junction) {
        Text(receipt.junctionStop.orEmpty() + " · " + kopToRub(rideshareRubToKop(receipt.basePriceRubles.toLong())),
            style = CanonCaption, color = CanonText)
    }
}

@Composable
private fun DriverRefusalConfirmation(
    choice: RefusalChoice,
    confirmEnabled: Boolean,
    onDismiss: () -> Unit,
    onConfirm: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = CanonSurface,
        title = { Text(refusalLabel(choice.command.decision), style = CanonBodyStrong, color = CanonText) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
                Text(detourOwnerKindText(choice.target.kind), style = CanonBodyStrong, color = CanonText)
                when (choice.command.decision) {
                    null -> Text(appText("Пассажир увидит отказ и сможет выбрать, как поступить.", "Юлсы баш тартыуҙы күрәсәк һәм ни эшләргә икәнен һайлай аласаҡ."),
                        style = CanonBody, color = CanonText)
                    DriverRefusalDecision.Junction -> DriverRefusalJunctionTerms(choice.target)
                    DriverRefusalDecision.Cancel -> Unit
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onConfirm, enabled = confirmEnabled) {
                Text(
                    appText("Подтвердить", "Раҫларға"),
                    style = CanonBodyStrong,
                    color = if (confirmEnabled) CanonText else CanonMuted,
                )
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text(appText("Назад", "Артҡа"), style = CanonBody, color = CanonText)
            }
        },
    )
}
