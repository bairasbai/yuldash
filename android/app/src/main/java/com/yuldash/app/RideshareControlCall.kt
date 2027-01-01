package com.yuldash.app

import android.content.Intent
import android.net.Uri
import android.os.SystemClock
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.BoardingApi
import com.yuldash.app.data.ControlCallAttempt
import com.yuldash.app.data.ControlCallProblem
import com.yuldash.app.data.ControlCallRecovery
import com.yuldash.app.data.ControlCallRecoveryResult
import com.yuldash.app.data.NoShowTerms
import com.yuldash.app.data.afterRefusal
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
internal fun rememberControlCallOpen(eligibleAt: Long?): Boolean {
    var open by remember(eligibleAt) { mutableStateOf(eligibleAt != null && SystemClock.elapsedRealtime() >= eligibleAt) }
    LaunchedEffect(eligibleAt) {
        if (eligibleAt != null && !open) {
            delay((eligibleAt - SystemClock.elapsedRealtime()).coerceAtLeast(0))
            open = true
        }
    }
    return open
}

@Composable
internal fun ControlCallAction(
    bookingId: Int,
    terms: NoShowTerms?,
    blocked: Boolean,
    onTerms: (NoShowTerms) -> Unit,
    isCurrent: () -> Boolean = { true },
    launchDialer: ((String) -> Boolean)? = null,
    canDial: () -> Boolean = { true },
    expectedOwner: Long? = null,
    onHoldNoShow: (Boolean) -> Unit = {},
    resumeContinuationOnly: Boolean = false,
    openedDialEpoch: MutableState<Int?>? = null,
) {
    val presentation = rememberControlCallPresentation(
        bookingId, terms, blocked, onTerms, isCurrent, launchDialer, canDial,
        expectedOwner, resumeContinuationOnly, openedDialEpoch,
    )
    SideEffect { onHoldNoShow(presentation.holdNoShow) }
    presentation.content()
}

private class ControlCallPresentation(
    val holdNoShow: Boolean,
    val content: @Composable () -> Unit,
)

@Composable
private fun rememberControlCallPresentation(
    bookingId: Int,
    terms: NoShowTerms?,
    blocked: Boolean,
    onTerms: (NoShowTerms) -> Unit,
    isCurrent: () -> Boolean,
    launchDialer: ((String) -> Boolean)? = null,
    canDial: () -> Boolean = { true },
    expectedOwner: Long? = null,
    resumeContinuationOnly: Boolean = false,
    openedDialEpoch: MutableState<Int?>? = null,
    liveAccess: Boolean = true,
): ControlCallPresentation {
    val call = terms?.controlCall
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val owner by ApiClient.sessionChanges.collectAsState()
    val hasLiveAccess by rememberUpdatedState(liveAccess)
    val currentScreen by rememberUpdatedState(isCurrent)
    val dialAllowed by rememberUpdatedState(canDial)
    val latestCall by rememberUpdatedState(call)
    val updateTerms by rememberUpdatedState(onTerms)
    val server = ApiClient.apiBase()
    val recovery = remember(context.applicationContext, bookingId, owner, server) {
        var account: Int? = null
        ApiClient.runIfCurrentSession(owner) { account = ApiClient.myUserId()?.takeIf { it > 0 } }
        account?.let { ControlCallRecovery(context.applicationContext, bookingId, owner, server, it) }
    }
    val epoch = call?.epoch
    val opens = rememberControlCallOpen(call?.eligibleAtElapsedMs)
    val allowsContact by rememberUpdatedState(!blocked && opens && terms?.needsArriving == false)
    val dialedEpoch = openedDialEpoch ?: remember(bookingId, epoch, owner, server) { mutableStateOf<Int?>(null) }
    val dialed = epoch != null && dialedEpoch.value == epoch
    var working by remember(recovery, epoch) { mutableStateOf(false) }
    var inspected by remember(recovery, epoch) { mutableStateOf(false) }
    var local by remember(recovery, epoch) { mutableStateOf<ControlCallAttempt?>(null) }
    var resolved by remember(recovery, epoch) { mutableStateOf(false) }
    var problem by remember(recovery, epoch) { mutableStateOf<ControlCallProblem?>(null) }
    var contactFailure by remember(recovery, epoch) { mutableStateOf(false) }
    val contactError = appText("Не удалось открыть контакт. Попробуй ещё раз.", "Бәйләнеште асып булманы. Ҡабатлап ҡара.")
    fun stillCurrent() = hasLiveAccess && currentScreen() && ApiClient.isCurrentSession(owner) && ApiClient.apiBase() == server &&
        latestCall?.epoch == epoch && (expectedOwner == null || expectedOwner == owner)
    fun canOpenContact() = stillCurrent() && allowsContact && dialAllowed() &&
        latestCall?.let { !it.started && !it.reviewPending } == true
    suspend fun inspect(): Boolean {
        if (!stillCurrent()) return false
        val stored = recovery?.attempt()
        if (!stillCurrent()) return false
        val available = stored?.isSuccess == true
        if (available) local = stored?.getOrNull() else problem = ControlCallProblem.Storage
        inspected = available
        return available
    }
    suspend fun apply(result: ControlCallRecoveryResult) {
        if (!inspect()) return
        if (local != null || result.resolved || result.terms?.controlCall?.started == true ||
            result.terms?.controlCall?.reviewPending == true
        ) {
            dialedEpoch.value = null
        }
        problem = result.problem
        resolved = result.resolved
        result.terms?.let(updateTerms)
    }
    suspend fun checkOnServer(continueTrip: Boolean) {
        val flow = recovery ?: return
        working = true
        problem = null
        try {
            if (inspect()) apply(flow.reconcile(call, continueTrip, ::stillCurrent))
        } finally {
            working = false
        }
    }
    val current = stillCurrent()
    LaunchedEffect(recovery, epoch, call?.reviewPending, call?.started, resumeContinuationOnly, current) {
        if (!current) {
            inspected = false
            return@LaunchedEffect
        }
        if (!inspect()) return@LaunchedEffect
        val savedContinuation = local?.continued == true
        val ordinaryRecovery = !resumeContinuationOnly && (local != null || call?.reviewPending == true)
        if (savedContinuation || ordinaryRecovery) checkOnServer(false)
    }
    val holdNoShow = !current || !inspected || working || resolved || call?.reviewPending == true || local?.continued == true
    val content: @Composable () -> Unit = render@{
        if (!current || (call == null && local == null && !resolved)) return@render
        if (resumeContinuationOnly && local?.continued != true) return@render
        val reviewResolved = resolved || local?.resolved == true
        if (call?.started == true && !call.reviewPending && problem == null && local?.continued != true) return@render
        val waitingForReview = local != null || call?.reviewPending == true
        val callable = !reviewResolved && inspected && opens && !blocked && !working && epoch != null
        Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            if ((waitingForReview || reviewResolved) && !(reviewResolved && problem == ControlCallProblem.Changed)) {
                Text(
                    when {
                        reviewResolved -> appText("Сверка контрольного звонка завершена.", "Шылтыратыуҙы тикшереү тамамланды.")
                        resumeContinuationOnly && call?.reviewContinued == true -> appText(
                            "Продолжение записано в дело о посадке.",
                            "Юлды дауам итеү ултырыу эшенә теркәлде.",
                        )
                        resumeContinuationOnly -> appText(
                            "Отметка о продолжении сохранена на телефоне и ждёт связи.",
                            "Юлды дауам итеү билдәһе телефонда һаҡланды һәм селтәр көтә.",
                        )
                        call?.reviewContinued == true -> appText(
                            "Поездку можно продолжить с остальными. Место пассажира сохранено, звонок на сверке.",
                            "Башҡа юлсылар менән юлды дауам итергә була. Юлсының урыны һаҡланды, шылтыратыу тикшерелә.",
                        )
                        local?.continued == true -> appText(
                            "Можно продолжить с остальными. Отметка ждёт связи, место за пассажиром.",
                            "Башҡа юлсылар менән юлды дауам итеп була. Билдә селтәр көтә, урын юлсыла ҡала.",
                        )
                        call?.reviewPending == true -> appText(
                            "Звонок на сверке. Место пассажира сохраняется.",
                            "Шылтыратыу тикшерелә. Юлсының урыны һаҡлана.",
                        )
                        else -> appText(
                            "Попытка звонка сохранена на телефоне. Нужна сверка. Место пассажира сохраняется.",
                            "Шылтыратырға тырышыу телефонда һаҡланды. Тикшереү кәрәк. Юлсының урыны һаҡлана.",
                        )
                    },
                    style = CanonBody, color = CanonText,
                )
                if (!resumeContinuationOnly && !reviewResolved && call?.reviewContinued != true && local?.continued != true) AppButton(
                    text = appText("Продолжить с остальными", "Башҡа юлсылар менән дауам итергә"),
                    onClick = { if (!working) scope.launch { checkOnServer(true) } },
                    modifier = Modifier.testTag("rideshareContinueControlCall"), enabled = inspected && !working,
                )
            } else if (call != null && !call.started && (dialAllowed() || dialed)) {
                val from = call.opensAt?.let(::formatDepart).orEmpty()
                Text(
                    if (!opens && from.isNotBlank()) appText("Контрольный звонок с $from.", "Тикшереү шылтыратыуы $from ваҡытынан.")
                    else appText("После звонка подтверди попытку.", "Шылтыратҡандан һуң тырышыуҙы раҫла."),
                    style = CanonBody, color = CanonText,
                )
                AppButton(
                    text = appText("Контрольный звонок", "Тикшереү шылтыратыуы"),
                    onClick = {
                        if (!callable || working || !canOpenContact()) return@AppButton
                        working = true
                        contactFailure = false
                        scope.launch {
                            try {
                                val details = ApiClient.getBookingDetails(bookingId, owner).getOrElse {
                                    if (canOpenContact()) contactFailure = true
                                    return@launch
                                }
                                if (!canOpenContact()) return@launch
                                val phone = if (details.minorPassenger) details.minorGuardianPhone else details.passengerPhone
                                val number = phone.filter { it in '0'..'9' || it == '+' }
                                if (details.bookingId != bookingId || details.role != "driver" ||
                                    details.status != "confirmed" || !details.contactUnlocked ||
                                    !number.matches(Regex("[+]?[0-9]{7,15}"))) {
                                    contactFailure = true
                                    return@launch
                                }
                                val fresh = BoardingApi.readControlCall(bookingId, owner).getOrElse {
                                    if (canOpenContact()) contactFailure = true
                                    return@launch
                                }
                                if (!canOpenContact()) return@launch
                                val freshCall = fresh.terms.controlCall
                                if (!fresh.confirmedDriver || fresh.epoch != epoch || fresh.terms.needsArriving ||
                                    freshCall == null || freshCall.started || freshCall.reviewPending ||
                                    freshCall.eligibleAtElapsedMs?.let { it <= SystemClock.elapsedRealtime() } != true) {
                                    contactFailure = true
                                    return@launch
                                }
                                val opened = launchDialer?.invoke(number) ?: runCatching {
                                    context.startActivity(Intent(Intent.ACTION_DIAL, Uri.fromParts("tel", number, null)))
                                }.isSuccess
                                dialedEpoch.value = epoch.takeIf { opened }
                                if (!opened) contactFailure = true
                            } finally {
                                working = false
                            }
                        }
                    },
                    modifier = Modifier.testTag("rideshareControlCall"), style = AppButtonStyle.Secondary, enabled = callable && dialAllowed(),
                )
                if (dialed) AppButton(
                    text = appText("Подтвердить попытку звонка", "Шылтыратырға тырышыуҙы раҫлау"),
                    onClick = {
                        val capturedEpoch = epoch ?: return@AppButton
                        val flow = recovery ?: return@AppButton
                        if (!callable || working || !stillCurrent()) return@AppButton
                        working = true
                        problem = null
                        contactFailure = false
                        scope.launch {
                            try {
                                apply(flow.confirm(capturedEpoch, ::stillCurrent))
                            } finally {
                                working = false
                            }
                        }
                    },
                    modifier = Modifier.testTag("rideshareConfirmControlCall"), enabled = callable, loading = working,
                )
            }
            val message = when (problem) {
                ControlCallProblem.Storage -> appText(
                    "Не удалось прочитать или сохранить отметку на телефоне. Попробуй ещё раз.",
                    "Телефондағы билдәне уҡып йәки һаҡлап булманы. Ҡабатлап ҡара.",
                )
                ControlCallProblem.Connection -> appText(
                    "Не удалось сверить звонок с сервером. Попробуй, когда появится связь.",
                    "Шылтыратыуҙы сервер аша тикшереп булманы. Бәйләнеш булғас, ҡабатлап ҡара.",
                )
                ControlCallProblem.Changed -> appText(
                    "Условия брони изменились. Проверь актуальный статус.",
                    "Бронь шарттары үҙгәрҙе. Хәҙерге торошон тикшер.",
                )
                null -> contactError.takeIf { contactFailure }
            }
            if (message != null) Text(message, style = CanonBody, color = CanonRed)
            if (problem == ControlCallProblem.Storage || (waitingForReview && !reviewResolved && call?.reviewContinued != true)) {
                AppButton(
                    text = appText("Проверить ещё раз", "Тағы бер тапҡыр тикшерергә"),
                    onClick = { if (!working) scope.launch { checkOnServer(false) } },
                    modifier = Modifier.testTag("rideshareRetryControlCall"), style = AppButtonStyle.Secondary,
                    enabled = !working && recovery != null, loading = working,
                )
            }
        }
    }
    return ControlCallPresentation(holdNoShow, content)
}

internal class ActiveControlCallContent(
    val item: @Composable () -> Unit,
    val confirmation: (@Composable () -> Unit)? = null,
)

// The trip screen owns the inspection and the confirmation while the action scrolls with the list.
@Composable
internal fun rememberActiveControlCallContent(
    bookingId: Int?,
    bookingStatus: String,
    initial: NoShowTerms?,
    decisions: DriverDecisionUi?,
    isCurrent: () -> Boolean,
    owner: Long,
    liveAccess: Boolean,
    openedDialEpoch: MutableState<Int?>? = null,
    onNoShow: () -> Unit,
): ActiveControlCallContent? {
    val id = bookingId ?: return null
    if (bookingStatus == "onboard") {
        return ActiveControlCallContent(item = {
            OfflineControlCallRecovery(id, owner, isCurrent, onServerReached = {}, resumeContinuationOnly = true)
        })
    }
    val initialCall = initial?.controlCall
    var terms by remember(id, owner, initialCall?.epoch, initialCall?.started, initialCall?.reviewPending,
        initialCall?.reviewContinued, initial?.noShowAt, initial?.needsArriving) { mutableStateOf(initial) }
    val currentTerms = terms
    val control = currentTerms?.controlCall
    val blocked = decisions?.blocked?.invoke(id) == true
    val presentation = rememberControlCallPresentation(
        id, currentTerms, blocked || currentTerms?.needsArriving == true, { terms = it },
        isCurrent, canDial = isCurrent, expectedOwner = owner, openedDialEpoch = openedDialEpoch,
        liveAccess = liveAccess,
    )
    val open = if (control?.started == true) rememberControlCallOpen(control.eligibleAtElapsedMs) else false
    val noShow = if (
        decisions != null && liveAccess && isCurrent() && currentTerms?.needsArriving == false &&
        control?.started == true && !control.reviewPending && !presentation.holdNoShow
    ) {
        val server = ApiClient.apiBase()
        key(id, owner, server, control.epoch) {
            rememberNoShowPresentation(
                bookingId = id,
                send = { decisions.noShow(id) },
                onSent = onNoShow,
                onBoarded = {},
                locked = blocked || !open,
                onRefused = { failure -> currentTerms.afterRefusal(failure.detailCode, failure.detail)?.let { terms = it } },
                canSubmit = {
                    isCurrent() && ApiClient.isCurrentSession(owner) && ApiClient.apiBase() == server && !decisions.blocked(id)
                },
            )
        }
    } else null
    return ActiveControlCallContent(
        item = {
            presentation.content()
            if (noShow != null) Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                noShow.button()
                if (!open) NoShowWaitNote(currentTerms?.noShowAt)
            }
        },
        confirmation = noShow?.confirmation,
    )
}

/** A local, account-scoped attempt is required before this can render or ask the server. */
@Composable
internal fun OfflineControlCallRecovery(
    bookingId: Int,
    owner: Long,
    isCurrent: () -> Boolean,
    onServerReached: () -> Unit,
    resumeContinuationOnly: Boolean = false,
) {
    var terms by remember(bookingId, owner) { mutableStateOf<NoShowTerms?>(null) }
    ControlCallAction(bookingId, terms, blocked = true, onTerms = {
        terms = it
        if (it.controlCall?.let { call -> call.started && !call.reviewPending } == true) onServerReached()
    }, isCurrent = isCurrent, canDial = { false }, expectedOwner = owner, resumeContinuationOnly = resumeContinuationOnly)
}
