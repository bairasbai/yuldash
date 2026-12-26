package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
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
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.DetourCapApi
import com.yuldash.app.data.DetourCapMode
import com.yuldash.app.data.DetourCapOffer
import com.yuldash.app.data.DetourCapScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

internal class PassengerDetourCapCard(
    val content: @Composable () -> Unit,
    val refresh: () -> Unit,
)

private sealed interface PassengerCapView {
    data object Loading : PassengerCapView
    data object Off : PassengerCapView
    data object Unavailable : PassengerCapView
    data object Recorded : PassengerCapView
    data class Required(val offer: DetourCapOffer?) : PassengerCapView
}

/** Owned by the live screen's proposal scope so the state and reads outlive the lazy item. */
@Composable
internal fun rememberPassengerDetourCap(
    bookingId: Int,
    owner: Long,
    proposal: DetourCapScope,
    kind: String,
    authorized: Boolean,
    enabled: Boolean,
    isCurrent: () -> Boolean,
    readMode: suspend () -> DetourCapMode?,
    onRecorded: () -> Unit,
    paused: Boolean = false,
): PassengerDetourCapCard {
    val scope = rememberCoroutineScope()
    val latestCurrent by rememberUpdatedState(isCurrent)
    val latestEnabled by rememberUpdatedState(enabled)
    val latestPaused by rememberUpdatedState(paused)
    val latestModeRead by rememberUpdatedState(readMode)
    val latestRecorded by rememberUpdatedState(onRecorded)
    var view by remember { mutableStateOf<PassengerCapView>(PassengerCapView.Loading) }
    var busy by remember { mutableStateOf(false) }
    var seen by remember { mutableStateOf<DetourCapOffer?>(null) }

    fun current() = scope.isActive && ApiClient.isCurrentSession(owner) && latestCurrent()

    suspend fun read(): PassengerCapView {
        val mode = latestModeRead()
        if (!current()) return PassengerCapView.Unavailable
        val pending = if (mode == DetourCapMode.Required) DetourCapApi.read(bookingId, owner, proposal)
        else Result.success(null)
        if (!current()) return PassengerCapView.Unavailable

        val offer = pending.getOrNull()
        val previous = seen?.takeUnless { it.consent == offer?.consent }
        if (previous != null) {
            val exact = DetourCapApi.receipt(bookingId, owner, proposal, previous.consent, kind)
            if (exact.isFailure) return PassengerCapView.Unavailable
            if (exact.getOrNull() != null) return PassengerCapView.Recorded
        }
        if (pending.isFailure) {
            val error = pending.exceptionOrNull() as? ApiException
            if (error?.detailCode == "detour_branch_paused") return PassengerCapView.Off
            return PassengerCapView.Unavailable
        }
        return when (mode) {
            DetourCapMode.Off -> PassengerCapView.Off
            DetourCapMode.Required -> PassengerCapView.Required(offer)
            else -> PassengerCapView.Unavailable
        }
    }

    suspend fun quote(): PassengerCapView {
        val result = DetourCapApi.quote(bookingId, owner, proposal)
        result.getOrNull()?.let { return PassengerCapView.Required(it) }
        val error = result.exceptionOrNull() as? ApiException
        val uncertain = error == null || error.status == 0 || error.status == 408 || error.status >= 500
        if (!current() || !uncertain) return PassengerCapView.Unavailable
        val offer = DetourCapApi.read(bookingId, owner, proposal).getOrNull()
        return if (offer == null) PassengerCapView.Unavailable else PassengerCapView.Required(offer)
    }

    suspend fun accept(offer: DetourCapOffer): PassengerCapView {
        val consent = offer.consent
        val result = DetourCapApi.accept(bookingId, owner, proposal, consent)
        result.getOrNull()?.let { return PassengerCapView.Required(it) }
        if (!current()) return PassengerCapView.Unavailable
        val pending = DetourCapApi.read(bookingId, owner, proposal).getOrNull()
        if (!current()) return PassengerCapView.Unavailable
        if (pending?.passengerConfirmed == true && pending.consent == consent) {
            return PassengerCapView.Required(pending)
        }
        // A committed driver answer consumes the pending offer, even if new offers have just been disabled.
        val exact = DetourCapApi.receipt(bookingId, owner, proposal, consent, kind)
        return if (exact.getOrNull() != null) PassengerCapView.Recorded else PassengerCapView.Unavailable
    }

    suspend fun update(operation: suspend () -> PassengerCapView) {
        if (!current() || busy || view == PassengerCapView.Recorded) return
        busy = true
        try {
            val next = operation()
            if (!current()) return
            view = next
            if (next is PassengerCapView.Required && next.offer != null) seen = next.offer
            if (next == PassengerCapView.Recorded) latestRecorded()
        } finally {
            busy = false
        }
    }

    fun launch(operation: suspend () -> PassengerCapView) {
        if (latestEnabled && !busy && current()) {
            scope.launch(start = CoroutineStart.UNDISPATCHED) { update(operation) }
        }
    }

    LaunchedEffect(authorized, paused) {
        if (authorized) {
            snapshotFlow { busy }.first { !it }
            update(::read)
        }
    }
    return PassengerDetourCapCard(
        content = {
            if (current()) PassengerDetourCapContent(
                view, busy, enabled, paused, onRefresh = { launch(::read) },
                onQuote = { if (!latestPaused && view == PassengerCapView.Required(null)) launch(::quote) },
                onAccept = { offer ->
                    if (!latestPaused && view == PassengerCapView.Required(offer) && !offer.passengerConfirmed && !offer.isExpired()) {
                        launch { accept(offer) }
                    }
                },
            )
        },
        refresh = { launch(::read) },
    )
}

@Composable
private fun PassengerDetourCapContent(
    view: PassengerCapView,
    busy: Boolean,
    enabled: Boolean,
    paused: Boolean,
    onRefresh: () -> Unit,
    onQuote: () -> Unit,
    onAccept: (DetourCapOffer) -> Unit,
) {
    if (view == PassengerCapView.Recorded || (view == PassengerCapView.Off && !busy)) return
    if (paused && view is PassengerCapView.Required && view.offer?.passengerConfirmed != true && !busy) return
    val canAct = enabled && !busy
    val announcement = Modifier.semantics { liveRegion = LiveRegionMode.Polite }
    val refresh = appText("Проверить ещё раз", "Тағы бер тикшерергә")
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
        if (busy || view == PassengerCapView.Loading) {
            Text(
                appText("Обновляем заезд…", "Өҫтәмә инеүҙе яңыртабыҙ…"),
                modifier = announcement, style = CanonCaption, color = CanonMuted,
            )
        }
        when (view) {
            PassengerCapView.Unavailable -> {
                Text(
                    appText("Не получилось проверить сумму заезда", "Өҫтәмә инеү суммаһын тикшереп булманы"),
                    modifier = announcement, style = CanonCaption, color = CanonText,
                )
                AppButton(refresh, onRefresh, enabled = canAct, style = AppButtonStyle.Secondary)
            }
            is PassengerCapView.Required -> {
                val offer = view.offer
                if (offer == null) {
                    if (!paused) AppButton(
                        appText("Узнать максимум за заезд", "Өҫтәмә инеү өсөн иң ҙур сумманы белеү"), onQuote,
                        enabled = canAct, style = AppButtonStyle.Secondary,
                    )
                } else if (!paused || offer.passengerConfirmed) {
                    val expired = rememberDetourCapExpired(offer)
                    val amount = kopToRub(offer.maximumRubles.toLong() * 100L)
                    Text(
                        appText("Максимум за заезд", "Өҫтәмә инеү өсөн иң ҙур сумма") + " · " + amount,
                        style = CanonBodyStrong, color = CanonText,
                    )
                    if (!paused && offer.mayDecrease && !expired) DetourCapReductionHint()
                    if (expired) {
                        Text(
                            appText("Действие больше недоступно", "Ғәмәл хәҙер мөмкин түгел"),
                            modifier = announcement, style = CanonCaption, color = CanonMuted,
                        )
                    } else if (offer.passengerConfirmed) {
                        Text(
                            appText("Пассажир согласился с максимумом", "Юлсы иң ҙур суммаға ризалашты"),
                            modifier = announcement, style = CanonCaption, color = CanonMuted,
                        )
                    } else {
                        AppButton(
                            appText("Согласиться с максимумом", "Иң ҙур суммаға ризалашыу"),
                            onClick = { onAccept(offer) }, enabled = canAct,
                        )
                    }
                    AppButton(refresh, onRefresh, enabled = canAct, style = AppButtonStyle.Secondary)
                }
            }
            else -> Unit
        }
    }
}
