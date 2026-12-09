package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.DetourFallbackApi
import com.yuldash.app.data.DriverBookingDto
import com.yuldash.app.data.FallbackActor
import com.yuldash.app.data.FallbackDecision
import com.yuldash.app.data.FallbackOfferCommand
import com.yuldash.app.data.FallbackOfferReceipt
import com.yuldash.app.data.FallbackOfferState
import com.yuldash.app.data.FallbackTarget
import com.yuldash.app.data.PendingFallbackOffer
import java.util.UUID
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

internal data class FallbackCardScope(
    val bookingId: Int,
    val rideId: Int,
    val ownerId: Int,
    val session: Long,
    val meetingVersion: Int,
    val actor: FallbackActor,
) {
    fun belongsTo(currentOwnerId: Int?, currentSession: Long): Boolean =
        ownerId == currentOwnerId && session == currentSession

    fun currentAccount() = ApiClient.isCurrentSession(session) &&
        belongsTo(ApiClient.myUserId(), ApiClient.queueSessionGeneration())
}

internal fun driverFallbackScopes(
    bookings: List<DriverBookingDto>,
    rides: List<Ride>,
    ownerId: Int,
    session: Long,
): Map<Int, FallbackCardScope> {
    // The cabinet supplies the active driver rides from GET /driver/rides.
    val availableRides = rides.filter {
        isOwnRide(it, ownerId) && !it.hasDeparted
    }.mapNotNull { it.id.toIntOrNull()?.takeIf { id -> id > 0 } }.toSet()
    return bookings.filter {
        it.bookingId > 0 && it.rideId in availableRides && it.routeDetour &&
            it.status == "confirmed" && it.boardingUndo.onboardAt == null
    }.associate {
        it.bookingId to FallbackCardScope(it.bookingId, it.rideId, ownerId, session, it.meetingVersion, FallbackActor.Driver)
    }
}

internal enum class FallbackRecovery { Recorded, Replaced, Retry, Check }

internal suspend fun readFallbackRecovery(
    command: FallbackOfferCommand,
    actor: FallbackActor,
    current: () -> Boolean,
    readExact: suspend () -> Result<FallbackOfferReceipt?>,
    readState: suspend () -> Result<FallbackOfferState?>,
): Pair<FallbackRecovery, FallbackOfferReceipt?>? {
    if (!current()) return null
    var exact = readExact()
    if (!current()) return null
    val fresh = readState()
    if (!current()) return null
    // The original request can commit between the first receipt and state reads.
    if (exact.isSuccess && fresh.isSuccess && !command.permitted(fresh.getOrNull(), actor) &&
        (exact.getOrNull() == null || command.decision != null && exact.getOrNull()?.decision == null)) {
        exact = readExact()
        if (!current()) return null
    }
    return fallbackRecovery(command, exact, fresh, actor) to exact.getOrNull()
}

internal fun fallbackRecovery(
    command: FallbackOfferCommand,
    exact: Result<FallbackOfferReceipt?>,
    fresh: Result<FallbackOfferState?>,
    actor: FallbackActor,
): FallbackRecovery {
    val receipt = exact.getOrNull()
    if (receipt != null && receipt.id == command.id && receipt.revision == command.revision) {
        if (command.decision == null || receipt.decision == command.decision) return FallbackRecovery.Recorded
        if (receipt.decision != null) return FallbackRecovery.Replaced
    } else if (receipt != null) return FallbackRecovery.Check
    if (exact.isFailure || fresh.isFailure) return FallbackRecovery.Check
    return if (command.permitted(fresh.getOrNull(), actor)) FallbackRecovery.Retry else FallbackRecovery.Replaced
}

internal class FallbackCardState(val key: FallbackCardScope) {
    var summary by mutableStateOf<FallbackOfferState?>(null)
    var busy by mutableStateOf(false)
    var readFailed by mutableStateOf(false)
    var submitFailed by mutableStateOf(false)
    var outdated by mutableStateOf(false)
    var uncertain by mutableStateOf<FallbackOfferCommand?>(null)
    var mayRepeat by mutableStateOf(false)
    var seenPending: PendingFallbackOffer? = null
}

/** The card reads independently of the feature flag. The server owns the current role and stage rules. */
@Composable
internal fun rememberFallbackCard(
    card: FallbackCardState,
    authorized: Boolean,
    isCurrent: () -> Boolean,
    onAccepted: suspend (FallbackTarget) -> Unit,
): @Composable () -> Unit {
    val key = card.key
    val actor = key.actor
    val scope = rememberCoroutineScope()
    val latestCurrent by rememberUpdatedState(isCurrent)
    val latestAccepted by rememberUpdatedState(onAccepted)
    fun current() = scope.isActive && key.currentAccount() && latestCurrent()

    suspend fun read(): Result<FallbackOfferState?> {
        val fresh = DetourFallbackApi.state(key.bookingId, key.session, actor)
        if (current()) {
            card.readFailed = fresh.isFailure
            card.summary = fresh.getOrNull()
        }
        return fresh
    }

    suspend fun readObservedOffer(fresh: FallbackOfferState?) {
        val previous = card.seenPending
        if (previous == null || previous == fresh?.pending) {
            card.seenPending = fresh?.pending
            return
        }
        val exact = DetourFallbackApi.receipt(key.bookingId, key.session, previous.id, previous.revision)
        if (!current() || exact.isFailure) return
        card.seenPending = fresh?.pending
        if (exact.getOrNull()?.decision == FallbackDecision.Accept) latestAccepted(previous.target)
    }

    suspend fun reconcile(command: FallbackOfferCommand): FallbackRecovery {
        val (recovery, receipt) = readFallbackRecovery(command, actor, ::current, {
            DetourFallbackApi.receipt(key.bookingId, key.session, command.id, command.revision)
        }, ::read) ?: return FallbackRecovery.Check
        if (recovery == FallbackRecovery.Recorded || recovery == FallbackRecovery.Replaced) {
            card.uncertain = null
            card.submitFailed = false
            card.outdated = recovery == FallbackRecovery.Replaced
            if (receipt?.decision == FallbackDecision.Accept) {
                card.seenPending = card.summary?.pending
                latestAccepted(command.target)
            } else if (!card.readFailed) readObservedOffer(card.summary)
        }
        return recovery
    }

    suspend fun refresh() {
        if (!current() || card.busy) return
        card.busy = true
        try {
            val uncertain = card.uncertain
            if (uncertain == null) {
                val fresh = read()
                if (current() && fresh.isSuccess) readObservedOffer(fresh.getOrNull())
            } else {
                val recovery = reconcile(uncertain)
                if (current()) card.mayRepeat = recovery == FallbackRecovery.Retry
            }
        } finally {
            card.busy = false
        }
    }

    fun submit(command: FallbackOfferCommand) {
        if (!current() || card.busy) return
        val previous = card.uncertain
        val retry = previous === command
        if (previous != null && (!retry || !card.mayRepeat)) return
        if (!command.permitted(card.summary, actor)) return
        card.busy = true
        card.outdated = false
        card.submitFailed = false
        scope.launch {
            try {
                if (!current()) return@launch
                if (retry) {
                    card.mayRepeat = false
                    val recovery = reconcile(command)
                    if (!current() || recovery != FallbackRecovery.Retry) return@launch
                } else {
                    val fresh = read()
                    if (!current() || fresh.isFailure) return@launch
                    if (!command.permitted(fresh.getOrNull(), actor)) {
                        card.outdated = true
                        readObservedOffer(fresh.getOrNull())
                        return@launch
                    }
                }
                card.uncertain = command
                val result = DetourFallbackApi.send(key.bookingId, key.session, command)
                if (!current()) return@launch
                if (result.isSuccess) {
                    card.uncertain = null
                    card.mayRepeat = false
                    if (command.decision == FallbackDecision.Accept) {
                        card.summary = null
                        card.seenPending = null
                        latestAccepted(command.target)
                    } else {
                        card.seenPending = if (command.decision == null)
                            PendingFallbackOffer(command.id, command.revision, command.target) else null
                        val fresh = read()
                        if (current() && fresh.isSuccess) readObservedOffer(fresh.getOrNull())
                    }
                    return@launch
                }
                val failure = result.exceptionOrNull() as? ApiException
                val unknown = retry || failure == null || failure.status == 408 || failure.status >= 500
                val recovery = reconcile(command)
                if (!current()) return@launch
                if (!unknown && recovery in setOf(FallbackRecovery.Retry, FallbackRecovery.Check)) {
                    card.uncertain = null
                    card.submitFailed = true
                } else {
                    card.mayRepeat = recovery == FallbackRecovery.Retry
                }
            } finally {
                card.busy = false
            }
        }
    }

    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(card, authorized, lifecycle) {
        if (!authorized) return@LaunchedEffect
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (isActive && current()) {
                refresh()
                delay(PENDING_BOOKING_REFRESH_MS)
            }
        }
    }
    return {
        if (authorized && current()) {
            Box(Modifier.tripAuthorityDraw(::current)) {
                FallbackCardContent(card, onRefresh = { scope.launch { refresh() } }, onSubmit = ::submit)
            }
        }
    }
}

@Composable
private fun FallbackCardContent(
    card: FallbackCardState,
    onRefresh: () -> Unit,
    onSubmit: (FallbackOfferCommand) -> Unit,
) {
    val actor = card.key.actor
    val summary = card.summary
    val pending = summary?.pending
    val targets = summary?.targets.orEmpty()
    val uncertain = card.uncertain
    val enabled = !card.busy && !card.readFailed && uncertain == null
    val visible = pending != null || targets.isNotEmpty() || uncertain != null ||
        card.readFailed || card.submitFailed || card.outdated
    AnimatedVisibility(visible) {
        if (!visible) return@AnimatedVisibility
        Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
            if (card.busy) {
                Text(appText("Обновляем заезд…", "Өҫтәмә инеүҙе яңыртабыҙ…"), style = CanonCaption, color = CanonMuted)
            }
            when {
                uncertain != null && !card.mayRepeat -> {
                    val status = if (card.busy) appText("Проверяем, сохранилось ли действие", "Ғәмәл һаҡланғанмы, тикшерәбеҙ")
                    else appText("Не получилось проверить, сохранилось ли действие", "Ғәмәлдең һаҡланыуын тикшереп булманы")
                    Text(status, style = CanonCaption, color = CanonText)
                    AppButton(appText("Проверить ещё раз", "Тағы бер тикшерергә"), onRefresh, enabled = !card.busy, style = AppButtonStyle.Secondary)
                }
                uncertain != null -> {
                    Text(appText("Не получилось отправить. Повтори попытку.", "Ебәреп булманы. Ҡабатлап ҡара."), style = CanonCaption, color = CanonText)
                    AppButton(appText("Повторить", "Ҡабатлау"), { onSubmit(uncertain) }, enabled = !card.busy, style = AppButtonStyle.Secondary)
                }
                card.readFailed -> {
                    Text(appText("Не получилось загрузить заезд", "Өҫтәмә инеүҙе тейәп булманы"), style = CanonCaption, color = CanonText)
                    AppButton(appText("Повторить", "Ҡабатлау"), onRefresh, enabled = !card.busy, style = AppButtonStyle.Secondary)
                }
                card.submitFailed -> Text(
                    appText("Не получилось отправить. Повтори попытку.", "Ебәреп булманы. Ҡабатлап ҡара."),
                    style = CanonCaption, color = CanonText,
                )
                card.outdated -> Text(
                    appText("Действие больше недоступно", "Ғәмәл хәҙер мөмкин түгел"),
                    style = CanonCaption, color = CanonText,
                )
            }
            if (pending != null) {
                val heading = if (actor == FallbackActor.Driver) appText("Ждём ответа пассажира", "Юлсының яуабын көтәбеҙ")
                else appText("Водитель предложил запасную остановку", "Йөрөтөүсе запас туҡталышты тәҡдим итте")
                Text(heading, style = CanonBodyStrong, color = CanonText)
                Text("${fallbackKindText(pending.target.kind)} · ${pending.target.stop}", style = CanonCaption, color = CanonText)
                fun answer(decision: FallbackDecision) = onSubmit(FallbackOfferCommand(pending.id, pending.revision, pending.target, decision))
                if (actor == FallbackActor.Driver) {
                    AppButton(appText("Отозвать предложение", "Тәҡдимде кире алырға"), { answer(FallbackDecision.Withdraw) },
                        enabled = enabled, style = AppButtonStyle.Secondary)
                } else {
                    if (summary?.canAccept == true) {
                        AppButton(appText("Перейти на запасную остановку", "Запас туҡталышҡа күсергә"), { answer(FallbackDecision.Accept) },
                            enabled = enabled)
                    }
                    AppButton(appText("Оставить прежнюю точку", "Элекке урынды ҡалдырырға"), { answer(FallbackDecision.Decline) },
                        enabled = enabled, style = AppButtonStyle.Secondary)
                }
            } else if (summary != null) {
                targets.forEach { target ->
                    val propose = appText("Предложить запасную остановку", "Запас туҡталышты тәҡдим итергә")
                    AppButton("$propose · ${fallbackKindText(target.kind)} · ${target.stop}", {
                        onSubmit(FallbackOfferCommand(UUID.randomUUID().toString(), summary.revision + 1, target))
                    }, enabled = enabled, style = AppButtonStyle.Secondary)
                }
            }
        }
    }
}

@Composable
private fun fallbackKindText(kind: String) =
    if (kind == "pickup") appText("Посадка", "Ултырыу") else appText("Высадка", "Төшөү")
