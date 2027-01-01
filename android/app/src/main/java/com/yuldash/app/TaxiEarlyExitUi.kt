package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.TaxiEarlyExitAction
import com.yuldash.app.data.TaxiEarlyExitAttempt
import com.yuldash.app.data.TaxiEarlyExitState
import com.yuldash.app.data.TaxiPassengerEarlyExitReason
import com.yuldash.app.data.postTaxiEarlyExit
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

internal val InstantOrderDto.hasPendingEarlyExit: Boolean
    get() = earlyExit?.state == TaxiEarlyExitState.Pending

internal val InstantOrderDto.hasPassengerEarlyExit: Boolean
    get() = earlyFinishReason == TaxiPassengerEarlyExitReason

internal class TaxiEarlyExitReview {
    var sending by mutableStateOf(false)
    var needsRead by mutableStateOf<TaxiEarlyExitAttempt?>(null)
    var failed by mutableStateOf(false)
    val locked: Boolean get() = sending || needsRead != null
}

@Composable
internal fun rememberTaxiEarlyExitReview(order: InstantOrderDto, generation: Long): TaxiEarlyExitReview =
    remember(order.id, order.role, order.driverId, order.passengerId, order.reassigns, order.boardingRevision, generation) {
        TaxiEarlyExitReview()
    }

@Composable
internal fun TaxiEarlyFinishReasonNote(reason: String) {
    if (reason != TaxiPassengerEarlyExitReason) {
        TaxiBreakdownReasonNote(reason)
    } else {
        Text(
            appText(
                "Поездка завершена досрочно по просьбе пассажира.",
                "Юлсы үтенесе буйынса сәфәр иртәрәк тамамланды.",
            ),
            modifier = Modifier.fillMaxWidth(),
            style = CanonBodyStrong,
            color = CanonText,
        )
    }
}

@Composable
internal fun TaxiEarlyExitActions(
    order: InstantOrderDto,
    generation: Long,
    review: TaxiEarlyExitReview,
    enabled: Boolean,
    current: () -> Boolean,
    onOrder: (InstantOrderDto) -> Unit,
) {
    val exit = order.earlyExit ?: return
    if (order.status != "onboard" || order.boardingDisputeId != null ||
        order.role !in setOf("passenger", "driver")
    ) return
    val scope = rememberCoroutineScope()
    val latest by rememberUpdatedState(order)
    val isCurrent by rememberUpdatedState(current)
    val canAct by rememberUpdatedState(enabled)
    val update by rememberUpdatedState(onOrder)
    var confirm by remember(order.id, generation, order.boardingRevision, order.reassigns, exit.version) {
        mutableStateOf(false)
    }
    val isPassenger = order.role == "passenger"
    val pending = exit.state == TaxiEarlyExitState.Pending
    val verifyText = appText("Проверить статус поездки", "Сәфәр торошон тикшерергә")
    val confirmText = appText("Подтвердить высадку", "Төшөүҙе раҫларға")

    fun ownsCurrent(attempt: TaxiEarlyExitAttempt): Boolean {
        val user = ApiClient.myUserId() ?: return false
        val owned = when (latest.role) {
            "passenger" -> latest.passengerId == null || latest.passengerId == user
            "driver" -> latest.driverId == user
            else -> false
        }
        return scope.isActive && ApiClient.isCurrentSession(generation) && isCurrent() &&
            owned && attempt.sameAssignment(latest) && latest.status == "onboard"
    }

    LaunchedEffect(order, review.needsRead, review.sending) {
        val read = review.needsRead ?: return@LaunchedEffect
        if (!review.sending && ownsCurrent(read) && read.wasApplied(order)) {
            review.needsRead = null
            review.failed = false
        }
    }

    fun run(attempt: TaxiEarlyExitAttempt, readOnly: Boolean) {
        if (!canAct || review.sending || !ownsCurrent(attempt)) return
        if (!readOnly && (review.needsRead != null || !attempt.canSend(latest))) return
        review.sending = true
        review.failed = false
        review.needsRead = attempt
        scope.launch {
            try {
                if (!readOnly) {
                    val reply = ApiClient.postTaxiEarlyExit(attempt, generation) {
                        canAct && ownsCurrent(attempt) && attempt.canSend(latest)
                    }.getOrNull()
                    if (!isActive || !ownsCurrent(attempt)) return@launch
                    if (reply != null && reply.canReplaceTaxiOrder(latest)) {
                        review.needsRead = null
                        update(reply)
                        return@launch
                    }
                }
                val fresh = ApiClient.getInstantOrder(attempt.order.id, generation, freshRead = true).getOrNull()
                if (!isActive || !ownsCurrent(attempt)) return@launch
                if (fresh != null && attempt.sameAssignment(fresh) && fresh.canReplaceTaxiOrder(latest) &&
                    fresh.earlyExit != null && (fresh.status == "onboard" || fresh.isTerminal)
                ) {
                    review.needsRead = null
                    review.failed = fresh.status == "onboard" && !attempt.wasApplied(fresh)
                    update(fresh)
                } else {
                    review.failed = true
                }
            } finally {
                review.sending = false
            }
        }
    }

    if (!isPassenger && !pending && !review.locked && !review.failed) return
    Surface(color = CanonBg, shape = CanonItemShape, modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(CanonSpace.md), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            when {
                review.sending -> Text(
                    appText("Уточняем состояние поездки…", "Сәфәр торошон асыҡлайбыҙ…"),
                    style = CanonCaption, color = CanonMutedStrong,
                )
                review.needsRead != null -> Text(
                    appText("Уточняем состояние поездки. Проверь связь.", "Сәфәр торошон асыҡлайбыҙ. Бәйләнеште тикшер."),
                    style = CanonCaption, color = CanonMutedStrong,
                )
                review.failed -> Text(
                    appText("Не получилось подтвердить действие.", "Ғәмәлде раҫлап булманы."),
                    style = CanonCaption, color = CanonRed,
                )
                pending -> Text(
                    if (isPassenger) appText("Ждём подтверждения водителя", "Йөрөтөүсе раҫлауын көтәбеҙ")
                    else appText("Пассажир просит закончить поездку раньше", "Юлсы сәфәрҙе иртәрәк тамамлауҙы һорай"),
                    style = CanonBodyStrong, color = CanonText,
                )
                exit.state == TaxiEarlyExitState.Declined -> Text(
                    appText("Водитель не подтвердил просьбу. Поездка продолжается.",
                        "Йөрөтөүсе үтенесте раҫламаны. Сәфәр дауам итә."),
                    style = CanonCaption, color = CanonMutedStrong,
                )
                exit.state == TaxiEarlyExitState.RouteChanged -> Text(
                    appText("Маршрут изменился. Можно попросить ещё раз.", "Маршрут үҙгәрҙе. Яңынан һорап була."),
                    style = CanonCaption, color = CanonMutedStrong,
                )
            }
            val outstanding = review.needsRead
            if (outstanding != null) {
                AppButton(verifyText, onClick = { run(outstanding, readOnly = true) },
                    enabled = enabled && !review.sending, style = AppButtonStyle.Secondary)
            } else if (isPassenger) {
                val action = if (pending) TaxiEarlyExitAction.Withdraw else TaxiEarlyExitAction.Request
                if (action.isAvailable(order)) AppButton(
                    text = if (pending) appText("Отозвать просьбу", "Үтенесте кире алырға")
                    else appText("Попросить закончить поездку", "Сәфәрҙе тамамлауҙы һорарға"),
                    onClick = { run(TaxiEarlyExitAttempt(order, action), readOnly = false) },
                    enabled = enabled && !review.sending, style = AppButtonStyle.Secondary,
                )
            } else if (pending) {
                AppButton(confirmText, onClick = { confirm = true },
                    enabled = enabled && !review.sending, style = AppButtonStyle.Primary)
                AppButton(
                    appText("Отклонить просьбу", "Үтенесте кире ҡағырға"),
                    onClick = { run(TaxiEarlyExitAttempt(order, TaxiEarlyExitAction.Decline), readOnly = false) },
                    enabled = enabled && !review.sending, style = AppButtonStyle.Secondary,
                )
            }
        }
    }
    if (confirm && pending && enabled && !review.locked) {
        AlertDialog(
            onDismissRequest = { confirm = false },
            title = { Text(appText("Пассажир уже вышел?", "Юлсы төштөмө?"), style = CanonTitle) },
            containerColor = CanonSurface,
            titleContentColor = CanonText,
            confirmButton = {
                TextButton(onClick = {
                    confirm = false
                    run(TaxiEarlyExitAttempt(order, TaxiEarlyExitAction.Confirm), readOnly = false)
                }) { Text(confirmText, color = CanonGreen2) }
            },
            dismissButton = {
                TextButton(onClick = { confirm = false }) {
                    Text(appText("Назад", "Артҡа"), color = CanonText)
                }
            },
        )
    }
}
