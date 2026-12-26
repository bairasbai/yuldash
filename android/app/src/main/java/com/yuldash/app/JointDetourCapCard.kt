package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.FixedDetourContribution
import com.yuldash.app.data.FixedDetourContributionRead
import com.yuldash.app.data.JointCapAction
import com.yuldash.app.data.JointCapActor
import com.yuldash.app.data.JointCapCommand
import com.yuldash.app.data.JointDetourCapScope
import com.yuldash.app.data.JointDetourCapState
import java.time.Instant
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

@Composable
internal fun rememberJointDetourCapCard(
    bookingId: Int,
    owner: Long,
    actor: JointCapActor,
    authorized: Boolean,
    revision: Int?,
    sourceScope: JointDetourCapScope? = null,
    showFixedContributions: Boolean = false,
    isCurrent: () -> Boolean,
): @Composable () -> Unit {
    val actions = remember(bookingId, owner, actor) { JointDetourCapActions(bookingId, owner, actor) }
    val scope = rememberCoroutineScope()
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val latestCurrent by rememberUpdatedState(isCurrent)
    val latestAuthorized by rememberUpdatedState(authorized)
    val latestShowFixedContributions by rememberUpdatedState(showFixedContributions)
    val authority = revision to sourceScope
    val latestAuthority by rememberUpdatedState(authority)
    var view by remember(actions, authority) { mutableStateOf<JointCapView>(JointCapView.Unavailable) }
    var contributions by remember(actions, authority, authorized) {
        mutableStateOf(FixedDetourContributionRead())
    }
    var known by remember(actions, authority) { mutableStateOf(false) }
    var busy by remember(actions) { mutableStateOf(false) }
    SideEffect {
        if (!showFixedContributions && contributions.shares.isNotEmpty()) {
            contributions = contributions.copy(shares = emptyList())
        }
    }

    fun current() = scope.isActive && latestAuthorized && latestAuthority == authority &&
        ApiClient.isCurrentSession(owner) && latestCurrent()

    suspend fun update(read: suspend ((FixedDetourContributionRead) -> Unit) -> JointCapView) {
        if (busy || !current()) return
        busy = true
        try {
            var observed: FixedDetourContributionRead? = null
            val next = try {
                read { observed = it }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                JointCapView.LoadFailed
            }
            if (current()) {
                view = next
                if (actor == JointCapActor.Driver) {
                    contributions = contributions.afterRefresh(observed, failed = next == JointCapView.LoadFailed)
                }
                if (next != JointCapView.Unavailable) known = true
            }
        } finally {
            busy = false
        }
    }

    fun refresh() {
        scope.launch(start = CoroutineStart.UNDISPATCHED) { update(actions::read) }
    }

    LaunchedEffect(actions, authorized, authority) {
        if (authorized) {
            snapshotFlow { busy }.first { !it }
            update(actions::read)
        }
    }
    LaunchedEffect(actions, authorized, authority, lifecycle) {
        if (authorized) lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (isActive) {
                delay(JOINT_CAP_REFRESH_MS)
                if (view is JointCapView.Current || (latestShowFixedContributions && contributions.enabled)) {
                    update(actions::read)
                }
            }
        }
    }
    return {
        val drawn = view
        val showJoint = known || drawn is JointCapView.Current || drawn == JointCapView.Saved
        val shownContributions = contributions.shares.takeIf { latestShowFixedContributions }.orEmpty()
        if (current() && (showJoint || shownContributions.isNotEmpty())) {
            TripAuthorityContent(::current) {
                JointDetourCapContent(drawn, actor, busy, showJoint, shownContributions, onRefresh = ::refresh) { command ->
                    val shown = view as? JointCapView.Current
                    if (shown == drawn && shown?.permits(command, Instant.now()) == true && !busy && current()) {
                        scope.launch(start = CoroutineStart.UNDISPATCHED) { update { actions.send(command, shown.retry, ::current) } }
                    }
                }
            }
        }
    }
}

@Composable
private fun JointDetourCapContent(
    view: JointCapView,
    actor: JointCapActor,
    busy: Boolean,
    showJoint: Boolean,
    contributions: List<FixedDetourContribution>,
    onRefresh: () -> Unit,
    onAction: (JointCapCommand) -> Unit,
) {
    val drawJoint = showJoint && (view != JointCapView.Unavailable || busy)
    if (!drawJoint && contributions.isEmpty()) return
    val status = Modifier.semantics { liveRegion = LiveRegionMode.Polite }
    val available = view as? JointCapView.Current
    val state = available?.state
    val offer = (state as? JointDetourCapState.Offered)?.offer
    val receipt = (state as? JointDetourCapState.Confirmed)?.receipt
    // A driver cannot see the amount from an unconsented offer, even if the response is incorrect.
    val visibleOffer = offer?.takeIf { actor == JointCapActor.Passenger || it.passengerConfirmed }
    val amount = receipt?.consent?.maximumRubles ?: visibleOffer?.consent?.maximumRubles
    val expired = rememberDetourCapExpiredAt(visibleOffer?.expiresAt)
    val command = if (available == null || offer?.branchPaused == true) null else when {
        state == JointDetourCapState.Available && actor == JointCapActor.Passenger ->
            JointCapCommand(JointCapAction.Quote, available.scope)
        visibleOffer != null && !expired && actor == JointCapActor.Passenger && !visibleOffer.passengerConfirmed ->
            JointCapCommand(JointCapAction.Accept, available.scope, visibleOffer.consent)
        visibleOffer != null && !expired && actor == JointCapActor.Driver ->
            JointCapCommand(JointCapAction.Confirm, available.scope, visibleOffer.consent)
        else -> null
    }
    val label = when (command?.action) {
        JointCapAction.Quote -> appText("Узнать максимум за заезд", "Өҫтәмә инеү өсөн иң ҙур сумманы белеү")
        JointCapAction.Accept -> appText("Согласиться с максимумом", "Иң ҙур суммаға ризалашыу")
        JointCapAction.Confirm -> appText("Подтвердить заезд", "Өҫтәмә инеүҙе раҫлау")
        null -> null
    }

    AppCard {
        Column(
            Modifier.fillMaxWidth().padding(CanonSpace.lg),
            verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
        ) {
            FixedDetourContributionRows(contributions)
            if (!drawJoint) return@Column
            Text(
                appText("Посадка", "Ултырыу") + " · " + appText("Высадка", "Төшөү"),
                style = CanonCaption, color = CanonMuted,
            )
            if (amount != null) {
                Text(
                    appText("Максимум за заезд", "Өҫтәмә инеү өсөн иң ҙур сумма") + " · " +
                        kopToRub(amount.toLong() * 100L),
                    style = CanonBodyStrong, color = CanonText,
                )
            }
            if (visibleOffer?.mayDecrease == true && !visibleOffer.branchPaused && !expired) DetourCapReductionHint()
            val message = when {
                busy -> appText("Обновляем заезд…", "Өҫтәмә инеүҙе яңыртабыҙ…")
                view == JointCapView.LoadFailed ->
                    appText("Не получилось проверить сумму заезда", "Өҫтәмә инеү суммаһын тикшереп булманы")
                view == JointCapView.Saved || receipt != null -> appText("Заезд согласован", "Өҫтәмә инеү килешелде")
                expired -> appText("Действие больше недоступно", "Ғәмәл хәҙер мөмкин түгел")
                state == JointDetourCapState.WaitingPassenger || (offer != null && visibleOffer == null) ->
                    appText("Ждём согласия пассажира", "Юлсының ризалығын көтәбеҙ")
                visibleOffer?.passengerConfirmed == true ->
                    appText("Пассажир согласился с максимумом", "Юлсы иң ҙур суммаға ризалашты")
                else -> null
            }
            message?.let { Text(it, modifier = status, style = CanonCaption, color = CanonText) }
            if (command != null && label != null) {
                AppButton(
                    text = if (available?.retry != null) appText("Повторить", "Ҡабатлау") else label,
                    enabled = !busy, onClick = { onAction(command) },
                )
            }
            AppButton(
                text = appText("Проверить ещё раз", "Тағы бер тикшерергә"), enabled = !busy,
                onClick = onRefresh, style = AppButtonStyle.Secondary,
            )
        }
    }
}

private const val JOINT_CAP_REFRESH_MS = 10_000L
