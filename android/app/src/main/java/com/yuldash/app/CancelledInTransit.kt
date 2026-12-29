package com.yuldash.app

import android.os.SystemClock
import android.widget.Toast
import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.DirectionsCar
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.Stable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.BookingDetailsDto
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.TripPass
import com.yuldash.app.data.TripPassStore
import com.yuldash.app.data.TripStateDto
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

// Поездку отменили, когда пассажир уже был в машине (решение Александра 23.10.2026, сервер —
// `visibility.cancelled_in_transit`). Отменить «в пути» может только водитель или администратор:
// «сломалась машина», «высадил за поведение». Человек, возможно, стоит на трассе — поэтому экран
// поездки не закрывается сам (как при обычной отмене), а ведёт к помощи: SOS, «Застрял на трассе»,
// «Сообщить о проблеме» (окно сервера `problem_report_sec`, 6 ч от отмены), машина и госномер —
// по ним родные и полиция ищут машину. Телефона водителя, чата и карты нет: сервер телефон после
// отмены не даёт, связь — через SOS и разбор. Экран общий: экран поездки и «Детали поездки».
// Здесь же — конец поездки на экране поездки (удаление паспорта, закрыть или остаться) и память
// об отмене в пути на этот вход ([InTransitCancels]): человек на трассе часто без сети.

/** Машина, в которой человек ехал: «серая Лада Веста» и госномер. Телефона водителя здесь нет. */
internal data class InTransitCar(val car: String, val plate: String, val untilElapsedMs: Long? = null) {
    val known: Boolean get() = car.isNotBlank() || plate.isNotBlank()

    fun visible(): Boolean = known && untilElapsedMs?.let { SystemClock.elapsedRealtime() < it } == true

    fun withinWindow(): InTransitCar = if (visible()) this else InTransitCar("", "")
}

internal fun inTransitCarOf(d: BookingDetailsDto): InTransitCar =
    InTransitCar(listOf(d.driverCarColor, d.driverCar).filter { it.isNotBlank() }.joinToString(" "),
        d.driverPlate, d.cancelledCarUntilElapsedMs).withinWindow()

/** «Детали поездки» показывают экран отмены в пути: только пассажиру и только по слову сервера. */
internal fun showsCancelledInTransit(d: BookingDetailsDto): Boolean =
    d.role == "passenger" && d.status == "cancelled" && d.cancelledInTransit

/**
 * Что экран поездки знает об отмене в пути. Признак только с сервера (`cancelled_in_transit` в /role
 * и /details); неизвестно или старый сервер — `false`, и обычная отмена закрывает экран, как раньше.
 */
@Stable
internal class CancelledInTransitState(initial: Boolean, val access: InTransitCancels.Access? = null) {
    var cancelled by mutableStateOf(initial)
        private set
    /** Водитель брони — для «Сообщить о проблеме»; 0 — ещё не знаем или старый сервер. */
    var driverId by mutableIntStateOf(0)
        private set
    /** Сколько секунд ещё открыт «Сообщить о проблеме» (6 ч от отмены, считает сервер). */
    var reportSec by mutableIntStateOf(0)
        private set
    var driverName by mutableStateOf("")
        private set
    /** null — данные ещё не прочитаны. Пустая машина означает, что сервер её не выдал. */
    var car by mutableStateOf<InTransitCar?>(null)
        private set
    /**
     * Можно ли оценить водителя (решение 24.10.2026): `can_rate` из деталей ОТМЕНЁННОЙ брони — сервер
     * проверил, кто, срок и паузу. null — ещё не знаем: экран дочитает детали один раз; детали живой поездки
     * не в счёт (там оценки ещё нет).
     */
    var canRate by mutableStateOf<Boolean?>(null)
        private set
    /** Сколько звёзд я уже поставил (0 — не ставил). Только своя оценка. */
    var myStars by mutableIntStateOf(0)
        private set

    /** Called only after the current owner accepted a terminal server response; never clears a known cancellation. */
    fun acceptTerminal(status: String, inTransit: Boolean) {
        if (status == "cancelled" && inTransit) cancelled = true
    }

    fun accept(st: TripStateDto) {
        if (st.status == "cancelled" && st.cancelledInTransit) cancelled = true
        if (st.role == "passenger") { driverId = st.peerId; reportSec = st.problemReportSec }
    }

    fun accept(d: BookingDetailsDto) {
        if (d.status == "cancelled" && d.cancelledInTransit) cancelled = true
        if (d.driverName.isNotBlank()) driverName = d.driverName
        if (d.status == "cancelled" && d.role == "passenger") {
            car = inTransitCarOf(d)
        }
        if (d.status == "cancelled") { canRate = d.canRate; if (d.myStars in 1..5) myStars = d.myStars }
    }

    /** Оценка ушла на сервер: блок звёзд сменяется строкой «Твоя оценка». */
    fun rated(stars: Int) {
        if (stars in 1..5) myStars = stars
    }

    /** Перед удалением офлайн-паспорта: имя для помощи. Срок машины выдаёт только сервер после отмены. */
    fun keep(pass: TripPass?) {
        if (pass == null) return
        if (driverName.isBlank()) driverName = pass.driverName
    }

    /** Экран поездки остаётся открытым: только у пассажира — водитель отменил сам и знает почему. */
    fun keepsScreen(role: String): Boolean = cancelled && role == "passenger"

    /** Эта отмена уже была видна этому входу ([InTransitCancels]): экран помощи — сразу, без сети. */
    fun restore(knownCar: InTransitCar?, knownDriver: String) {
        cancelled = true
        if (car == null) car = knownCar?.withinWindow()
        if (driverName.isBlank()) driverName = knownDriver
    }

    /** Окно разбора вышло по часам («Детали поездки» читают /role один раз — без этого кнопка висела бы). */
    fun expireReport() {
        reportSec = 0
    }

    fun expireCar(deadline: Long) {
        car?.takeIf { it.untilElapsedMs == deadline }?.let { car = it.withinWindow() }
    }
}

@Composable
private fun cancellationAccess(bookingId: Int?, owner: Long): InTransitCancels.Access? {
    val revision by OfflineTripSnapshots.version.collectAsState()
    return revision.let { InTransitCancels.access(bookingId, owner) }
}

/** Состояние экрана поездки: признак из подсказки или из [InTransitCancels] — отмена уже была видна. */
@Composable
internal fun rememberCancelledInTransitState(bookingId: Int?, hint: ActiveTripTerminalHint?, owner: Long): CancelledInTransitState {
    val access = cancellationAccess(bookingId, owner)
    return remember(bookingId, owner, access) {
        CancelledInTransitState(hint?.inTransit == true, access).also { InTransitCancels.restoreInto(bookingId, owner, it) }
    }
}

/**
 * Конец поездки на экране поездки (`done` / `cancelled`). Офлайн-паспорт с телефоном водителя
 * удаляется всегда; при отмене экран закрывается сам — кроме отмены в пути у пассажира (признак — из
 * /role или /details, что пришло первым; лишних запросов после конца поездки нет — их сторожат тесты
 * ActiveTripChatTerminalHttpTest). Удалить не вышло — окно с повтором; его «Закрыть» уводит
 * с экрана, но экран помощи после отмены в пути остаётся (человеку на трассе он нужнее копии).
 * [onPassDropped] — экран убирает паспорт из памяти, машина и номер из него остаются в [inTransit].
 */
@Composable
internal fun ActiveTripTerminalCleanup(
    bookingId: Int?,
    terminal: String?,
    tripSession: Long,
    role: String,
    inTransit: CancelledInTransitState,
    onPassDropped: () -> Unit,
    onFinish: () -> Unit,
    keepCancelledScreen: Boolean = false,
) {
    val context = LocalContext.current
    var removalFailed by remember(bookingId) { mutableStateOf(false) }
    var removalBusy by remember(bookingId) { mutableStateOf(false) }
    var removalRetry by remember(bookingId) { mutableIntStateOf(0) }
    var cancelledPassRemoved by remember(bookingId, tripSession) { mutableStateOf(false) }
    val finish by rememberUpdatedState(onFinish)
    val dropPass by rememberUpdatedState(onPassDropped)
    val currentRole by rememberUpdatedState(role)
    // Observe server completion too, not only a local finish button. Keep this above the
    // completed-screen early return so failed durable writes can still be retried there.
    LaunchedEffect(bookingId, terminal, removalRetry) {
        val id = bookingId ?: return@LaunchedEffect
        if (terminal == null || tripSession != ApiClient.queueSessionGeneration()) return@LaunchedEffect
        com.yuldash.app.data.OfflineTripSnapshots.ticket()?.takeIf { it.owner.generation == tripSession }
            ?.let { com.yuldash.app.data.OfflineTripSnapshots.close(it, id) }
        dropPass()
        removalBusy = true
        try {
            val result = withContext(if (keepCancelledScreen) NonCancellable + Dispatchers.IO else Dispatchers.IO) {
                TripPassStore.requestRemoval(context, id, expectedGeneration = tripSession)
            }
            if (tripSession != ApiClient.queueSessionGeneration()) return@LaunchedEffect
            removalFailed = result == TripPassStore.RemovalResult.NOT_SAVED
            // DEFERRED already has a durable barrier; inaccessible storage is cleaned on init.
            cancelledPassRemoved = !removalFailed && terminal == "cancelled"
        } finally {
            removalBusy = false
        }
    }
    LaunchedEffect(cancelledPassRemoved, keepCancelledScreen) {
        if (cancelledPassRemoved && !keepCancelledScreen && !inTransit.keepsScreen(currentRole) && ApiClient.isCurrentSession(tripSession)) finish()
    }
    if (removalFailed) {
        AlertDialog(
            onDismissRequest = {},
            containerColor = CanonSurface,
            shape = CanonCardShape,
            title = { Text(appText("Не удалось удалить сохранённую поездку", "Һаҡланған сәфәрҙе юйып булманы")) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
                    Text(appText(
                        "Поездка уже закрыта. Её копия может остаться на телефоне. Попробуй удалить ещё раз.",
                        "Сәфәр ябылған инде. Уның күсермәһе телефонда ҡалырға мөмкин. Тағы юйып ҡара.",
                    ))
                    if (removalBusy) LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                }
            },
            confirmButton = {
                TextButton(onClick = { removalRetry++ }, enabled = !removalBusy,
                    modifier = Modifier.heightIn(min = 48.dp)) {
                    Text(appText("Повторить удаление", "Тағы юйырға"), color = CanonGreen2)
                }
            },
            dismissButton = {
                TextButton(onClick = { if (keepCancelledScreen || inTransit.keepsScreen(currentRole)) removalFailed = false else finish() },
                    enabled = !removalBusy, modifier = Modifier.heightIn(min = 48.dp)) {
                    Text(appText("Закрыть", "Ябырға"))
                }
            },
        )
    }
}

/**
 * «Детали поездки» отменённой брони — до основного экрана: отмена в пути — экран помощи; статус
 * «отменена» пришёл из списка, а детали ещё грузятся — загрузка, а не мелькнувшая «Найти другую
 * поездку» (это может оказаться отмена в пути). true — экран уже нарисован здесь.
 */
@Composable
internal fun bookingCancelledOverride(
    details: BookingDetailsDto?,
    listStatus: String,
    loading: Boolean,
    onSos: () -> Unit,
    onBack: () -> Unit,
    detourReport: AgreedDetourReportState? = null,
): Boolean {
    if (details != null && showsCancelledInTransit(details)) {
        CancelledInTransitScreen(details, onSos, onBack, detourReport)
        return true
    }
    if (details == null && loading && listStatus == "cancelled") {
        Scaffold(containerColor = CanonBg, topBar = { ScreenTopBar(appText("Детали поездки", "Сәфәр тураһында"), onBack) }) { insets ->
            Box(Modifier.fillMaxSize().padding(insets).testTag("cancelledBookingLoading"), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = CanonGreen2)
            }
        }
        return true
    }
    return false
}

/** «Детали поездки» (сюда ведёт пуш): детали уже прочитаны, водителя и окно разбора дочитаем из /role. */
@Composable
internal fun CancelledInTransitScreen(
    details: BookingDetailsDto, onSos: () -> Unit, onClose: () -> Unit,
    detourReport: AgreedDetourReportState? = null,
) {
    val owner = remember(details.bookingId) { ApiClient.queueSessionGeneration() }
    val access = cancellationAccess(details.bookingId, owner)
    val state = remember(details.bookingId, access) { CancelledInTransitState(true, access) }
    LaunchedEffect(state, details) {
        if (ApiClient.isCurrentSession(owner) && OfflineTripSnapshots.freshDetails(details)) state.accept(details)
    }
    val passengerStatus: (@Composable () -> Unit)? = if (details.role == "passenger") { {
        CancelledPassengerStatusRecoveryCard(details.bookingId, owner) { ApiClient.isCurrentSession(owner) }
    } } else null
    CancelledInTransitScreen(details.bookingId, state, owner, onSos, onClose, loadRole = true,
        passengerStatus = passengerStatus, detourReport = detourReport, currentDetails = details)
}

/**
 * Экран отмены в пути. [onClose] — «Закрыть», стрелка и системное «Назад»: с экрана поездки это
 * тот же выход, что у обычной отмены (живое гео гаснет, человек — на карте).
 */
@Composable
internal fun CancelledInTransitScreen(
    bookingId: Int,
    state: CancelledInTransitState,
    ownerGeneration: Long,
    onSos: () -> Unit,
    onClose: () -> Unit,
    // Экран поездки: экран помощи на месте, а поездка кончилась — живое гео и маршрут на карте гаснут.
    onShown: () -> Unit = {},
    loadRole: Boolean = false,
    fetchDetails: suspend (Int) -> Result<BookingDetailsDto> = { ApiClient.getBookingDetails(it) },
    fetchRole: suspend (Int) -> Result<TripStateDto> = { ApiClient.getTripState(it) },
    rateDriver: suspend (Int, Int) -> Result<Unit> = { id, stars -> ApiClient.rateBooking(id, stars) },
    passengerStatus: (@Composable () -> Unit)? = null,
    detourReport: AgreedDetourReportState? = null,
    currentDetails: BookingDetailsDto? = null,
) {
    fun isCurrent() = ownerGeneration == ApiClient.queueSessionGeneration()
    val access = cancellationAccess(bookingId, ownerGeneration)
    val observed = state.access
    fun allowsPrivateFields() = observed != null && observed == InTransitCancels.access(bookingId, ownerGeneration) &&
        (currentDetails == null || OfflineTripSnapshots.freshDetails(currentDetails))
    var carLoading by remember(bookingId, state) { mutableStateOf(state.car == null && currentDetails == null) }
    var carFailed by remember(bookingId, state) { mutableStateOf(false) }
    var retry by remember(bookingId) { mutableIntStateOf(0) }
    // Детали дочитываем, если ещё не знаем разрешение на показ машины или состояние оценки.
    LaunchedEffect(bookingId, state, retry) {
        if (currentDetails != null || (state.car != null && state.canRate != null) || !isCurrent()) { carLoading = false; return@LaunchedEffect }
        carLoading = true; carFailed = false
        val result = fetchDetails(bookingId)
        if (!isCurrent()) return@LaunchedEffect
        result.onSuccess { d ->
            if (d.bookingId == bookingId && allowsPrivateFields() && OfflineTripSnapshots.currentAcceptedDetails(d)) state.accept(d)
            else carFailed = true
        }
            .onFailure { e -> if (e is CancellationException) throw e; carFailed = true }
        carLoading = false
    }
    if (loadRole) LaunchedEffect(bookingId, state, retry) {
        val st = fetchRole(bookingId).getOrNull() ?: return@LaunchedEffect
        if (isCurrent()) state.accept(st)
    }
    val shown by rememberUpdatedState(onShown)
    LaunchedEffect(bookingId) { if (isCurrent()) shown() }
    // Запомнить на этот вход: вернулся с SOS или повернул экран без сети — экран помощи на месте.
    // SideEffect, а не LaunchedEffect: запись — в том же кадре, что экран помощи. Корутина эффекта стартует
    // кадром позже, и SOS, нажатый сразу, уводил с экрана раньше записи (CI PR207).
    val showPrivateFields = access == observed && allowsPrivateFields()
    val observedCar = if (showPrivateFields) currentDetails?.let(::inTransitCarOf) ?: state.car else null
    val carDeadline = observedCar?.untilElapsedMs
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var carExpired by remember(carDeadline) { mutableStateOf(false) }
    LaunchedEffect(lifecycle, carDeadline) {
        val deadline = carDeadline ?: return@LaunchedEffect
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            delay((deadline - SystemClock.elapsedRealtime()).coerceAtLeast(0L))
            carExpired = true
            state.expireCar(deadline)
        }
    }
    val car = if (carExpired) InTransitCar("", "") else observedCar?.withinWindow()
    val driverName = if (showPrivateFields) currentDetails?.driverName ?: state.driverName else ""
    SideEffect {
        if (showPrivateFields && allowsPrivateFields()) InTransitCancels.record(bookingId, ownerGeneration, car, driverName, observed)
    }
    LaunchedEffect(state.reportSec) {
        val left = state.reportSec
        if (left > 0) {
            delay(left * 1000L)
            state.expireReport()
        }
    }
    BackHandler(onBack = onClose)
    Scaffold(containerColor = CanonBg, topBar = { ScreenTopBar(appText("Моя поездка", "Минең сәфәр"), onClose) }) { insets ->
        Column(
            Modifier.fillMaxSize().padding(insets).verticalScroll(rememberScrollState())
                .padding(CanonSpace.lg).testTag("cancelledInTransit"),
            verticalArrangement = Arrangement.spacedBy(CanonSpace.md),
        ) {
            CancelledInTransitHeader(Modifier.appearIn(0))
            InTransitCarCard(car, carLoading, carFailed, onRetry = { if (!carLoading) retry++ },
                modifier = Modifier.appearIn(1).tripAuthorityDraw { car == null || !car.known || allowsPrivateFields() && car.visible() })
            AppButton(
                appText("SOS — нужна помощь", "SOS — ярҙам кәрәк"), onClick = onSos,
                style = AppButtonStyle.Danger, icon = Icons.Default.Shield, modifier = Modifier.appearIn(2),
            )
            // Блок общий с поездкой, такси и доставкой (RoadsideHelp.kt); сервер принимает его и по отменённой брони.
            RoadsideHelpAction(key = bookingId, modifier = Modifier.appearIn(2), ownerGeneration = ownerGeneration,
                isCurrentParent = ::isCurrent) { lat, lng, generation ->
                ApiClient.roadsideHelp(bookingId, lat, lng, "", expectedGeneration = generation)
            }
            if (state.reportSec > 0 && state.driverId > 0) {
                InTransitProblemReport(bookingId, state.driverId, driverName, ownerGeneration, Modifier.appearIn(3))
            }
            AgreedDetourReportButton(detourReport)
            // Оценка — ниже помощи и разбора (проверка плана 24.10.2026): сначала безопасность, потом звёзды.
            InTransitRateDriver(bookingId, state, ::isCurrent, rateDriver, Modifier.appearIn(3))
            passengerStatus?.invoke()
            AppButton(appText("Закрыть", "Ябырға"), onClick = onClose, style = AppButtonStyle.Secondary, modifier = Modifier.appearIn(3))
        }
    }
}

@Composable
private fun CancelledInTransitHeader(modifier: Modifier = Modifier) {
    // Тёплая плашка, а не красная: человеку нужна ясность, что делать, а не тревога.
    Surface(modifier = modifier.fillMaxWidth(), color = CanonWarnBg, shape = CanonCardShape) {
        Column(Modifier.padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(Icons.Default.Warning, contentDescription = null, tint = CanonWarn, modifier = Modifier.size(24.dp))
                Spacer(Modifier.width(CanonSpace.sm))
                Text(
                    appText("Поездку отменили в пути", "Сәфәр юлда кире алынды"),
                    style = CanonHeading, color = CanonText, modifier = Modifier.semantics { heading() },
                )
            }
            Text(
                appText(
                    "Если нужна помощь — нажми SOS или «Застрял на трассе». Машина и госномер — ниже.",
                    "Ярҙам кәрәк булһа — SOS йәки «Юлда ҡалдым» төймәһенә баҫ. Машина һәм дәүләт номеры — түбәндә.",
                ),
                style = CanonBody, color = CanonText,
            )
        }
    }
}

private enum class CarView { Loading, Failed, Empty, Known }

@Composable
private fun InTransitCarCard(car: InTransitCar?, loading: Boolean, failed: Boolean, onRetry: () -> Unit, modifier: Modifier) {
    val view = when {
        car?.known == true -> CarView.Known
        loading -> CarView.Loading
        failed -> CarView.Failed
        else -> CarView.Empty
    }
    AppCard(modifier) {
        Column(Modifier.fillMaxWidth().padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(Icons.Default.DirectionsCar, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(20.dp))
                Spacer(Modifier.width(CanonSpace.sm))
                Text(appText("Машина и госномер", "Машина һәм дәүләт номеры"), style = CanonCaption, color = CanonMuted)
            }
            AnimatedContent(view, transitionSpec = {
                fadeIn(tween(CanonMotion.QUICK)) togetherWith fadeOut(tween(CanonMotion.QUICK))
            }, label = "in-transit-car") { shown ->
                Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
                    when (shown) {
                        CarView.Known -> {
                            car?.car?.takeIf { it.isNotBlank() }?.let { Text(it, style = CanonBodyStrong, color = CanonText) }
                            car?.plate?.takeIf { it.isNotBlank() }?.let { Text(it, style = CanonTitle, color = CanonText) }
                        }
                        CarView.Loading -> {
                            Text(appText("Загружаем машину и госномер", "Машина һәм дәүләт номерын йөкләйбеҙ"), style = CanonCaption, color = CanonMuted)
                            LinearProgressIndicator(Modifier.fillMaxWidth(), color = CanonGreen2)
                        }
                        CarView.Failed -> {
                            Text(appText("Не удалось загрузить машину и госномер", "Машина һәм дәүләт номерын йөкләп булманы"), style = CanonCaption, color = CanonMuted)
                            AppButton(appText("Повторить", "Ҡабатлау"), onClick = onRetry, style = AppButtonStyle.Secondary, icon = Icons.Default.Refresh)
                        }
                        CarView.Empty -> Text(
                            appText("Машина и госномер недоступны", "Машина һәм дәүләт номеры күрһәтелмәй"),
                            style = CanonCaption, color = CanonMuted,
                        )
                    }
                }
            }
        }
    }
}

/**
 * «Оценить водителя» после отмены в пути (решение Александра 24.10.2026): иначе водитель уходил от плохого
 * отзыва, отменив поездку перед прибытием. Звёзды — пока сервер разрешает (`can_rate`: срок и пауза как у
 * завершённой) и своей оценки нет; поставил — строка «Твоя оценка». Тот же блок, что в квитанции.
 */
@Composable
private fun InTransitRateDriver(
    bookingId: Int,
    state: CancelledInTransitState,
    isCurrent: () -> Boolean,
    rateDriver: suspend (Int, Int) -> Result<Unit>,
    modifier: Modifier,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var busy by remember(bookingId) { mutableStateOf(false) }
    var justRated by remember(bookingId) { mutableStateOf(false) }
    val rateErr = appText("Оценка не ушла. Проверь сеть и попробуй ещё раз.", "Баһа ебәрелмәне. Селтәрҙе тикшереп, тағы бер тапҡыр ҡара.")
    val stars = state.myStars
    // Нельзя оценить (срок вышел, пауза, старый сервер) и оценки нет — блока нет вовсе, без пустого места.
    AnimatedVisibility(visible = stars in 1..5 || state.canRate == true, modifier = modifier.testTag("inTransitRate")) {
        AnimatedContent(
            targetState = if (stars in 1..5) stars else 0,
            transitionSpec = { fadeIn(tween(CanonMotion.QUICK)) togetherWith fadeOut(tween(CanonMotion.QUICK)) },
            label = "in-transit-rate",
        ) { shown ->
            if (shown > 0) {
                AppCard {
                    Column(Modifier.fillMaxWidth().padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
                        if (justRated) {
                            Text(appText("Спасибо! Оценка учтена.", "Рәхмәт! Баһа иҫәпкә алынды."), style = CanonBodyStrong, color = CanonGreen2)
                        }
                        Text("${appText("Твоя оценка", "Һинең баһаң")}: ${appText("$shown из 5", "5-тән $shown")}",
                            style = CanonBody, color = CanonText)
                    }
                }
            } else {
                ReceiptRateDriver(
                    busy = busy,
                    hint = appText("Как ехалось до отмены? Оценка поможет другим выбрать водителя.",
                        "Кире алынғансы нисек барҙың? Баһаң башҡаларға йөрөтөүсе һайларға ярҙам итер."),
                ) { value ->
                    if (busy || !isCurrent()) return@ReceiptRateDriver
                    busy = true
                    scope.launch {
                        rateDriver(bookingId, value)
                            .onSuccess { if (isCurrent()) { justRated = true; state.rated(value) } }
                            .onFailure { e ->
                                if (e is CancellationException) throw e
                                if (isCurrent()) Toast.makeText(context, serverSaid(e, rateErr), Toast.LENGTH_LONG).show()
                            }
                        if (isCurrent()) busy = false
                    }
                }
            }
        }
    }
}

/** «Сообщить о проблеме» после отмены в пути: тип спора не подставляем — что случилось, знает человек. */
@Composable
private fun InTransitProblemReport(bookingId: Int, driverId: Int, driverName: String, ownerGeneration: Long, modifier: Modifier) {
    var open by remember(bookingId) { mutableStateOf(false) }
    var filed by remember(bookingId) { mutableStateOf(false) }
    AppCard(modifier.testTag("inTransitProblemReport")) {
        Column(Modifier.fillMaxWidth().padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
            Text(appText("Что-то было не так?", "Нимәлер дөрөҫ булманымы?"), style = CanonBodyStrong, color = CanonText)
            Text(
                appText(
                    "Если водитель высадил тебя без причины или в дороге что-то случилось — расскажи, разберёмся.",
                    "Йөрөтөүсе һине сәбәпһеҙ төшөрөп ҡалдырһа йәки юлда нимәлер булһа — һөйлә, тикшерербеҙ.",
                ),
                style = CanonCaption, color = CanonMuted,
            )
            AnimatedContent(filed, transitionSpec = {
                fadeIn(tween(CanonMotion.QUICK)) togetherWith fadeOut(tween(CanonMotion.QUICK))
            }, label = "in-transit-report") { done ->
                if (done) {
                    Text(
                        appText(
                            "Разбор открыт. Позовём водителя объясниться, а решение объясним обеим сторонам.",
                            "Ҡарау асылды. Йөрөтөүсене аңлатырға саҡырабыҙ, ә ҡарарҙы ике яҡҡа ла аңлатабыҙ.",
                        ),
                        style = CanonCaption, color = CanonGreen2,
                    )
                } else {
                    TextButton(onClick = { open = true }, modifier = Modifier.heightIn(min = 48.dp)) {
                        Text(appText("Сообщить о проблеме", "Проблема тураһында хәбәр итергә"), color = CanonGreen2, fontWeight = FontWeight.Bold)
                    }
                }
            }
        }
    }
    if (open) {
        FileIncidentDialog(
            respondentId = driverId,
            respondentName = driverName.ifBlank { appText("водителя", "йөрөтөүсене") },
            bookingId = bookingId,
            onDismiss = { open = false },
            onFiled = { open = false; filed = true },
            ownerGeneration = ownerGeneration,
            allowOverbooking = true,
        )
    }
}
