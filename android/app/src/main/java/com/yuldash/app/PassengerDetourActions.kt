package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.BookingDetailsDto
import com.yuldash.app.data.DetourState
import com.yuldash.app.data.MeetingPointApi
import com.yuldash.app.data.detourKinds
import java.util.UUID
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

@Composable
internal fun PassengerDetourActions(
    details: BookingDetailsDto,
    owner: Long,
    isCurrent: () -> Boolean,
    completionScope: CoroutineScope,
    onChanged: () -> Unit,
) {
    val session by ApiClient.sessionChanges.collectAsState()
    if (session != owner || details.role != "passenger" || !details.routeDetour ||
        details.status !in listOf("confirmed", "onboard")) return
    TripAuthorityContent(isCurrent) {
        PassengerDetourContent(details, owner, isCurrent, completionScope, onChanged)
    }
}

private data class DetourDraft(val kind: String, val fallback: String, val version: Int)
private data class DetourProposalIntent(val kind: String, val version: Int, val proposalId: String)

private class DetourCommand(
    val send: suspend () -> Result<*>,
    val proposal: DetourProposalIntent? = null,
    val observed: (DetourState) -> Boolean = { false },
)

@Composable
private fun PassengerDetourContent(
    details: BookingDetailsDto,
    owner: Long,
    isCurrent: () -> Boolean,
    completionScope: CoroutineScope,
    onChanged: () -> Unit,
) {
    val bookingId = details.bookingId
    val scope = rememberCoroutineScope()
    val latestCurrent by rememberUpdatedState(isCurrent)
    val latestChanged by rememberUpdatedState(onChanged)
    fun current() = scope.isActive && ApiClient.isCurrentSession(owner) && latestCurrent()
    var state by remember(bookingId, owner) { mutableStateOf<DetourState?>(null) }
    var available by remember(bookingId, owner) { mutableStateOf(true) }
    var draft by remember(bookingId, owner) { mutableStateOf<DetourDraft?>(null) }
    var busy by remember(bookingId, owner) { mutableStateOf(false) }
    var loading by remember(bookingId, owner) { mutableStateOf(true) }
    var loadFailed by remember(bookingId, owner) { mutableStateOf(false) }
    var error by remember(bookingId, owner) { mutableStateOf<String?>(null) }
    var retry by remember(bookingId, owner) { mutableStateOf<DetourCommand?>(null) }
    val failed = appText("Не получилось отправить. Повтори попытку.", "Ебәреп булманы. Ҡабатлап ҡара.")
    val outdated = appText("Место только что изменилось — посмотри ещё раз", "Урын хәҙер генә үҙгәрҙе — тағы ҡара")
    suspend fun refresh() {
        if (!current()) return
        loading = true
        loadFailed = false
        try {
            val result = MeetingPointApi.detour(bookingId, owner)
            if (!current()) return
            result.onSuccess {
                state = it
                available = true
            }.onFailure {
                state = null
                available = (it as? ApiException)?.status != 404
                loadFailed = available
            }
        } finally {
            loading = false
        }
    }
    fun submit(command: DetourCommand) {
        if (loading || busy || !current()) return
        busy = true
        error = null
        completionScope.launch {
            try {
                if (!current()) return@launch
                val result = command.send()
                if (!ApiClient.isCurrentSession(owner)) return@launch
                if (result.isSuccess) latestChanged()
                if (!current()) return@launch
                refresh()
                if (!current()) return@launch
                val problem = result.exceptionOrNull()
                val apiError = problem as? ApiException
                val retryable = problem != null && (apiError == null || apiError.status == 408 || apiError.status >= 500)
                val proposal = command.proposal
                val readback = if (retryable && proposal != null) MeetingPointApi.readDetourProposal(bookingId, owner).getOrNull()
                    else null
                if (!current()) return@launch
                val recorded = proposal != null && readback?.proposalId == proposal.proposalId
                val stale = readback != null && proposal != null &&
                    (readback.meetingVersion != proposal.version ||
                        readback.status !in listOf("confirmed", "onboard") ||
                        (proposal.kind == "pickup" && readback.status != "confirmed"))
                if (problem == null || recorded || state?.let(command.observed) == true) {
                    retry = null
                    if (problem != null) latestChanged()
                } else {
                    error = if (stale) outdated else apiError?.message ?: failed
                    retry = command.takeIf { retryable && !stale }
                    if (stale || (!loadFailed && retry == null)) latestChanged()
                }
            } finally {
                busy = false
            }
        }
    }
    LaunchedEffect(bookingId, owner, details.status, details.meetingVersion) {
        if (!busy) refresh()
    }

    if (!available && retry == null && error == null) return
    val summary = state
    val proposal = details.meetingProposal
    val selected = draft?.takeIf {
        proposal == null && it.version == details.meetingVersion && summary?.requestFallbacks?.get(it.kind) == it.fallback
    }
    val locked = busy || loading
    val propose = appText("Предложить заезд", "Өҫтәмә инеү тәҡдим итеү")
    val fallback = appText("Запасная остановка", "Запас туҡталыш")
    val repeat = appText("Повторить", "Ҡабатлау")
    AppCard {
        Column(
            Modifier.fillMaxWidth().padding(CanonSpace.lg),
            verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
        ) {
            Text(appText("Заезд с маршрута", "Маршруттан ситкә инеү"), style = CanonBodyStrong, color = CanonText)
            if (locked) {
                Text(appText("Обновляем заезд…", "Өҫтәмә инеүҙе яңыртабыҙ…"), style = CanonCaption, color = CanonMuted)
            }
            if (loadFailed) {
                Text(appText("Не получилось загрузить заезд", "Өҫтәмә инеүҙе тейәп булманы"), style = CanonCaption, color = CanonText)
                if (retry == null) AppButton(text = repeat, enabled = !locked, onClick = { scope.launch { refresh() } })
            }
            error?.let { Text(it, style = CanonCaption, color = CanonText) }
            retry?.let { command ->
                AppButton(text = repeat, enabled = !locked, onClick = { submit(command) })
                AppButton(
                    text = appText("Закрыть", "Ябыу"),
                    style = AppButtonStyle.Secondary, enabled = !locked,
                    onClick = { retry = null; error = null },
                )
            }
            proposal?.detourFallback?.let { stop ->
                Text("$fallback · $stop", style = CanonCaption, color = CanonMuted)
            }
            if (summary != null) {
                if (retry == null) AppButton(
                    text = appText("Обновить заезд", "Өҫтәмә инеүҙе яңыртыу"),
                    style = AppButtonStyle.Secondary, enabled = !locked,
                    onClick = { scope.launch { refresh() } },
                )
                if (summary.agreements.isEmpty() && summary.requestFallbacks.isEmpty() && !locked && proposal?.detourFallback == null) {
                    Text(appText("Сейчас заезд недоступен", "Әле өҫтәмә инеү мөмкин түгел"), style = CanonCaption, color = CanonMuted)
                }
                detourKinds.forEach { kind ->
                    val title = if (kind == "pickup") appText("Посадка", "Ултырыу") else appText("Высадка", "Төшөү")
                    val agreement = summary.agreements[kind]
                    val stop = summary.requestFallbacks[kind]
                    if (agreement != null) {
                        Text("$title · " + appText("Заезд согласован", "Өҫтәмә инеү килешелде"), style = CanonBodyStrong, color = CanonText)
                        Text("$fallback · ${agreement.fallback}", style = CanonCaption, color = CanonMuted)
                        if (agreement.fulfilledAt != null) {
                            Text(appText("Выполнение подтверждено", "Үтәлеүе раҫланды"), style = CanonCaption, color = CanonText)
                        }
                        val boardingAt = summary.boardingAt
                        if (kind in summary.fulfillable && boardingAt != null && retry == null) {
                            AppButton(
                                text = appText("Подтвердить выполнение", "Үтәлеүен раҫлау"),
                                enabled = !locked,
                                onClick = {
                                    submit(DetourCommand(
                                        send = { MeetingPointApi.fulfillDetour(bookingId, kind, agreement, boardingAt, owner) },
                                        observed = { fresh ->
                                            val term = fresh.agreements[kind]
                                            fresh.boardingAt == boardingAt && term != null && term.proposalId == agreement.proposalId &&
                                                term.proposalVersion == agreement.proposalVersion && term.fulfilledAt != null
                                        },
                                    ))
                                },
                            )
                        }
                    }
                    if (stop != null && proposal == null && selected == null && retry == null) {
                        AppButton(
                            text = "$propose · $title",
                            style = AppButtonStyle.Secondary, enabled = !locked,
                            onClick = {
                                if (current()) {
                                    draft = DetourDraft(kind, stop, details.meetingVersion)
                                }
                            },
                        )
                    }
                }
            }
        }
    }
    if (selected != null && retry == null && current()) {
        val city = if (selected.kind == "pickup") details.pickupStop?.ifBlank { null } ?: details.fromCity
        else details.dropoffStop?.ifBlank { null } ?: details.toCity
        MeetingPointSheet(
            city = city,
            title = if (selected.kind == "pickup") appText("Где тебя забрать?", "Һине ҡайҙан алырға?")
            else appText("Где тебя высадить?", "Һине ҡайҙа төшөрөргә?"),
            initial = null,
            onDone = { point ->
                if (!locked && current() && !point.clear && (point.landmarkId != null || (point.lat != null && point.lng != null))) {
                    val id = UUID.randomUUID().toString()
                    draft = null
                    submit(DetourCommand(send = {
                        ApiClient.proposeMeetingPoint(
                            bookingId, selected.kind, point, selected.version, proposalId = id,
                            owner = owner, detourFallback = selected.fallback,
                        )
                    }, proposal = DetourProposalIntent(selected.kind, selected.version, id),
                        observed = { it.agreements[selected.kind]?.proposalId == id }))
                }
            },
            onDismiss = { draft = null },
            busy = locked,
            detourFallback = selected.fallback,
        )
    }
}
