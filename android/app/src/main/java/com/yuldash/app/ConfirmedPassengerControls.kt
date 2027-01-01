package com.yuldash.app

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.constrainHeight
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.BookingDecisionOutcome
import com.yuldash.app.data.NoShowTerms
import com.yuldash.app.data.afterRefusal
import kotlinx.coroutines.CoroutineScope

/** Что стоит справа от «Сел» у подтверждённого пассажира. */
internal enum class NoShowSlot { Arriving, Waiting, Ready }

/**
 * Решение без часов и сети: поездка с остановками ждёт «Подъезжаю» — «Подъезжаю»; срок не наступил —
 * неактивная «Не пришёл» и подпись «можно отметить с …»; наступил или его нет — «Не пришёл».
 */
internal fun noShowSlot(needsArriving: Boolean, open: Boolean): NoShowSlot = when {
    needsArriving -> NoShowSlot.Arriving
    open -> NoShowSlot.Ready
    else -> NoShowSlot.Waiting
}

/** «Сел» сохраняет ширину при смене действий справа. Сроки берём из ответов сервера. */
@Composable
internal fun ConfirmedPassengerControls(
    bookingId: Int,
    noShowAt: String?,
    noShowNeedsArriving: Boolean,
    arrivingOpensAt: String?,
    initialNoShowTerms: NoShowTerms?,
    marking: Boolean,
    blocked: Boolean,
    isCurrent: () -> Boolean,
    onMark: () -> Unit,
    onNoShow: suspend () -> Result<BookingDecisionOutcome>,
    onNoShowSent: () -> Unit,
    onBoarded: (undoSec: Int) -> Unit,
    meetingVersion: Int? = null,
    boardingOwner: Long,
    boardingScope: CoroutineScope,
    boardingActions: DriverCabinetBoardingActions,
    onArrivalChanged: () -> Unit,
) {
    var terms by remember(bookingId, boardingOwner, meetingVersion, noShowAt, noShowNeedsArriving, arrivingOpensAt, initialNoShowTerms) {
        mutableStateOf(initialNoShowTerms ?: NoShowTerms(noShowAt = noShowAt, needsArriving = noShowNeedsArriving, arrivingOpensAt = arrivingOpensAt))
    }
    val opensAt = remember(terms) { terms.opensAtMs() }
    val legacyOpen by rememberNoShowOpen(opensAt)
    val call = terms.controlCall
    var holdNoShow by remember(bookingId, boardingOwner, call?.epoch) { mutableStateOf(true) }
    val callOpen = rememberControlCallOpen(call?.eligibleAtElapsedMs)
    val open = if (call == null) legacyOpen else call.started && !call.reviewPending && !holdNoShow && callOpen
    // «Подъезжаю» — не раньше чем за 30 минут до выезда (приёмка PR184); часы тикают, только пока ждём её.
    val arrivingAt = remember(terms) { if (terms.needsArriving) terms.arrivingOpensAtMs() else null }
    val arrivingOpen by rememberNoShowOpen(arrivingAt)
    val onRefused: (ApiException) -> Unit = { e -> terms.afterRefusal(e.detailCode, e.detail)?.let { terms = it } }
    val slot = noShowSlot(terms.needsArriving, open)
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
        BoardingActionLayout {
            AppButton(
                text = appText("Сел", "Ултырҙы"),
                onClick = onMark,
                modifier = Modifier.testTag("driverBoardedButton"),
                style = AppButtonStyle.Secondary,
                icon = Icons.Default.Check,
                loading = marking,
                enabled = !blocked,
                fillWidth = false,
                height = 48.dp,
            )
            AnimatedContent(
                targetState = slot == NoShowSlot.Arriving,
                transitionSpec = { fadeIn(tween(CanonMotion.NORMAL)) togetherWith fadeOut(tween(CanonMotion.QUICK)) },
                label = "noShowSlot",
            ) { arriving ->
                if (arriving) {
                    ArrivingButton(
                        bookingId,
                        onArrived = { terms = it },
                        modifier = Modifier.fillMaxWidth().testTag("driverArrivingButton"),
                        locked = !arrivingOpen || blocked || marking,
                        onRefused = onRefused,
                        meetingVersion = meetingVersion,
                        owner = boardingOwner,
                        work = boardingScope,
                        actions = boardingActions,
                        onChanged = onArrivalChanged,
                    )
                } else {
                    if (call != null && (!call.started || call.reviewPending || holdNoShow)) return@AnimatedContent
                    NoShowButton(
                        bookingId = bookingId,
                        send = onNoShow,
                        onSent = onNoShowSent,
                        onBoarded = onBoarded,
                        modifier = Modifier.fillMaxWidth(),
                        locked = slot == NoShowSlot.Waiting || blocked || marking,
                        onRefused = onRefused,
                    )
                }
            }
        }
        if (!terms.needsArriving && call != null) {
            ControlCallAction(bookingId, terms, blocked || marking, { terms = it },
                isCurrent = isCurrent, expectedOwner = boardingOwner, onHoldNoShow = { holdNoShow = it })
        }
        AnimatedVisibility(
            visible = slot != NoShowSlot.Ready && (terms.needsArriving ||
                (call == null || (call.started && !call.reviewPending && !holdNoShow))),
            enter = fadeIn(tween(CanonMotion.NORMAL)) + expandVertically(tween(CanonMotion.NORMAL)),
            exit = fadeOut(tween(CanonMotion.QUICK)) + shrinkVertically(tween(CanonMotion.NORMAL)),
        ) {
            AnimatedContent(targetState = terms.needsArriving, label = "noShowNote") { needs ->
                if (needs) {
                    NoShowNeedsArrivingNote(arrivingFrom = terms.arrivingOpensAt.takeIf { !arrivingOpen })
                } else {
                    NoShowWaitNote(terms.noShowAt)
                }
            }
        }
    }
}

/** Сохраняет состояние обеих кнопок при изменении ширины карточки. */
@Composable
private fun BoardingActionLayout(content: @Composable () -> Unit) {
    Layout(content = content, modifier = Modifier.fillMaxWidth()) { (boarded, other), constraints ->
        val gap = CanonSpace.sm.roundToPx()
        val minimumButtonWidth = maxOf(
            boarded.maxIntrinsicWidth(Constraints.Infinity),
            other.maxIntrinsicWidth(Constraints.Infinity),
        )
        val width = if (constraints.hasBoundedWidth) constraints.maxWidth else minimumButtonWidth * 2 + gap
        val halfWidth = (width - gap).coerceAtLeast(0) / 2
        val stacked = halfWidth < minimumButtonWidth
        val buttonWidth = if (stacked) width else halfWidth
        val buttonBounds = Constraints.fixedWidth(buttonWidth).copy(maxHeight = constraints.maxHeight)
        val first = boarded.measure(buttonBounds)
        val second = other.measure(buttonBounds)
        val secondTop = if (stacked && second.height > 0) first.height + gap else 0
        val height = maxOf(first.height, secondTop + second.height)

        layout(width, constraints.constrainHeight(height)) {
            first.placeRelative(0, 0)
            second.placeRelative(if (stacked) 0 else halfWidth + gap, secondTop)
        }
    }
}
