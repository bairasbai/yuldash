package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.DetourReportAccess
import com.yuldash.app.data.DetourReportReference
import com.yuldash.app.data.IncidentDto
import com.yuldash.app.data.OfflineTripSnapshots
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

internal data class DetourReportAttempt(
    val driverId: Int,
    val reference: DetourReportReference,
    val description: String,
)

@Stable
internal class AgreedDetourReportState(val bookingId: Int, val generation: Long) {
    private var access by mutableStateOf<DetourReportAccess?>(null)
    val options: List<DetourReportReference> get() = access?.options.orEmpty()
    var open by mutableStateOf(false)
        private set
    var choice by mutableStateOf<DetourReportReference?>(null)
    var description by mutableStateOf("")
    var uncertain by mutableStateOf<DetourReportAttempt?>(null)
    var needsRefresh by mutableStateOf(false)
    var busy by mutableStateOf(false)
    var error by mutableStateOf<String?>(null)

    val mustRefresh: Boolean get() = needsRefresh || choice?.let { it !in options } == true
    val keepCancelledScreen: Boolean get() = open || options.isNotEmpty()

    fun accept(fresh: DetourReportAccess) {
        val previous = access
        if (previous != null && fresh.sequence <= previous.sequence) return
        access = fresh
        if (fresh.driverId <= 0 || (previous != null && fresh.driverId != previous.driverId)) close()
    }

    fun open() {
        if (options.isNotEmpty()) open = true
    }

    fun close() {
        open = false
        choice = null
        description = ""
        uncertain = null
        busy = false
        error = null
    }

    fun attempt(): DetourReportAttempt? {
        uncertain?.let { return it }
        val selected = choice ?: return null
        val driverId = access?.driverId ?: return null
        if (mustRefresh || driverId <= 0 || description.isBlank()) return null
        return DetourReportAttempt(driverId, selected, description.trim())
    }
}

internal suspend fun readAgreedDetourOptions(bookingId: Int, generation: Long): Result<DetourReportAccess> {
    val owner = OfflineTripSnapshots.currentOwner()?.takeIf { it.generation == generation }
        ?: return ApiClient.staleSession()
    val read = ApiClient.getTripStateForNavigation(bookingId)
    return read.result.mapCatching { trip ->
        read.acceptedRole?.detourReportAccess(bookingId, owner, trip)
            ?: throw ApiException(409, "", "snapshot_superseded")
    }
}

@Composable
internal fun AgreedDetourReportButton(state: AgreedDetourReportState?) {
    if (state == null || state.options.isEmpty() || !ApiClient.isCurrentSession(state.generation)) return
    AppButton(
        appText("Сообщить о сорванном заезде", "Өҙөлгән өҫтәмә инеү тураһында хәбәр итеү"),
        onClick = { ApiClient.runIfCurrentSession(state.generation) { state.open() } },
        style = AppButtonStyle.Secondary,
        modifier = Modifier.testTag("detourReportOpen"),
    )
}

@Composable
internal fun AgreedDetourReportDialog(
    state: AgreedDetourReportState?,
    isCurrentParent: () -> Boolean,
    onReported: (Int) -> Unit,
    load: suspend (Int, Long) -> Result<DetourReportAccess> = ::readAgreedDetourOptions,
    file: suspend (Int, Long, DetourReportAttempt) -> Result<IncidentDto> = { id, generation, attempt ->
        ApiClient.fileIncident(
            attempt.driverId, AGREED_DETOUR_INCIDENT_TYPE, attempt.description, bookingId = id,
            expectedGeneration = generation, detour = attempt.reference,
        )
    },
) {
    if (state == null || !state.open) return
    val parentCurrent by rememberUpdatedState(isCurrentParent)
    val reported by rememberUpdatedState(onReported)
    val scope = rememberCoroutineScope()
    fun current() = scope.isActive && state.open && ApiClient.isCurrentSession(state.generation) && parentCurrent()
    fun commit(block: () -> Unit) = ApiClient.runIfCurrentSession(state.generation) { if (current()) block() }
    val refreshError = appText("Не получилось обновить бронь. Попробуй ещё раз.",
        "Бронде яңыртып булманы. Тағы бер тапҡыр ҡара.")
    val failed = appText("Не получилось открыть разбор.", "Ҡарауҙы асып булманы.")
    val replyLost = appText("Подтверждение не пришло. Можно повторить ту же отправку.",
        "Раҫлау килмәне. Шул уҡ мөрәжәғәтте ҡабат ебәрергә була.")

    fun refresh() {
        if (!current() || state.busy) return
        state.busy = true
        state.error = null
        scope.launch {
            val result = load(state.bookingId, state.generation)
            commit {
                result.onSuccess {
                    state.accept(it)
                    state.choice = null
                    state.needsRefresh = false
                }.onFailure {
                    if (it is CancellationException) throw it
                    state.error = refreshError
                }
                state.busy = false
            }
        }
    }

    fun submit() {
        if (!current() || state.busy) return
        val attempt = state.attempt() ?: return
        state.busy = true
        state.error = null
        scope.launch {
            val result = file(state.bookingId, state.generation, attempt)
            commit {
                val incident = result.getOrNull()
                val refusal = result.exceptionOrNull()
                when {
                    refusal is CancellationException -> throw refusal
                    incident != null && incident.id > 0 -> {
                        state.close()
                        state.needsRefresh = false
                        reported(incident.id)
                    }
                    refusal is ApiException && refusal.status in 400..499 && refusal.status !in setOf(408, 429) -> {
                        state.uncertain = null
                        if (refusal.status == 409) {
                            state.choice = null
                            state.needsRefresh = true
                        }
                        state.error = refusal.message?.takeIf(String::isNotBlank) ?: failed
                    }
                    else -> {
                        state.uncertain = attempt
                        state.error = replyLost
                    }
                }
                state.busy = false
            }
        }
    }

    if (!current()) return
    AlertDialog(
        onDismissRequest = { commit { if (!state.busy) state.close() } },
        modifier = Modifier.testTag("detourReportDialog"),
        containerColor = CanonSurface,
        shape = CanonCardShape,
        title = { Text(appText("Согласованный заезд", "Килешелгән өҫтәмә инеү"), style = CanonTitle, color = CanonText) },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
            ) {
                if (state.uncertain == null && state.options.isNotEmpty()) {
                    Text(appText("Какой заезд сорвался?", "Ҡайһы өҫтәмә инеү өҙөлдө?"), style = CanonBody, color = CanonText)
                    Column(Modifier.selectableGroup()) {
                        for (option in state.options) {
                            val selected = option == state.choice
                            val enabled = !state.busy && !state.mustRefresh
                            Row(
                                Modifier.fillMaxWidth().heightIn(min = 48.dp)
                                    .selectable(selected, enabled = enabled, role = Role.RadioButton,
                                        onClick = { commit { state.choice = option; state.error = null } })
                                    .testTag("detourReportChoice${option.kind}"),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
                            ) {
                                RadioButton(selected, onClick = null, enabled = enabled)
                                Text(
                                    if (option.kind == "pickup") appText("Заезд для посадки", "Ултырыу өсөн өҫтәмә инеү")
                                    else appText("Заезд для высадки", "Төшөү өсөн өҫтәмә инеү"),
                                    style = CanonBody,
                                    color = CanonText,
                                )
                            }
                        }
                    }
                }
                OutlinedTextField(
                    value = state.description,
                    onValueChange = { value -> commit { if (!state.busy && state.uncertain == null) state.description = value.take(2000) } },
                    enabled = !state.busy && state.uncertain == null,
                    label = { Text(appText("Как было", "Нисек булды")) },
                    modifier = Modifier.fillMaxWidth().testTag("detourReportDescription"),
                    minLines = 3,
                    shape = CanonItemShape,
                )
                if (state.options.isEmpty() && state.uncertain == null && !state.mustRefresh) {
                    Text(appText("Сейчас по этой брони нельзя открыть разбор заезда.",
                        "Был бронь буйынса хәҙер өҫтәмә инеүҙе ҡарауға алып булмай."), style = CanonCaption, color = CanonMuted)
                }
                AnimatedVisibility(
                    state.error != null,
                    enter = fadeIn(tween(CanonMotion.QUICK)),
                    exit = fadeOut(tween(CanonMotion.QUICK)),
                ) {
                    Text(state.error.orEmpty(), style = CanonCaption, color = CanonRed,
                        modifier = Modifier.testTag("detourReportError"))
                }
            }
        },
        confirmButton = {
            val refreshNeeded = state.mustRefresh && state.uncertain == null
            TextButton(
                onClick = { if (refreshNeeded) refresh() else submit() },
                enabled = !state.busy && (refreshNeeded || state.attempt() != null),
                modifier = Modifier.heightIn(min = 48.dp).testTag("detourReportSubmit"),
            ) {
                Text(
                    when {
                        state.busy -> appText("Подожди…", "Көт…")
                        refreshNeeded -> appText("Обновить бронь", "Бронде яңыртыу")
                        state.uncertain != null -> appText("Повторить отправку", "Ҡабат ебәреү")
                        else -> appText("Открыть разбор", "Ҡарауҙы асыу")
                    },
                    color = CanonGreen2,
                    fontWeight = FontWeight.Bold,
                )
            }
        },
        dismissButton = {
            TextButton(onClick = { commit { if (!state.busy) state.close() } }, enabled = !state.busy,
                modifier = Modifier.heightIn(min = 48.dp)) { Text(appText("Закрыть", "Ябырға")) }
        },
    )
}
