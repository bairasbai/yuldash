package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.RadioButtonDefaults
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
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.DetourDutyAdmin
import com.yuldash.app.data.DetourDutyCommand
import com.yuldash.app.data.DetourDutyFollowup
import com.yuldash.app.data.DetourDutyQueue
import com.yuldash.app.data.DetourDutyReserve
import com.yuldash.app.data.DetourDutyUpdate
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId

internal enum class DetourDutyAction {
    Claim, Schedule, Offer, Accept;

    @Composable
    fun label(): String = when (this) {
        Claim -> appText("Принять разбор", "Тикшереүҙе ҡабул итеү")
        Schedule -> appText("Назначить следующую сверку", "Киләһе тикшереүҙе билдәләү")
        Offer -> appText("Предложить передачу", "Тапшырыуҙы тәҡдим итеү")
        Accept -> appText("Принять передачу", "Тапшырыуҙы ҡабул итеү")
    }

    fun allowed(admin: DetourDutyAdmin): Boolean = when (this) {
        Claim -> admin.canClaim
        Schedule, Offer -> admin.canUpdate
        Accept -> admin.canAccept
    }
}

@Composable
private fun DetourDutyQueue.label(): String = when (this) {
    DetourDutyQueue.Unassigned -> appText("Без ответственного", "Яуаплы кеше юҡ")
    DetourDutyQueue.Due -> appText("Просрочена сверка", "Тикшереү ваҡыты үткән")
    DetourDutyQueue.HandoffToMe -> appText("Переданы мне", "Миңә тапшырылған")
}

@Composable
internal fun DetourDutyQueuePicker(queue: DetourDutyQueue?, onSelect: (DetourDutyQueue?) -> Unit) {
    var expanded by remember { mutableStateOf(false) }
    Box {
        AppButton(
            text = queue?.label() ?: appText("Очереди заездов", "Өҫтәмә инеү сираттары"),
            onClick = { expanded = true },
            style = AppButtonStyle.Secondary,
        )
        DropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
            DropdownMenuItem(
                text = { Text(appText("Обычный список", "Ғәҙәти исемлек"), style = CanonBody, color = CanonText) },
                onClick = { expanded = false; onSelect(null) },
            )
            DetourDutyQueue.entries.forEach { option ->
                DropdownMenuItem(
                    text = { Text(option.label(), style = CanonBody, color = CanonText) },
                    onClick = { expanded = false; onSelect(option) },
                )
            }
        }
    }
}

@Composable
internal fun DetourDutySummary(followup: DetourDutyFollowup, modifier: Modifier = Modifier) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        val responsible = followup.responsibleName.ifBlank { appText("Дежурный", "Дежур кеше") }
        Text(
            if (followup.assigned) appText("Ответственный", "Яуаплы кеше") + " · " + responsible
            else appText("Без ответственного", "Яуаплы кеше юҡ"),
            color = CanonText, style = CanonBodyStrong,
        )
        followup.nextReviewAt?.let {
            Text(
                appText("Следующая сверка", "Киләһе тикшереү") + " · " + dutyTimeLabel(it),
                color = CanonText, style = CanonBody,
            )
        }
        if (followup.delayReason.isNotBlank()) {
            Text(appText("Причина задержки", "Һуңлау сәбәбе"), color = CanonMutedStrong, style = CanonCaption)
            Text(followup.delayReason, color = CanonText, style = CanonBody)
        }
    }
}

@Composable
internal fun AdminDetourDutyBlock(
    followup: DetourDutyFollowup,
    admin: DetourDutyAdmin?,
    enabled: Boolean,
    onOpen: (DetourDutyAction) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
        DetourDutySummary(followup)
        if (admin == null) return@Column
        AnimatedVisibility(visible = admin.offeredToId != null) {
            Text(
                appText("Ожидает принятия передачи", "Тапшырыуҙы ҡабул итеүҙе көтә"),
                color = CanonMutedStrong, style = CanonCaption,
            )
        }
        DetourDutyAction.entries.filter { it.allowed(admin) }.forEach { action ->
            AppButton(action.label(), { onOpen(action) }, style = AppButtonStyle.Secondary, enabled = enabled)
        }
    }
}

private data class DutyDialogError(val message: String, val needsRead: Boolean = false)

@Composable
internal fun AdminDetourDutyDialog(
    initial: DetourDutyUpdate,
    action: DetourDutyAction,
    session: Long,
    onDismiss: () -> Unit,
    onRead: (DetourDutyUpdate) -> Unit,
    onSaved: (DetourDutyUpdate) -> Unit,
) {
    val scope = rememberCoroutineScope()
    val zone = remember { ZoneId.systemDefault() }
    var current by remember { mutableStateOf(initial) }
    var reason by remember { mutableStateOf(initial.followup.delayReason) }
    var nextAt by remember { mutableStateOf(initial.followup.nextReviewAt?.atZoneSameInstant(zone)?.toOffsetDateTime()) }
    var datePicker by remember { mutableStateOf(false) }
    var invalidTime by remember { mutableStateOf(false) }
    var reserveId by remember { mutableStateOf(initial.admin.offeredToId) }
    var reserves by remember { mutableStateOf<Result<List<DetourDutyReserve>>?>(null) }
    var reserveReload by remember { mutableIntStateOf(0) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<DutyDialogError?>(null) }
    var uncertainCommand by remember { mutableStateOf<DetourDutyCommand?>(null) }
    val allowed = action.allowed(current.admin)
    val retryLabel = appText("Повторить проверку", "Тикшереүҙе ҡабатлау")
    val refreshFail = appText("Не удалось обновить разбор. Проверь сеть.", "Тикшереүҙе яңыртып булманы. Селтәрҙе тикшер.")
    val changed = appText("Разбор изменился. Проверь данные и повтори.", "Тикшереү үҙгәрҙе. Мәғлүмәтте тикшереп ҡабатла.")
    val unavailable = appText("Это действие больше недоступно.", "Был ғәмәлде башҡарып булмай.")
    val failed = appText("Не удалось сохранить. Проверь данные и повтори.", "Һаҡлап булманы. Мәғлүмәтте тикшереп ҡабатла.")

    LaunchedEffect(reserveReload, allowed) {
        if (action != DetourDutyAction.Offer || !allowed) return@LaunchedEffect
        reserves = null
        val result = ApiClient.getDetourDutyReserves(current.id, session)
        if (isActive && ApiClient.isCurrentSession(session)) reserves = result
    }

    suspend fun readAfterAttempt(command: DetourDutyCommand, previousRevision: Int) {
        val result = ApiClient.getDetourDuty(current.id, session)
        if (!currentCoroutineContext().isActive || !ApiClient.isCurrentSession(session)) return
        result.onSuccess { fresh ->
            current = fresh
            uncertainCommand = null
            if (command.reflectedIn(fresh, previousRevision)) {
                onSaved(fresh)
            } else {
                onRead(fresh)
                error = DutyDialogError(if (action.allowed(fresh.admin)) changed else unavailable)
                reserveReload++
            }
        }.onFailure {
            error = DutyDialogError(refreshFail, needsRead = true)
        }
    }

    if (datePicker) {
        RideDeparturePicker(
            initialValue = nextAt?.let { formatRideDeparture(it.toLocalDate(), it.toLocalTime()) }.orEmpty(),
            onDismiss = { datePicker = false },
            onConfirm = { value ->
                val local = parseRideDeparture(value)
                val selected = local?.let { reviewOffset(it, zone) }
                invalidTime = selected == null || !selected.toInstant().isAfter(Instant.now())
                if (!invalidTime) nextAt = selected
                datePicker = false
            },
        )
        return
    }

    val command = when (action) {
        DetourDutyAction.Claim -> DetourDutyCommand.Claim
        DetourDutyAction.Accept -> DetourDutyCommand.Accept
        DetourDutyAction.Schedule -> nextAt?.takeIf { !invalidTime && reason.isNotBlank() }
            ?.let { DetourDutyCommand.Schedule(reason.trim(), it) }
        DetourDutyAction.Offer -> reserveId?.takeIf { id -> reserves?.getOrNull()?.any { it.id == id } == true }
            ?.let { DetourDutyCommand.Offer(it) }
    }
    val needsRead = error?.needsRead == true
    val confirmText = when {
        needsRead -> retryLabel
        action == DetourDutyAction.Schedule -> appText("Сохранить сверку", "Тикшереүҙе һаҡлау")
        else -> action.label()
    }

    AlertDialog(
        modifier = Modifier.imePadding(),
        onDismissRequest = { if (!busy) onDismiss() },
        shape = CanonCardShape,
        containerColor = CanonSurface,
        tonalElevation = CanonDepth.flat,
        title = { Text(action.label(), style = CanonHeading, color = CanonText) },
        text = {
            Column(
                modifier = Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(CanonSpace.md),
            ) {
                DetourDutySummary(current.followup)
                if (allowed) when (action) {
                    DetourDutyAction.Schedule -> {
                        OutlinedTextField(
                            value = reason, onValueChange = { reason = it.take(500) }, enabled = !busy,
                            label = { Text(appText("Причина задержки", "Һуңлау сәбәбе"), style = CanonCaption) },
                            modifier = Modifier.fillMaxWidth(), textStyle = CanonBody, shape = CanonFieldShape,
                        )
                        AppButton(
                            text = nextAt?.let { dutyTimeLabel(it, zone) } ?: appText("Выбрать дату и время", "Дата һәм ваҡыт һайлау"),
                            onClick = { datePicker = true },
                            enabled = !busy,
                            style = AppButtonStyle.Secondary,
                        )
                        Text(
                            appText("Часовой пояс устройства", "Ҡоролманың ваҡыт бүлкәте") + " · " + zone.id,
                            color = CanonMutedStrong, style = CanonCaption,
                        )
                        if (invalidTime) Text(
                            appText("Выбери доступное время в будущем.", "Киләсәктәге яраҡлы ваҡытты һайла."),
                            color = CanonRed, style = CanonBody,
                        )
                    }
                    DetourDutyAction.Offer -> DetourDutyReserveChoices(
                        reserves, reserveId, !busy, onRetry = { reserveReload++ }, onSelect = { reserveId = it },
                    )
                    DetourDutyAction.Accept -> Text(
                        appText("Ты станешь ответственным за этот разбор.", "Был тикшереү өсөн һин яуаплы буласаҡһың."),
                        color = CanonText, style = CanonBody,
                    )
                    DetourDutyAction.Claim -> Unit
                }
                AnimatedVisibility(visible = error != null || !allowed) {
                    Text(error?.message ?: unavailable, color = CanonRed, style = CanonBody)
                }
            }
        },
        confirmButton = {
            AppButton(
                text = confirmText,
                fillWidth = false,
                loading = busy,
                enabled = (allowed && command != null) || (needsRead && uncertainCommand != null),
                onClick = {
                    if (busy || !ApiClient.isCurrentSession(session)) return@AppButton
                    val intent = (if (needsRead) uncertainCommand else command) ?: return@AppButton
                    if (!needsRead && intent is DetourDutyCommand.Schedule && !intent.at.toInstant().isAfter(Instant.now())) {
                        invalidTime = true
                        return@AppButton
                    }
                    val revision = current.revision
                    busy = true
                    error = null
                    scope.launch {
                        if (needsRead) {
                            readAfterAttempt(intent, revision)
                        } else {
                            val result = ApiClient.updateDetourDuty(current.id, revision, intent, session)
                            if (!isActive || !ApiClient.isCurrentSession(session)) return@launch
                            result.onSuccess { onSaved(it) }.onFailure { failure ->
                                val refusal = failure as? ApiException
                                if (refusal == null || refusal.status in setOf(401, 403, 409) || refusal.status >= 500) {
                                    uncertainCommand = intent
                                    readAfterAttempt(intent, revision)
                                } else {
                                    error = DutyDialogError(refusal.message ?: failed)
                                }
                            }
                        }
                        if (isActive && ApiClient.isCurrentSession(session)) busy = false
                    }
                },
            )
        },
        dismissButton = {
            TextButton(
                onClick = onDismiss, enabled = !busy, modifier = Modifier.heightIn(min = CanonSpace.huge),
            ) { Text(appText("Закрыть", "Ябыу"), style = CanonBodyStrong, color = CanonText) }
        },
    )
}

@Composable
private fun DetourDutyReserveChoices(
    result: Result<List<DetourDutyReserve>>?,
    selectedId: Int?,
    enabled: Boolean,
    onRetry: () -> Unit,
    onSelect: (Int) -> Unit,
) {
    val choices = result?.getOrNull()
    when {
        result == null -> SkeletonCard(lines = 2)
        result.isFailure -> AppErrorState(onRetry = onRetry)
        choices.isNullOrEmpty() -> Text(
            appText("Нет доступного резервного дежурного.", "Алмаш дежур кеше юҡ."),
            color = CanonMutedStrong, style = CanonBody,
        )
        else -> Column(Modifier.selectableGroup()) {
            Text(
                appText("Выбери резервного дежурного", "Алмаш дежур кешене һайла"),
                style = CanonBodyStrong, color = CanonText, modifier = Modifier.semantics { heading() },
            )
            choices.forEach { reserve ->
                val selected = selectedId == reserve.id
                Row(
                    modifier = Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge)
                        .selectable(selected, enabled = enabled, role = Role.RadioButton, onClick = { onSelect(reserve.id) })
                        .padding(horizontal = CanonSpace.sm),
                    horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    RadioButton(
                        selected = selected, onClick = null, enabled = enabled,
                        colors = RadioButtonDefaults.colors(selectedColor = CanonGreen2, unselectedColor = CanonMutedStrong),
                    )
                    val name = reserve.name.ifBlank { appText("Дежурный", "Дежур кеше") }
                    Text("$name · #${reserve.id}", style = CanonBody, color = CanonText)
                }
            }
        }
    }
}

private fun dutyTimeLabel(at: OffsetDateTime, zone: ZoneId = ZoneId.systemDefault()): String {
    val local = at.atZoneSameInstant(zone)
    val clock = formatRideDeparture(local.toLocalDate(), local.toLocalTime())
    val offset = if (local.offset.id == "Z") "UTC" else "UTC${local.offset.id}"
    return "$clock · $offset"
}

private fun reviewOffset(time: LocalDateTime, zone: ZoneId): OffsetDateTime? =
    zone.rules.getValidOffsets(time).firstOrNull()?.let(time::atOffset)
