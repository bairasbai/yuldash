package com.yuldash.app

import android.widget.Toast
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.DirectionsCar
import androidx.compose.material.icons.filled.Info
import androidx.compose.material3.Icon
import androidx.compose.material3.Surface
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
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.constrainHeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material.icons.filled.Pin
import androidx.compose.animation.animateContentSize
import android.os.SystemClock
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.BoardingApi
import com.yuldash.app.data.BoardingUndoTerms
import com.yuldash.app.data.BoardingResult
import com.yuldash.app.data.BookingDecisionAction
import com.yuldash.app.data.BookingDecisionOutcome
import com.yuldash.app.data.NoShowTerms
import com.yuldash.app.data.afterRefusal
import com.yuldash.app.data.TripReceiptDto
import com.yuldash.app.data.boardingUndoSecondsUntil
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

// Посадку отмечает ВОДИТЕЛЬ (решение Александра 17.10.2026). Раньше пассажир сам жал «Я сел» —
// за 30 минут до выезда и без всякой проверки: нажать можно было из дома, чтобы водитель уже не
// отметил «Не пришёл», а нажатое по ошибке было не вернуть. Теперь:
//  • водитель — «Сел» рядом с «Не пришёл» на карточке подтверждённого пассажира (кабинет) и
//    «Пассажир сел» на экране поездки; промахнулся карточкой — «Отменить» в первые 5 минут;
//    «Не пришёл» оживает через 15 минут после выезда или «Подъезжаю» — что позже (срок от сервера)
//    и спрашивает «Точно?»; на поездке с остановками до «Подъезжаю» на её месте — «Подъезжаю»;
//  • пассажир — «Водитель отметит посадку» и «Сообщить о проблеме»; код посадки виден ему,
//    пока водитель не отметил посадку (BoardingCodeRules.kt).
// Сервер — bookings.py (`_mark_boarded`, `undo_boarded`), сайт — DriverBoarding.tsx / BoardingWait.tsx.

/** Секунды → «4:59»: сколько ещё можно отменить отметку «Сел». */
internal fun boardingUndoClock(sec: Int): String {
    val s = sec.coerceAtLeast(0)
    return "${s / 60}:${(s % 60).toString().padStart(2, '0')}"
}

/**
 * Карточка пассажира в «Едут с тобой»: подтверждённому — «Сел» рядом с «Не пришёл» (или «Подъезжаю»
 * на поездке с остановками, [ConfirmedPassengerControls]); «в пути» —
 * «Пассажир в машине» и «Отменить · 4:59», пока можно, потом — разбор. Итог действия виден сразу,
 * не дожидаясь, пока кабинет перечитает список: статус с сервера сменится — карточка начнёт с него.
 */
@Composable
internal fun DriverBoardingControls(
    bookingId: Int,
    // Статус с сервера определяет доступность действий водителя.
    bookingStatus: String,
    boardingUndoSec: Int,
    modifier: Modifier = Modifier,
    passengerId: Int = 0,
    passengerName: String = "",
    // С какого момента доступна «Не пришёл» (ISO UTC, `no_show_at` из /driver/bookings); null — срока нет / старый сервер.
    noShowAt: String? = null,
    // Поездка с остановками ждёт «Подъезжаю» по этой брони (`no_show_needs_arriving`, 18.10.2026).
    noShowNeedsArriving: Boolean = false,
    // С какого момента можно нажать «Подъезжаю» (`arriving_opens_at`: за 30 минут до выезда); null — старый сервер.
    arrivingOpensAt: String? = null,
    boardingUndo: BoardingUndoTerms = BoardingUndoTerms(),
    boardingScope: CoroutineScope? = null,
    boardingOwner: Long = ApiClient.queueSessionGeneration(),
    boardingActions: DriverCabinetBoardingActions? = null,
    boardingUndoDeadlineElapsedMs: Long? = null,
    onBoardingResult: ((BoardingResult) -> Unit)? = null,
    bookingDecisionBlocked: () -> Boolean = { false },
    onNoShow: (suspend (Int) -> Result<BookingDecisionOutcome>)? = null,
    stageDecisions: DriverDecisionUi? = null,
    initialNoShowTerms: NoShowTerms? = null,
) {
    val rowScope = rememberCoroutineScope()
    val scope = boardingScope ?: rowScope
    val stageActions = boardingActions ?: remember(boardingOwner) { DriverCabinetBoardingActions() }
    val ctx = LocalContext.current
    var shown by remember(bookingId, bookingStatus) { mutableStateOf(bookingStatus) }
    var undoSec by remember(bookingId, bookingStatus, boardingUndoSec) { mutableIntStateOf(boardingUndoSec) }
    val gpsAction = rememberDriverGpsAction(bookingId)
    var marking by remember(bookingId) { mutableStateOf(false) }
    val failMsg = appText("Не получилось отметить. Проверь сеть.", "Билдәләп булманы. Селтәрҙе тикшер.")
    fun applyBoarding(result: BoardingResult) {
        if (!ApiClient.isCurrentSession(boardingOwner)) return
        val status = result.status.ifBlank { "onboard" }
        if (onBoardingResult == null) {
            shown = status
            undoSec = result.undoSec
        } else {
            onBoardingResult(result.copy(status = status))
        }
    }
    AnimatedContent(targetState = shown, modifier = modifier.fillMaxWidth(), label = "driverBoarding") { state ->
        when (state) {
            "confirmed" -> ConfirmedPassengerControls(
                bookingId = bookingId,
                noShowAt = noShowAt,
                noShowNeedsArriving = noShowNeedsArriving,
                arrivingOpensAt = arrivingOpensAt,
                initialNoShowTerms = initialNoShowTerms,
                marking = marking || stageActions.isPending(bookingId),
                blocked = bookingDecisionBlocked(),
                onMark = {
                    if (!marking && !bookingDecisionBlocked() && stageActions.start(bookingId)) {
                        marking = true
                        val gpsTicket = gpsAction.begin(bookingId)
                        scope.launch {
                            try {
                                val result = stageDecisions?.sendDriverStatus(bookingId, BookingDecisionAction.Boarded)
                                    ?.map { requireNotNull(it.boarding) } ?: BoardingApi.markBoarded(bookingId, boardingOwner)
                                result.also { gpsAction.finish(gpsTicket, it.isSuccess) }
                                    .onSuccess(::applyBoarding)
                                    .onFailure { e ->
                                        if (ApiClient.isCurrentSession(boardingOwner)) {
                                            Toast.makeText(ctx, serverSaid(e, failMsg), Toast.LENGTH_LONG).show()
                                        }
                                    }
                            } finally {
                                DriverGpsActions.fail(gpsTicket)
                                marking = false
                                stageActions.finish(bookingId)
                            }
                        }
                    }
                },
                onNoShow = { stageActions.markNoShow(bookingId, boardingOwner, bookingDecisionBlocked, stageDecisions?.noShow ?: onNoShow) },
                onNoShowSent = { shown = "no_show" },
                onBoarded = { sec -> applyBoarding(BoardingResult("onboard", sec)) },
            )
            "onboard" -> BoardingInCarRow(
                bookingId = bookingId,
                undoSec = undoSec,
                onUndone = ::applyBoarding,
                undoTerms = boardingUndo,
                boardingScope = boardingScope,
                boardingOwner = boardingOwner,
                boardingActions = stageActions,
                boardingUndoDeadlineElapsedMs = boardingUndoDeadlineElapsedMs,
                afterWindow = { BoardedDisputeBlock(bookingId, passengerId, passengerName) },
            )
            "no_show" -> NoShowSentNote()
            else -> Box(Modifier)   // ждёт ответа / закрыта — ни посадке, ни неявке не место
        }
    }
}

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
private fun ConfirmedPassengerControls(
    bookingId: Int,
    noShowAt: String?,
    noShowNeedsArriving: Boolean,
    arrivingOpensAt: String?,
    initialNoShowTerms: NoShowTerms?,
    marking: Boolean,
    blocked: Boolean,
    onMark: () -> Unit,
    onNoShow: suspend () -> Result<BookingDecisionOutcome>,
    onNoShowSent: () -> Unit,
    onBoarded: (undoSec: Int) -> Unit,
) {
    val initialCall = initialNoShowTerms?.controlCall
    var terms by remember(bookingId, noShowAt, noShowNeedsArriving, arrivingOpensAt, initialCall?.epoch, initialCall?.started) {
        mutableStateOf(initialNoShowTerms ?: NoShowTerms(noShowAt = noShowAt, needsArriving = noShowNeedsArriving, arrivingOpensAt = arrivingOpensAt))
    }
    val opensAt = remember(terms) { terms.opensAtMs() }
    val legacyOpen by rememberNoShowOpen(opensAt)
    val call = terms.controlCall
    val open = if (call == null) legacyOpen else call.started && rememberControlCallOpen(call.eligibleAtElapsedMs)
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
                    )
                } else {
                    if (call?.started == false) return@AnimatedContent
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
        if (!terms.needsArriving && call?.started == false) {
            ControlCallAction(bookingId, terms, blocked || marking, { terms = it })
        }
        AnimatedVisibility(
            visible = slot != NoShowSlot.Ready && (terms.needsArriving || call?.started != false),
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

/**
 * «Пассажир в машине» и «Отменить · 4:59», пока водитель может вернуть свою отметку. Отсчёт идёт
 * от секунд, что прислал сервер, и сверяется с ним при каждом новом ответе. Окно вышло —
 * под строкой то, что передали в [afterWindow] (в кабинете — разбор).
 */
@Composable
internal fun BoardingInCarRow(
    bookingId: Int,
    undoSec: Int,
    onUndone: (BoardingResult) -> Unit,
    modifier: Modifier = Modifier,
    undoTerms: BoardingUndoTerms = BoardingUndoTerms(),
    boardingScope: CoroutineScope? = null,
    boardingOwner: Long = ApiClient.queueSessionGeneration(),
    boardingActions: DriverCabinetBoardingActions? = null,
    boardingUndoDeadlineElapsedMs: Long? = null,
    afterWindow: @Composable () -> Unit = {},
) {
    val rowScope = rememberCoroutineScope()
    val scope = boardingScope ?: rowScope
    val ctx = LocalContext.current
    var left by remember(bookingId, undoSec, boardingUndoDeadlineElapsedMs) { mutableIntStateOf(undoSec) }
    var requested by remember(bookingId, undoTerms.pending, undoTerms.onboardAt) { mutableStateOf(undoTerms.pending) }
    var undoing by remember(bookingId) { mutableStateOf(false) }
    val failMsg = appText("Не получилось отменить. Проверь сеть.", "Кире алып булманы. Селтәрҙе тикшер.")
    LaunchedEffect(bookingId, left, boardingUndoDeadlineElapsedMs) {
        if (left > 0) {
            delay(1_000)
            left = boardingUndoDeadlineElapsedMs?.let { boardingUndoSecondsUntil(it, SystemClock.elapsedRealtime()) }
                ?: (left - 1)
        }
    }
    val clock = boardingUndoClock(left)
    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
        Row(
            modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).background(CanonMint, CanonItemShape)
                .padding(start = CanonSpace.md, end = CanonSpace.xs),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(Icons.Default.CheckCircle, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(18.dp))
            Spacer(Modifier.width(CanonSpace.sm))
            Text(
                appText("Пассажир в машине", "Пассажир машинала"),
                color = CanonGreen2, style = CanonBodyStrong, modifier = Modifier.weight(1f),
            )
            AnimatedVisibility(visible = left > 0 && !requested) {
                TextButton(
                    onClick = {
                        if (!undoing && boardingActions?.start(bookingId) != false) {
                            undoing = true
                            scope.launch {
                                try {
                                    BoardingApi.undoBoarded(bookingId, boardingOwner)
                                        .onSuccess {
                                            if (ApiClient.isCurrentSession(boardingOwner)) {
                                                requested = it.undo.pending
                                                onUndone(it)
                                            }
                                        }
                                        .onFailure { e ->
                                            // 409 — окно вышло или поездка ушла вперёд: дальше только разбор.
                                            if (ApiClient.isCurrentSession(boardingOwner)) {
                                                if (e is ApiException && e.status == 409) left = 0
                                                Toast.makeText(ctx, serverSaid(e, failMsg), Toast.LENGTH_LONG).show()
                                            }
                                        }
                                } finally {
                                    undoing = false
                                    boardingActions?.finish(bookingId)
                                }
                            }
                        }
                    },
                    enabled = !undoing && boardingActions?.isPending(bookingId) != true,
                    modifier = Modifier.heightIn(min = 48.dp),
                ) {
                    Text(
                        appText("Исправить посадку · $clock", "Ултырыуҙы төҙәтергә · $clock"),
                        color = CanonGreen2, style = CanonCaption, fontWeight = FontWeight.Bold,
                    )
                }
            }
        }
        if (requested) Text(appText("Ждём подтверждения пассажира", "Пассажирҙың раҫлауын көтәбеҙ"), style = CanonCaption, color = CanonMuted)
        AnimatedVisibility(visible = left <= 0) { afterWindow() }
    }
}

/**
 * Где пассажиру показываем «Сообщить о проблеме» — разбор по брони с водителем (тип «Водитель
 * не приехал» уже выбран): до посадки, после отметки водителя и после поездки (приёмка PR174).
 */
internal enum class PassengerReportStage { Waiting, Marked, AfterTrip, Cancelled }

/**
 * «Сообщить о проблеме» пассажира — разбор по брони с водителем (водитель не приехал, отметил
 * не того, уехал без него). [driverId] — вторая сторона брони с сервера; 0 — старый сервер,
 * разбора нет (не с кем).
 *  • [PassengerReportStage.Waiting] — до посадки: «Водитель отметит посадку»;
 *  • [PassengerReportStage.Marked] — водитель отметил «Сел»: отмены у пассажира «в пути» нет
 *    (сервер отвечает `onboard_no_cancel`), и если он не садился — путь только этот;
 *  • [PassengerReportStage.AfterTrip] — экран завершённой поездки, пока сервер держит окно
 *    (`problem_report_sec`, 6 часов): водитель мог отметить не того и сразу закрыть поездку.
 */
@Composable
internal fun PassengerBoardingWait(
    bookingId: Int,
    driverId: Int,
    driverName: String,
    modifier: Modifier = Modifier,
    stage: PassengerReportStage = PassengerReportStage.Waiting,
) {
    var open by remember(bookingId) { mutableStateOf(false) }
    var filed by remember(bookingId) { mutableStateOf(false) }
    val title = when (stage) {
        PassengerReportStage.Waiting -> appText("Водитель отметит посадку", "Йөрөтөүсе ултырыуҙы билдәләр")
        PassengerReportStage.Marked -> appText("Водитель отметил посадку", "Йөрөтөүсе ултырыуҙы билдәләне")
        PassengerReportStage.AfterTrip -> appText("Не садился в машину?", "Машинаға ултырманыңмы?")
        PassengerReportStage.Cancelled -> appText("Не хватило места?", "Урын етмәнеме?")
    }
    val caption = when (stage) {
        PassengerReportStage.Waiting -> appText(
            "Сверь машину и назови код. Когда сядешь, водитель отметит посадку в приложении.",
            "Машинаны тикшер һәм кодты әйт. Ултырғас, йөрөтөүсе ултырыуҙы ҡушымтала билдәләр.",
        )
        PassengerReportStage.Marked -> appText("Не садился — сообщи о проблеме.", "Ултырмаған булһаң — проблема тураһында хәбәр ит.")
        PassengerReportStage.AfterTrip -> appText(
            "Водитель отметил посадку без тебя или не приехал — сообщи о проблеме, разберёмся.",
            "Йөрөтөүсе һинһеҙ ултырыуҙы билдәләгән йәки килмәгән булһа — проблема тураһында хәбәр ит, тикшерербеҙ.",
        )
        PassengerReportStage.Cancelled -> appText(
            "Если места по подтверждённой брони не было, сообщи об этом.",
            "Раҫланған бронь буйынса урын булмаһа, был хаҡта хәбәр ит.",
        )
    }
    val respondent = driverName.ifBlank { appText("водителя", "йөрөтөүсене") }
    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(
                when (stage) {
                    PassengerReportStage.Waiting -> Icons.Default.DirectionsCar
                    PassengerReportStage.Marked -> Icons.Default.CheckCircle
                    PassengerReportStage.AfterTrip -> Icons.Default.Info
                    PassengerReportStage.Cancelled -> Icons.Default.Info
                },
                contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(20.dp),
            )
            Spacer(Modifier.width(CanonSpace.sm))
            Text(title, color = CanonText, style = CanonBodyStrong)
        }
        Text(caption, color = CanonMuted, style = CanonCaption)
        AnimatedContent(targetState = filed, label = "boardingWaitReport") { done ->
            if (done) {
                Text(
                    appText(
                        "Разбор открыт. Позовём водителя объясниться, а решение объясним обеим сторонам.",
                        "Ҡарау асылды. Йөрөтөүсене аңлатырға саҡырабыҙ, ә ҡарарҙы ике яҡҡа ла аңлатабыҙ.",
                    ),
                    color = CanonGreen2, style = CanonCaption,
                )
            } else if (driverId > 0) {
                TextButton(onClick = { open = true }, modifier = Modifier.heightIn(min = 48.dp)) {
                    Text(appText("Сообщить о проблеме", "Проблема тураһында хәбәр итергә"), color = CanonGreen2, fontWeight = FontWeight.Bold)
                }
            }
        }
    }
    if (open) {
        FileIncidentDialog(
            respondentId = driverId,
            respondentName = respondent,
            bookingId = bookingId,
            onDismiss = { open = false },
            onFiled = { open = false; filed = true },
            initialType = if (stage == PassengerReportStage.Cancelled) "rideshare_overbooking" else "driver_no_show",
            allowOverbooking = true,
        )
    }
}

/**
 * Кому пассажир сообщит о проблеме с экрана завершённой поездки; 0 — кнопки нет: водитель, окно
 * сервера (`problem_report_sec`, 6 часов) вышло или сервер старый и второй стороны не прислал.
 */
internal fun afterTripReportTo(receipt: TripReceiptDto?, isDriver: Boolean): Int =
    receipt?.takeIf { !isDriver && it.problemReportSec > 0 }?.counterpartyId ?: 0

/** Экран завершённой поездки: тот же «Сообщить о проблеме» в карточке, как соседние действия. */
@Composable
internal fun PassengerAfterTripReport(
    bookingId: Int,
    driverId: Int,
    driverName: String,
    stage: PassengerReportStage = PassengerReportStage.AfterTrip,
) {
    Surface(
        modifier = Modifier.fillMaxWidth().testTag("rideshareProblemReport"),
        color = CanonSurface,
        shape = CanonItemShape,
        border = BorderStroke(1.dp, CanonBorder),
    ) {
        PassengerBoardingWait(
            bookingId, driverId, driverName,
            modifier = Modifier.padding(CanonSpace.md),
            stage = stage,
        )
    }
}

/**
 * Что показать над кнопками экрана поездки про посадку:
 *  • пассажиру до посадки — «Водитель отметит посадку» и «Сообщить о проблеме»;
 *  • пассажиру «в пути» — «Водитель отметил посадку. Не садился — сообщи о проблеме» (приёмка PR174);
 *  • водителю «в пути» — «Пассажир в машине» и «Отменить · 4:59», пока можно, потом — разбор
 *    «Если пассажир на самом деле не садился» (как в кабинете, Q4).
 * null — ничего: водитель до посадки отмечает её главной кнопкой «Пассажир сел».
 * [peerName] — имя второй стороны брони; пусто — в разборе «пассажира» / «водителя».
 */
internal fun activeTripBoardingSlot(
    role: String,
    bookingStatus: String,
    bookingId: Int?,
    peerId: Int,
    peerName: String,
    undoSec: Int,
    onUndone: (BoardingResult) -> Unit,
    undoTerms: BoardingUndoTerms = BoardingUndoTerms(),
): (@Composable () -> Unit)? {
    if (bookingId == null) return null
    if (role == "passenger" && (bookingStatus == "confirmed" || bookingStatus == "onboard")) {
        val stage = if (bookingStatus == "onboard") PassengerReportStage.Marked else PassengerReportStage.Waiting
        val wait: @Composable () -> Unit = {
            Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                if (bookingStatus == "onboard") PassengerBoardingUndo(bookingId, undoTerms, onUndone)
                PassengerBoardingWait(bookingId, peerId, peerName, stage = stage)
            }
        }
        return wait
    }
    if (role == "driver" && bookingStatus == "onboard") {
        val inCar: @Composable () -> Unit = {
            BoardingInCarRow(bookingId, undoSec, onUndone, undoTerms = undoTerms, afterWindow = {
                BoardedDisputeBlock(bookingId, peerId, peerName.ifBlank { appText("пассажира", "юлсыны") })
            })
        }
        return inCar
    }
    return null
}

/** Код посадки на экране поездки: код, ошибка с повтором загрузки или «загружается» — без вечного спиннера. */
@Composable
internal fun ActiveTripBoardingCodeCard(code: String, role: String, loadFailed: Boolean, onRetry: () -> Unit) {
    Surface(
        modifier = Modifier.fillMaxWidth().animateContentSize(),
        color = CanonGreen2,
        contentColor = CanonOnFilled,
        shape = CanonCardShape,
        shadowElevation = CanonDepth.raised,
    ) {
        Column(
            Modifier.fillMaxWidth().padding(horizontal = 18.dp, vertical = 17.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                Icon(Icons.Default.Pin, contentDescription = null, modifier = Modifier.size(19.dp))
                Text(appText("Код посадки", "Ултырыу коды"), fontSize = 14.sp, fontWeight = FontWeight.Bold)
            }
            if (code.isNotBlank()) {
                Text(
                    code,
                    fontSize = 34.sp,
                    lineHeight = 40.sp,
                    letterSpacing = 8.sp,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                )
                Text(
                    if (role == "driver") {
                        appText("Попроси пассажира назвать код", "Пассажирҙан кодты әйтеүен һора")
                    } else {
                        appText("Назови код водителю перед посадкой", "Ултырыр алдынан кодты йөрөтөүсегә әйт")
                    },
                    fontSize = 12.sp,
                    lineHeight = 17.sp,
                    textAlign = TextAlign.Center,
                )
            } else if (loadFailed) {
                Text(appText("Не удалось загрузить код", "Кодты йөкләп булманы"),
                    fontWeight = FontWeight.Medium, textAlign = TextAlign.Center)
                TextButton(onClick = onRetry, modifier = Modifier.heightIn(min = 48.dp)) {
                    Text(appText("Повторить загрузку кода", "Кодты яңынан йөкләргә"), color = CanonOnFilled)
                }
            } else {
                Row(
                    Modifier.heightIn(min = 52.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    CircularProgressIndicator(modifier = Modifier.size(19.dp), color = CanonOnFilled, strokeWidth = 2.dp)
                    Text(appText("Код загружается", "Код йөкләнә"), fontWeight = FontWeight.Medium)
                }
            }
        }
    }
}
