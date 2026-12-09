package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.heightIn
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.DriverBookingDto
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/** Живёт у владельца запросов кабинета, а не у исчезающей при прокрутке строки. */
internal class DriverMeetingAnswerState(val isCurrent: () -> Boolean = { true }) {
    private val pending = mutableStateMapOf<Int, Boolean>()
    private val failures = mutableStateMapOf<Int, String>()
    private val choices = mutableMapOf<Int, Boolean>()
    private val retries = mutableStateMapOf<Int, () -> Unit>()
    private val proposals = mutableMapOf<Int, String>()
    fun isBusy(id: Int): Boolean = pending[id] == true
    fun errorFor(id: Int, proposalId: String): String? = failures[id].takeIf { proposals[id] == proposalId }
    fun choiceFor(id: Int): Boolean = choices[id] ?: true
    fun retryFor(id: Int, proposalId: String): (() -> Unit)? = retries[id].takeIf { proposals[id] == proposalId }

    fun answerBooking(
        scope: CoroutineScope, booking: DriverBookingDto?, proposalId: String, version: Int, accept: Boolean,
        owner: Long, fallback: String, onRefresh: () -> Unit, recover: suspend () -> Unit,
    ) {
        if (booking == null || booking.meetingVersion != version ||
            booking.status !in listOf("confirmed", "onboard")) return
        val proposal = booking.meetingProposal?.takeIf { it.proposalId == proposalId } ?: return
        val detour = proposal.detourFallback != null
        answer(scope, booking.bookingId, proposalId, accept, fallback,
            request = { ApiClient.answerMeetingPoint(booking.bookingId, proposalId, version, accept, owner, detour) },
            onRefresh = onRefresh,
            recover = recover.takeIf { detour },
        )
    }

    fun answer(scope: CoroutineScope, id: Int, proposalId: String, accept: Boolean, fallback: String,
               request: suspend () -> Result<*>, onRefresh: () -> Unit, recover: (suspend () -> Unit)? = null) {
        if (isBusy(id) || !isCurrent()) return
        pending[id] = true
        failures.remove(id)
        retries.remove(id)
        choices[id] = accept; proposals[id] = proposalId
        scope.launch {
            try {
                if (!isCurrent()) return@launch
                val result = request()
                if (!isCurrent()) return@launch
                result.onSuccess { onRefresh() }.onFailure { e ->
                    val apiError = e as? ApiException
                    val uncertain = apiError == null || apiError.status == 408 || apiError.status >= 500
                    if (recover != null) {
                        recover()
                        if (!isCurrent()) return@onFailure
                        if (uncertain) retries[id] = {
                            answer(scope, id, proposalId, accept, fallback, request, onRefresh, recover)
                        }
                    } else if (apiError?.detailCode == "meeting_point_stale") {
                        onRefresh()
                    }
                    failures[id] = apiError?.message ?: fallback
                }
            } finally { pending.remove(id) }
        }
    }
}

@Composable
internal fun DriverMeetingAnswerRow(b: DriverBookingDto, state: DriverMeetingAnswerState?,
                                    onAnswer: (Int, String, Int, Boolean) -> Unit) {
    val proposal = b.meetingProposal ?: return
    if (b.status != "confirmed" && b.status != "onboard") return
    fun current() = state?.isCurrent?.invoke() != false
    val busy = state?.isBusy(b.bookingId) == true
    TripAuthorityContent(::current) {
        Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
            val retry = state?.retryFor(b.bookingId, proposal.proposalId)
            DriverMeetingProposal(b, busy = busy || retry != null, isCurrent = ::current) { accept ->
                onAnswer(b.bookingId, proposal.proposalId, b.meetingVersion, accept)
            }
            if (busy) Text(appText("Отправляем…", "Ебәрәбеҙ…"), style = CanonCaption, color = CanonMuted)
            state?.errorFor(b.bookingId, proposal.proposalId)?.let { message ->
                Text(message, style = CanonCaption, color = CanonText)
                if (proposal.detourFallback == null || retry != null) {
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
