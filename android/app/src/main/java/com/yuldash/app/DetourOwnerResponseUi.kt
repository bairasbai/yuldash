package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.DetourCaseOwnerAnswer
import com.yuldash.app.data.DetourOwnerAnswerTarget
import com.yuldash.app.data.DetourOwnerCommand
import com.yuldash.app.data.DetourOwnerEffect
import com.yuldash.app.data.DetourOwnerOutcome
import com.yuldash.app.data.DetourOwnerReceipt
import com.yuldash.app.data.DetourOwnerRecovery
import com.yuldash.app.data.DetourOwnerResponseApi
import com.yuldash.app.data.SavedDetourOwnerAnswer
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

internal class DetourOwnerResponseUi(
    val recoveryKinds: Set<String>,
    val fulfilledKinds: Set<String>,
    val busy: Boolean,
    val actions: @Composable (kind: String, enabled: Boolean) -> Unit,
)

internal data class OwnerResponseFeedback(val receipt: DetourOwnerReceipt? = null, val refusal: String? = null)

internal class DetourOwnerResponseState {
    val draft = mutableStateOf<DetourOwnerAnswerTarget?>(null)
    val pending = mutableStateOf<Map<String, SavedDetourOwnerAnswer>>(emptyMap())
    val feedback = mutableStateOf<Map<String, OwnerResponseFeedback>>(emptyMap())
    val busy = mutableStateOf(false)
    val displayed = mutableSetOf<String>()
}

private enum class OwnerResponseAction { Check, Repeat, Close }

@Composable
internal fun rememberDetourOwnerResponse(
    state: DetourOwnerResponseState,
    bookingId: Int?,
    kinds: Set<String>,
    generation: Long,
    targets: Map<String, DetourOwnerAnswerTarget>,
    isCurrent: () -> Boolean,
    readTarget: suspend (kind: String) -> Result<DetourOwnerAnswerTarget?>,
    onChanged: () -> Unit,
    onOpenIncident: ((Int) -> Unit)? = null,
): DetourOwnerResponseUi {
    val scope = rememberCoroutineScope()
    val available by rememberUpdatedState(targets)
    val active by rememberUpdatedState(isCurrent)
    val loadTarget by rememberUpdatedState(readTarget)
    val refresh by rememberUpdatedState(onChanged)
    val openIncident by rememberUpdatedState(onOpenIncident)
    var draft by state.draft
    var pending by state.pending
    var feedback by state.feedback
    var busy by state.busy
    var loaded by remember(bookingId, kinds, generation) { mutableStateOf(false) }
    var readFailure by remember(bookingId, kinds, generation) { mutableStateOf(false) }
    var loadAttempt by remember { mutableIntStateOf(0) }

    fun current(): Boolean = scope.isActive && ApiClient.isCurrentSession(generation) && active()

    fun observe(ref: SavedDetourOwnerAnswer, result: Result<DetourOwnerRecovery>): Boolean {
        if (!current()) return false
        val update = when (val recovery = result.getOrNull()) {
            is DetourOwnerRecovery.Applied -> OwnerResponseFeedback(receipt = recovery.receipt)
            is DetourOwnerRecovery.Refused -> OwnerResponseFeedback(refusal = recovery.code)
            DetourOwnerRecovery.Unseen -> OwnerResponseFeedback(refusal = "detour_owner_unseen")
            null -> OwnerResponseFeedback(refusal = "detour_owner_check_failed")
        }
        feedback = feedback + (ref.kind to update)
        if (result.isFailure || result.getOrNull() == DetourOwnerRecovery.Unseen) return false
        pending = pending - ref.kind
        state.displayed.add(ref.key)
        return true
    }

    LaunchedEffect(bookingId, kinds, generation, loadAttempt) {
        val id = bookingId ?: return@LaunchedEffect
        if (kinds.isEmpty() || !current()) return@LaunchedEffect
        loaded = false
        readFailure = false
        val saved = DetourOwnerResponseApi.saved(id, kinds, generation)
        if (!current()) return@LaunchedEffect
        val refs = saved.getOrElse { readFailure = true; return@LaunchedEffect }
            .filterNot { it.key in state.displayed }
        pending = pending.filterKeys { it !in kinds } + refs.associateBy { it.kind }
        var needsRefresh = false
        for (ref in refs) {
            if (!current()) return@LaunchedEffect
            if (observe(ref, DetourOwnerResponseApi.check(ref, generation))) needsRefresh = true
        }
        loaded = true
        if (needsRefresh && current()) refresh()
    }

    fun submit(target: DetourOwnerAnswerTarget, outcome: DetourOwnerOutcome, contacted: Boolean) {
        if (!loaded || busy || !current() || pending[target.kind] != null || available[target.kind] != target ||
            (outcome.needsContact && !contacted)) return
        busy = true
        draft = null
        feedback = feedback - target.kind
        scope.launch {
            try {
                val command = DetourOwnerCommand(target, outcome, contacted)
                val prepared = DetourOwnerResponseApi.reserve(command, generation)
                if (!current()) return@launch
                val ref = prepared.getOrElse {
                    feedback = feedback + (target.kind to OwnerResponseFeedback(refusal = "detour_owner_save_failed"))
                    loadAttempt++
                    return@launch
                }
                pending = pending + (target.kind to ref)
                if (available[target.kind] != target) {
                    feedback = feedback + (target.kind to OwnerResponseFeedback(refusal = "detour_owner_stale_intent"))
                    return@launch
                }
                if (observe(ref, DetourOwnerResponseApi.send(ref, command, generation))) refresh()
            } finally {
                busy = false
            }
        }
    }

    fun recover(ref: SavedDetourOwnerAnswer, action: OwnerResponseAction) {
        if (!loaded || busy || !current() || pending[ref.kind]?.key != ref.key) return
        busy = true
        feedback = feedback - ref.kind
        scope.launch {
            try {
                val checked = DetourOwnerResponseApi.check(ref, generation)
                if (!current()) return@launch
                if (checked.getOrNull() != DetourOwnerRecovery.Unseen || action == OwnerResponseAction.Check) {
                    if (observe(ref, checked)) refresh()
                    return@launch
                }
                if (action == OwnerResponseAction.Close) {
                    if (observe(ref, DetourOwnerResponseApi.check(ref, generation, close = true))) refresh()
                    return@launch
                }
                val fresh = loadTarget(ref.kind)
                if (!current()) return@launch
                if (fresh.isFailure) {
                    feedback = feedback + (ref.kind to OwnerResponseFeedback(refusal = "detour_owner_check_failed"))
                    return@launch
                }
                val repeated = ref.repeatWith(fresh.getOrNull())
                if (repeated == null) {
                    feedback = feedback + (ref.kind to OwnerResponseFeedback(refusal = "detour_owner_stale_intent"))
                    refresh()
                    return@launch
                }
                if (observe(ref, DetourOwnerResponseApi.send(ref, repeated, generation))) refresh()
            } finally {
                busy = false
            }
        }
    }

    draft?.takeIf { loaded && current() && available[it.kind] == it }?.let { target ->
        key(target) {
            DetourOwnerResponseDialog(target, onDismiss = { draft = null }) { outcome, contacted ->
                if (draft == target) submit(target, outcome, contacted)
            }
        }
    }

    val fulfilled = feedback.filterValues { it.receipt?.effect == DetourOwnerEffect.Fulfilled }.keys
    return DetourOwnerResponseUi(feedback.keys + pending.keys, fulfilled, busy) { kind, enabled ->
        val target = targets[kind]
        val update = feedback[kind]
        val ref = pending[kind]
        val canRepeat = ref?.repeatWith(target) != null
        if (update != null) {
            val receipt = update.receipt
            val message = if (receipt != null) detourOwnerEffectText(receipt.effect) else detourOwnerRefusalText(update.refusal)
            Text(message, style = CanonBody, color = CanonText, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
            val callback = openIncident
            val incidentId = receipt?.incidentId
            if (incidentId != null && callback != null) {
                AppButton(
                    text = appText("Открыть обращение", "Мөрәжәғәтте асыу"),
                    onClick = { if (current()) callback(incidentId) },
                    style = AppButtonStyle.Secondary, enabled = enabled,
                )
            }
        }
        if (readFailure) {
            Text(appText("Не получилось открыть сохранённый запрос.", "Һаҡланған һорауҙы асып булманы."),
                style = CanonBody, color = CanonText)
            AppButton(text = appText("Повторить", "Ҡабатлау"), onClick = { loadAttempt++ },
                style = AppButtonStyle.Secondary, enabled = enabled)
        } else if (!loaded && (ref != null || target != null)) {
            Text(appText("Проверяем ответ…", "Яуапты тикшерәбеҙ…"), style = CanonBody, color = CanonMuted)
        } else if (ref != null) {
            if (target != null && !canRepeat && update?.refusal != "detour_owner_stale_intent") Text(
                detourOwnerRefusalText("detour_owner_stale_intent"), style = CanonBody, color = CanonText,
            )
            AppButton(
                text = appText("Проверить результат", "Һөҙөмтәне тикшереү"),
                onClick = { recover(ref, OwnerResponseAction.Check) },
                style = AppButtonStyle.Secondary, enabled = enabled && loaded && !busy, loading = busy,
            )
            if (canRepeat) AppButton(
                text = appText("Повторить отправку", "Яңынан ебәреү"),
                onClick = { recover(ref, OwnerResponseAction.Repeat) },
                style = AppButtonStyle.Secondary, enabled = enabled && loaded && !busy,
            )
            AppButton(
                text = appText("Закрыть запрос", "Һорауҙы ябыу"),
                onClick = { recover(ref, OwnerResponseAction.Close) },
                style = AppButtonStyle.Secondary, enabled = enabled && loaded && !busy,
            )
        } else if (target != null) {
            AppButton(
                text = appText("Ответить за пассажира", "Юлсы өсөн яуап биреү") + " · " + detourOwnerKindText(kind),
                onClick = { if (loaded && current() && !busy && pending[kind] == null) draft = target },
                style = AppButtonStyle.Secondary, enabled = enabled && loaded && !busy,
            )
        }
    }
}

@Composable
private fun DetourOwnerResponseDialog(
    target: DetourOwnerAnswerTarget,
    onDismiss: () -> Unit,
    onSend: (DetourOwnerOutcome, Boolean) -> Unit,
) {
    var answer by remember { mutableStateOf<DetourOwnerOutcome?>(null) }
    var contacted by remember { mutableStateOf(false) }
    val selected = answer
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = CanonSurface,
        shape = CanonCardShape,
        title = { Text(appText("Как прошёл заезд?", "Өҫтәмә инеү нисек үтте?"), style = CanonHeading, color = CanonText) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                Text(detourOwnerKindText(target.kind), style = CanonBodyStrong, color = CanonText)
                if (target.detourRevision != null) Text(
                    appText("Ответ прочитает дежурный, который разбирает обращение.", "Яуапты мөрәжәғәтте ҡараған дежур уҡыр."),
                    style = CanonBody, color = CanonMuted,
                )
                Column(Modifier.selectableGroup()) {
                    DetourOwnerOutcome.entries.forEach { option ->
                        val enabled = option != DetourOwnerOutcome.CannotVerify || target.ownerResponseVersion == 0
                        Row(
                            Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge).selectable(
                                selected = selected == option, enabled = enabled, role = Role.RadioButton,
                                onClick = { answer = option; contacted = false },
                            ),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            RadioButton(selected = selected == option, onClick = null, enabled = enabled)
                            Text(detourOwnerOutcomeText(option), style = CanonBody, color = if (enabled) CanonText else CanonMuted)
                        }
                    }
                }
                if (selected?.needsContact == true) {
                    Row(
                        Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge).toggleable(
                            value = contacted, role = Role.Checkbox, onValueChange = { contacted = it },
                        ),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Checkbox(checked = contacted, onCheckedChange = null)
                        Text(appText("Я связался с пассажиром", "Юлсы менән бәйләнешкә индем"), style = CanonBody, color = CanonText)
                    }
                }
            }
        },
        confirmButton = {
            AppButton(
                text = appText("Отправить ответ", "Яуап ебәрергә"),
                onClick = { selected?.let { onSend(it, contacted) } },
                enabled = selected != null && (!selected.needsContact || contacted), fillWidth = false,
            )
        },
        dismissButton = {
            AppButton(
                text = appText("Назад", "Артҡа"), onClick = onDismiss,
                style = AppButtonStyle.Secondary, fillWidth = false,
            )
        },
    )
}

@Composable
internal fun DetourCaseOwnerAnswerText(answer: DetourCaseOwnerAnswer) {
    Text(appText("Ответ заказчика", "Заказ биреүсенең яуабы"), style = CanonBodyStrong, color = CanonText)
    Text(detourOwnerOutcomeText(answer.outcome), style = CanonBody, color = CanonText)
    if (answer.contactClaimed) Text(
        appText("Заказчик сообщил, что связался с пассажиром.", "Заказ биреүсе юлсы менән бәйләнешкә инеүен хәбәр итте."),
        style = CanonCaption, color = CanonMuted,
    )
    Text(formatDepart(answer.respondedAt), style = CanonCaption, color = CanonMuted)
}

@Composable
internal fun detourOwnerKindText(kind: String): String = if (kind == "pickup") appText("Посадка", "Ултырыу")
    else appText("Высадка", "Төшөү")

@Composable
private fun detourOwnerOutcomeText(outcome: DetourOwnerOutcome): String = when (outcome) {
    DetourOwnerOutcome.Fulfilled -> appText("Заезд выполнен", "Өҫтәмә инеү үтәлде")
    DetourOwnerOutcome.NotFulfilled -> appText("Заезд не выполнен", "Өҫтәмә инеү үтәлмәне")
    DetourOwnerOutcome.CannotVerify -> appText("Пока не могу проверить", "Әлегә тикшерә алмайым")
}

@Composable
private fun detourOwnerEffectText(effect: DetourOwnerEffect): String = when (effect) {
    DetourOwnerEffect.Fulfilled -> appText("Выполнение подтверждено", "Үтәлеүе раҫланды")
    DetourOwnerEffect.Recorded -> appText("Ответ сохранён. Заезд ждёт подтверждения.", "Яуап һаҡланды. Өҫтәмә инеү раҫлауҙы көтә.")
    DetourOwnerEffect.UnderReview -> appText("Ответ передан на разбор. Решение примет дежурный.",
        "Яуап тикшереүгә тапшырылды. Ҡарарҙы дежур ҡабул итер.")
}

@Composable
private fun detourOwnerRefusalText(code: String?): String = when (code) {
    "detour_owner_case_decided" -> appText("По обращению уже есть решение. Его можно обжаловать.",
        "Мөрәжәғәт буйынса ҡарар бар. Уға ялыу биреп була.")
    "detour_owner_response_closed" -> appText("Ответ уже сохранён.", "Яуап һаҡланған инде.")
    "detour_owner_unseen" -> appText("Результат пока неизвестен.", "Һөҙөмтә әлегә билдәһеҙ.")
    "detour_owner_stale_intent" -> appText("Сведения о заезде изменились. Закрой прежний запрос, чтобы ответить заново.",
        "Өҫтәмә инеү мәғлүмәттәре үҙгәрҙе. Яңынан яуап бирер өсөн элекке һорауҙы яп.")
    "detour_owner_check_failed" -> appText("Не получилось проверить ответ. Проверь сеть и повтори.",
        "Яуапты тикшереп булманы. Селтәрҙе тикшереп ҡабатла.")
    "detour_owner_save_failed" -> appText("Не получилось сохранить запрос. Повтори попытку.",
        "Һорауҙы һаҡлап булманы. Ҡабатлап ҡара.")
    "idempotency_result_gone" -> appText("Результат больше недоступен.", "Һөҙөмтә бүтән асыҡ түгел.")
    "idempotency_closed_no_effect" -> appText("Запрос закрыт без выполнения.", "Һорау башҡарылмайынса ябылды.")
    "detour_owner_response_changed" -> appText("Условия заезда изменились. Посмотри их ещё раз.",
        "Өҫтәмә инеү шарттары үҙгәрҙе. Уларҙы тағы ҡара.")
    else -> appText("Ответ сейчас недоступен. Открой сведения о заезде ещё раз.",
        "Яуап әлегә асыҡ түгел. Өҫтәмә инеү мәғлүмәттәрен яңынан ас.")
}
