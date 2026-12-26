package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.heightIn
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.DetourCapApi
import com.yuldash.app.data.DetourCapConsent
import com.yuldash.app.data.DetourCapMode
import com.yuldash.app.data.DetourCapOffer
import com.yuldash.app.data.DetourCapScope
import com.yuldash.app.data.DriverBookingDto
import com.yuldash.app.data.MeetingPointApi
import com.yuldash.app.data.detourKinds
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch

internal data class DriverDetourCapTarget(
    val bookingId: Int, val owner: Long, val scope: DetourCapScope, val kind: String,
    val paused: Boolean,
)

private fun DriverBookingDto.detourCapTarget(owner: Long): DriverDetourCapTarget? {
    val proposal = meetingProposal ?: return null
    if (proposal.detourFallback == null || proposal.kind !in detourKinds || meetingVersion < 1 ||
        proposal.proposalId.codePointCount(0, proposal.proposalId.length) !in 1..40) return null
    return DriverDetourCapTarget(bookingId, owner, DetourCapScope(proposal.proposalId, meetingVersion), proposal.kind, proposal.branchPaused)
}

internal sealed interface DriverDetourCapCheck {
    data object Loading : DriverDetourCapCheck
    data object Off : DriverDetourCapCheck
    data object Waiting : DriverDetourCapCheck
    data object Unavailable : DriverDetourCapCheck
    data class Ready(val offer: DetourCapOffer) : DriverDetourCapCheck
}

/** Живёт у владельца запросов кабинета, а не у исчезающей при прокрутке строки. */
internal class DriverMeetingAnswerState(val isCurrent: () -> Boolean = { true }) {
    private class ScopedCap(val target: DriverDetourCapTarget, val check: DriverDetourCapCheck)

    private val capChecks = mutableStateMapOf<Int, ScopedCap>()
    private val pending = mutableStateMapOf<Int, Boolean>()
    private val failures = mutableStateMapOf<Int, String>()
    private val choices = mutableMapOf<Int, Boolean>()
    private val retries = mutableStateMapOf<Int, () -> Unit>()
    private val proposals = mutableMapOf<Int, String>()
    private val commandAuthority = mutableMapOf<Int, () -> Boolean>()
    fun isBusy(id: Int): Boolean = pending[id] == true
    fun errorFor(id: Int, proposalId: String): String? = failures[id].takeIf { matchesCommand(id, proposalId) }
    fun choiceFor(id: Int): Boolean = choices[id] ?: true
    fun retryFor(id: Int, proposalId: String): (() -> Unit)? = retries[id].takeIf { matchesCommand(id, proposalId) }

    private fun matchesCommand(id: Int, proposalId: String): Boolean =
        proposals[id] == proposalId && commandAuthority[id]?.invoke() == true

    fun capCheck(target: DriverDetourCapTarget): DriverDetourCapCheck =
        capChecks[target.bookingId]?.takeIf { it.target == target }?.check ?: DriverDetourCapCheck.Loading

    fun retainCaps(bookings: List<DriverBookingDto>, owner: Long) {
        val targets = bookings.mapNotNull { it.detourCapTarget(owner) }.toSet()
        capChecks.entries.removeAll { it.value.target !in targets }
    }

    suspend fun loadCap(target: DriverDetourCapTarget, initial: Boolean = false) {
        if (!isCurrent() || !ApiClient.isCurrentSession(target.owner)) return
        if (initial && capChecks[target.bookingId]?.target == target) return
        val read = ScopedCap(target, DriverDetourCapCheck.Loading)
        capChecks[target.bookingId] = read
        try {
            fun current() = isCurrent() && ApiClient.isCurrentSession(target.owner) && capChecks[target.bookingId] === read
            val mode = MeetingPointApi.detour(target.bookingId, target.owner).getOrNull()?.capMode
            currentCoroutineContext().ensureActive()
            if (!current()) return
            val check = when (mode) {
                DetourCapMode.Off -> DriverDetourCapCheck.Off
                DetourCapMode.Required -> DetourCapApi.read(target.bookingId, target.owner, target.scope).fold(
                    onSuccess = { offer ->
                        if (offer?.passengerConfirmed == true) DriverDetourCapCheck.Ready(offer) else DriverDetourCapCheck.Waiting
                    },
                    onFailure = {
                        if (target.paused && (it as? ApiException)?.detailCode == "detour_branch_paused") DriverDetourCapCheck.Off
                        else DriverDetourCapCheck.Unavailable
                    },
                )
                else -> DriverDetourCapCheck.Unavailable
            }
            currentCoroutineContext().ensureActive()
            if (current()) capChecks[target.bookingId] = ScopedCap(target, check)
        } finally {
            if (capChecks[target.bookingId] === read) capChecks.remove(target.bookingId)
        }
    }

    private suspend fun resolveCapAnswer(target: DriverDetourCapTarget, consent: DetourCapConsent): Boolean {
        val receipt = DetourCapApi.receipt(target.bookingId, target.owner, target.scope, consent, target.kind)
            .getOrElse { return false }
        if (receipt != null) return true
        val current = ApiClient.getDriverBookings(expectedGeneration = target.owner).getOrNull()
            ?.firstOrNull { it.bookingId == target.bookingId } ?: return false
        // The old action has disappeared. Only the exact receipt establishes that it was recorded.
        return current.status !in listOf("confirmed", "onboard") || current.detourCapTarget(target.owner)?.scope != target.scope
    }

    fun answerBooking(
        scope: CoroutineScope, booking: DriverBookingDto?, proposalId: String, version: Int, accept: Boolean,
        owner: Long, fallback: String, onRefresh: () -> Unit, recover: suspend () -> Unit,
    ) {
        if (booking == null || booking.meetingVersion != version ||
            booking.status !in listOf("confirmed", "onboard")) return
        val proposal = booking.meetingProposal?.takeIf { it.proposalId == proposalId } ?: return
        if (accept && proposal.branchPaused) return
        val detour = proposal.detourFallback != null
        val target = if (detour && accept) booking.detourCapTarget(owner) ?: return else null
        if (target != null) {
            when (val check = capCheck(target)) {
                is DriverDetourCapCheck.Ready -> {
                    if (check.offer.isExpired()) return
                    val consent = check.offer.consent
                    val id = target.bookingId
                    answer(scope, id, proposalId, accept, fallback,
                        request = { DetourCapApi.answer(id, owner, target.scope, consent, target.kind) },
                        onRefresh = onRefresh,
                        recover = { loadCap(target); recover() },
                        resolveOutcome = { resolveCapAnswer(target, consent) },
                        isCurrentCommand = {
                            isCurrent() && ApiClient.isCurrentSession(owner) && capChecks[id]?.target == target
                        },
                    )
                    return
                }
                DriverDetourCapCheck.Off -> Unit
                else -> return
            }
        }
        answer(scope, booking.bookingId, proposalId, accept, fallback,
            request = { ApiClient.answerMeetingPoint(booking.bookingId, proposalId, version, accept, owner, detour) },
            onRefresh = onRefresh,
            recover = if (detour) {
                { if (target != null) loadCap(target); recover() }
            } else null,
        )
    }

    fun answer(
        scope: CoroutineScope, id: Int, proposalId: String, accept: Boolean, fallback: String,
        request: suspend () -> Result<*>, onRefresh: () -> Unit, recover: (suspend () -> Unit)? = null,
        resolveOutcome: (suspend () -> Boolean)? = null, isCurrentCommand: () -> Boolean = isCurrent,
    ) {
        if (isBusy(id) || !isCurrentCommand()) return
        pending[id] = true
        failures.remove(id)
        retries.remove(id)
        choices[id] = accept; proposals[id] = proposalId; commandAuthority[id] = isCurrentCommand
        scope.launch {
            try {
                if (!isCurrentCommand()) return@launch
                val result = request()
                currentCoroutineContext().ensureActive()
                if (!isCurrentCommand()) return@launch
                result.onSuccess { onRefresh() }.onFailure { e ->
                    val apiError = e as? ApiException
                    val uncertain = apiError == null || apiError.status == 0 || apiError.status == 408 || apiError.status >= 500
                    if (uncertain && resolveOutcome != null) {
                        val concluded = resolveOutcome()
                        currentCoroutineContext().ensureActive()
                        if (!isCurrentCommand()) return@onFailure
                        if (concluded) {
                            onRefresh()
                            return@onFailure
                        }
                    } else if (apiError?.detailCode == "detour_branch_paused") {
                        onRefresh()
                    } else if (recover != null) {
                        recover()
                        if (!isCurrentCommand()) return@onFailure
                    } else if (apiError?.detailCode == "meeting_point_stale") {
                        onRefresh()
                    }
                    if (uncertain && (recover != null || resolveOutcome != null)) retries[id] = {
                        answer(scope, id, proposalId, accept, fallback, request, onRefresh, recover, resolveOutcome, isCurrentCommand)
                    }
                    failures[id] = apiError?.message ?: fallback
                }
            } finally { pending.remove(id) }
        }
    }
}

@Composable
internal fun DriverMeetingAnswerRow(
    b: DriverBookingDto, state: DriverMeetingAnswerState?, owner: Long,
    onAnswer: (Int, String, Int, Boolean) -> Unit,
) {
    val proposal = b.meetingProposal ?: return
    if (b.status != "confirmed" && b.status != "onboard") return
    fun current() = state?.isCurrent?.invoke() != false
    val busy = state?.isBusy(b.bookingId) == true
    val target = b.detourCapTarget(owner)
    val cap = if (proposal.detourFallback != null) {
        target?.let { state?.capCheck(it) } ?: DriverDetourCapCheck.Unavailable
    } else null
    val scope = rememberCoroutineScope()
    LaunchedEffect(state, target) {
        if (target != null) state?.loadCap(target, initial = true)
    }
    TripAuthorityContent(::current) {
        Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
            val retry = state?.retryFor(b.bookingId, proposal.proposalId).takeUnless { proposal.branchPaused }
            val expired = rememberDetourCapExpired((cap as? DriverDetourCapCheck.Ready)?.offer)
            val canAccept = !proposal.branchPaused &&
                (cap == null || cap == DriverDetourCapCheck.Off || (cap is DriverDetourCapCheck.Ready && !expired))
            DriverMeetingProposal(b, busy = busy || retry != null, isCurrent = ::current, canAccept = canAccept,
                beforeDecision = {
                    DriverDetourCapStatus(cap, expired, paused = proposal.branchPaused, canRefresh = target != null && !busy && retry == null) {
                        if (current() && target != null) scope.launch { state?.loadCap(target) }
                    }
                },
            ) { accept ->
                onAnswer(b.bookingId, proposal.proposalId, b.meetingVersion, accept)
            }
            if (busy) Text(appText("Отправляем…", "Ебәрәбеҙ…"), style = CanonCaption, color = CanonMuted)
            state?.errorFor(b.bookingId, proposal.proposalId)?.let { message ->
                Text(message, style = CanonCaption, color = CanonText)
                if (!proposal.branchPaused && (proposal.detourFallback == null || retry != null)) {
                    TextButton(enabled = !busy, modifier = Modifier.heightIn(min = 48.dp), onClick = {
                        if (current()) {
                            if (retry != null) retry()
                            else onAnswer(b.bookingId, proposal.proposalId, b.meetingVersion, state.choiceFor(b.bookingId))
                        }
                    }) {
                        Text(appText("Повторить", "Ҡабатлау"), style = CanonCaption, color = CanonGreen2)
                    }
                }
            }
        }
    }
}

@Composable
private fun DriverDetourCapStatus(
    cap: DriverDetourCapCheck?, expired: Boolean, paused: Boolean, canRefresh: Boolean, onRefresh: () -> Unit,
) {
    if (paused && cap == DriverDetourCapCheck.Waiting) return
    val message = when (cap) {
        DriverDetourCapCheck.Loading -> appText("Обновляем заезд…", "Өҫтәмә инеүҙе яңыртабыҙ…")
        DriverDetourCapCheck.Waiting -> appText("Ждём согласия пассажира", "Юлсының ризалығын көтәбеҙ")
        DriverDetourCapCheck.Unavailable -> appText("Не получилось проверить сумму заезда", "Өҫтәмә инеү суммаһын тикшереп булманы")
        is DriverDetourCapCheck.Ready -> {
            val label = appText("Максимум за заезд", "Өҫтәмә инеү өсөн иң ҙур сумма")
            "$label · ${kopToRub(cap.offer.maximumRubles.toLong() * 100L)}"
        }
        else -> return
    }
    Text(message, style = CanonCaption, color = CanonText)
    if (!paused && cap is DriverDetourCapCheck.Ready && cap.offer.mayDecrease && !expired) DetourCapReductionHint()
    if (expired) {
        Text(appText("Действие больше недоступно", "Ғәмәл хәҙер мөмкин түгел"), style = CanonCaption, color = CanonMuted)
    }
    if (expired || cap == DriverDetourCapCheck.Waiting || cap == DriverDetourCapCheck.Unavailable) {
        TextButton(onClick = onRefresh, enabled = canRefresh, modifier = Modifier.heightIn(min = 48.dp)) {
            Text(appText("Проверить ещё раз", "Тағы бер тикшерергә"), style = CanonCaption, color = CanonGreen2)
        }
    }
}
