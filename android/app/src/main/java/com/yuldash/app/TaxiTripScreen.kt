package com.yuldash.app

import android.content.Intent
import android.net.Uri
import android.widget.Toast
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.animateContentSize
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.Orientation
import androidx.compose.foundation.gestures.draggable
import androidx.compose.foundation.gestures.rememberDraggableState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.DirectionsWalk
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.ChatBubble
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.DarkMode
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.LightMode
import androidx.compose.material.icons.filled.MyLocation
import androidx.compose.material.icons.filled.Phone
import androidx.compose.material.icons.filled.Place
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material.icons.filled.SwapHoriz
import androidx.compose.material.icons.filled.Verified
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.minimumInteractiveComponentSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.yandex.mapkit.geometry.Point
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.LocationSocket
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Активная поездка пассажира — карта во весь экран, поверх неё шторка.
 *
 * ЗАЧЕМ ОТДЕЛЬНЫЙ ЭКРАН (волна 160). Старая карточка жила внутри вкладки «Такси»: карта была
 * прямоугольником сверху, под ней — простыня из блоков, а сверху висел переключатель
 * «Попутка / Такси / Курьер». Живой прогон на эмуляторе показал три вещи, которых не видно
 * в коде:
 *
 *  • палец двигал КАРТУ, а не шторку — карта уезжала в чистое поле, и вернуть машину
 *    в кадр было нечем;
 *  • две шкалы фаз подряд, с разными наборами шагов, — их никто не читает, а место они
 *    занимают вдвоём;
 *  • переключатель сервисов и нижнее меню съедали пятую часть экрана у человека, который
 *    уже едет и выбор давно сделал.
 *
 * Отсюда устройство: поездка занимает экран целиком, у шторки ТРИ положения, и высоту она
 * выбирает сама по фазе — ищем машину нужна карта, приехал водитель нужен он сам.
 * Тянуть можно всегда, но угадывать за человека дешевле, чем заставлять его тянуть.
 *
 * Приёмы намеренно привычные (решение Александра: «люди привыкли к интерфейсам Яндекса»).
 * Своего здесь ровно два: SOS остаётся СНАРУЖИ, а не прячется под «Безопасность» — это
 * на один тап меньше, чем у Яндекса, и ровно тот тап, которого может не хватить. И землячество
 * в карточке водителя — то, чего у федеральной службы быть не может.
 */

/** Какое положение уместно на этой фазе — то самое «шторка подстраивается сама». */
private fun defaultStopFor(status: String): TaxiSheetStop = when (status) {
    // Машину ещё ищут или она едет — главное на экране карта. В accepted компактная
    // шторка C уже даёт водителя, связь, оплату и главное действие; держать Half нет причины.
    "searching", "created", "offered", "accepted" -> TaxiSheetStop.Peek
    // Приехал и ждёт — нужен он сам: имя, номер, кнопка позвонить.
    "arriving" -> TaxiSheetStop.Half
    else -> TaxiSheetStop.Half
}

/** Кадр loc не содержит назначения. Привязываем его к той же подписке, что и точку на карте. */
@Composable
internal fun rememberPassengerTrack(
    order: InstantOrderDto,
    generation: Long,
    enabled: Boolean,
    isCurrent: () -> Boolean,
    subscribe: ((LocationSocket.Peer?) -> Unit) -> (() -> Unit),
): LocationSocket.Peer? {
    val tracking = enabled && order.isActive && order.role == "passenger" && order.driverId != null
    // Новое назначение сразу читает пустую точку, ещё до замены сокета в DisposableEffect.
    val sample = remember(generation, order.id, order.passengerId, order.driverId, order.reassigns, tracking) {
        mutableStateOf<LocationSocket.Peer?>(null)
    }
    val currentSample by rememberUpdatedState(sample)
    val currentOwner by rememberUpdatedState(isCurrent)
    DisposableEffect(sample) {
        if (!tracking) return@DisposableEffect onDispose { }
        val close = subscribe { peer ->
            if (sample === currentSample && (peer == null || (peer.role == "driver" && currentOwner()))) {
                sample.value = peer
            }
        }
        onDispose { close() }
    }
    return sample.value
}

@Composable
internal fun TaxiTripScreen(
    order: InstantOrderDto,
    onCancel: (InstantOrderDto) -> Unit,
    /** Заказ обновился на сервере — экран выше забирает свежую версию. */
    onOrderUpdated: (InstantOrderDto) -> Unit = {},
    onMinimize: () -> Unit = {},
    enableLiveTracking: Boolean = true,
    /** Открыть выбор способа расчёта. Про наличные человек вспоминает уже сидя в машине. */
    onOpenPayments: () -> Unit = {},
    mapContent: (@Composable (Modifier) -> Unit)? = null,
    ownerGeneration: Long? = null,
    isCurrentParent: () -> Boolean = { true },
    readShares: suspend (Int, Long) -> Result<List<com.yuldash.app.data.TripShareDto>> = { id, generation ->
        ApiClient.getInstantShares(id, expectedGeneration = generation)
    },
    shareOperations: InstantShareOperations = DefaultInstantShareOperations,
) {
    val generation = remember { ownerGeneration ?: ApiClient.queueSessionGeneration() }
    val session by ApiClient.sessionChanges.collectAsState()
    if (session != generation || !ApiClient.isCurrentSession(generation) ||
        (ownerGeneration != null && ownerGeneration != generation)) return
    key(order.id, generation) {
        TaxiTripContent(order, onCancel, onOrderUpdated, onMinimize, enableLiveTracking,
            onOpenPayments, mapContent, generation, isCurrentParent, readShares, shareOperations)
    }
}

@Composable
private fun TaxiTripContent(
    order: InstantOrderDto,
    onCancel: (InstantOrderDto) -> Unit,
    onOrderUpdated: (InstantOrderDto) -> Unit,
    onMinimize: () -> Unit,
    enableLiveTracking: Boolean,
    onOpenPayments: () -> Unit,
    mapContent: (@Composable (Modifier) -> Unit)?,
    generation: Long,
    isCurrentParent: () -> Boolean,
    readShares: suspend (Int, Long) -> Result<List<com.yuldash.app.data.TripShareDto>>,
    shareOperations: InstantShareOperations,
) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val target = remember { order.id }
    val currentOrder by rememberUpdatedState(order)
    val currentParent by rememberUpdatedState(isCurrentParent)
    fun isCurrentAction(): Boolean = scope.isActive && ApiClient.isCurrentSession(generation) &&
        currentParent() && currentOrder.id == target &&
        currentOrder.status in setOf("accepted", "arriving", "onboard")
    fun commit(action: () -> Unit) {
        ApiClient.runIfCurrentSession(generation) { if (isCurrentAction()) action() }
    }
    var routeBusy by remember { mutableStateOf(false) }
    val review = rememberTaxiBoardingReview(order, generation)
    val earlyExit = rememberTaxiEarlyExitReview(order, generation)
    val locked = order.boardingDisputeId != null || review.locked
    fun canChange() = isCurrentAction() && !review.locked && currentOrder.boardingDisputeId == null &&
        currentOrder.boardingRevision == order.boardingRevision
    val changeStops = rememberStopChange(order, generation, ::canChange) { routeBusy = it }

    // Ночная поездка: после заката экран и карта приглушаются сами, даже если в телефоне
    // светлая тема. Такси нужнее всего ночью, и белый экран в лицо в половине первого —
    // это то, за что достаётся Яндексу. Считаем по солнцу в точке подачи, а не по часам:
    // в июне здесь светло до одиннадцати, в декабре темнеет в половине пятого.
    val darkOutside = remember(order.id) {
        SunTime.isDark(order.fromLat, order.fromLng, System.currentTimeMillis())
    }
    // Человек может вернуть светлый вид: кому-то с плохим зрением тёмное читать труднее.
    // Насильно ничего не навязываем — только предлагаем разумное по умолчанию.
    var wantsLight by rememberSaveable(order.id) { mutableStateOf(false) }
    val nightRide = darkOutside && !wantsLight

    // Карту можно увести пальцем — и потерять машину из кадра. Кнопка возвращает вид
    // к маршруту: без неё человек оставался с пустым полем вместо своей поездки.
    var recenterTick by remember(order.id) { mutableStateOf(0) }
    var navigatorFollow by rememberSaveable(order.id) { mutableStateOf(order.status == "onboard") }

    // Положение шторки: сначала подходящее фазе, дальше человек командует сам. Смена фазы
    // возвращает подсказку — но только если он не трогал шторку руками: дёргать её под
    // пальцем было бы хамством.
    var stop by remember(order.id) { mutableStateOf(defaultStopFor(order.status)) }
    var userMoved by remember { mutableStateOf(false) }
    LaunchedEffect(order.status) {
        // «Машина на месте» нельзя оставить незаметной в свёрнутой шторке: это новая фаза,
        // где человеку нужны номер, звонок и таймер ожидания. Раскрываем один раз при переходе.
        if (order.status == "arriving") {
            stop = TaxiSheetStop.Half
            userMoved = false
            navigatorFollow = false
        } else if (order.status == "onboard") {
            // После посадки карта становится навигационной: машина остаётся в поле зрения,
            // пока пассажир сам не сдвинет карту.
            stop = TaxiSheetStop.Half
            userMoved = false
            navigatorFollow = true
        } else if (!userMoved) {
            stop = defaultStopFor(order.status)
            navigatorFollow = false
        }
    }

    var showChangeDestination by remember(order.boardingRevision) { mutableStateOf(false) }
    var addingStop by remember(order.boardingRevision) { mutableStateOf(false) }
    var showSafety by remember { mutableStateOf(false) }
    var showShare by remember(order.id) { mutableStateOf(false) }
    var cancelQuote by remember(order.status == "onboard") { mutableStateOf<InstantOrderDto?>(null) }

    val openChat = { commit { NavSignals.openInstantChat.value = target } }
    val callDriver = {
        commit {
            runCatching {
                ctx.startActivity(Intent(Intent.ACTION_DIAL, Uri.parse("tel:${currentOrder.driverPhone}")))
            }
        }
    }

    val driverFix = rememberPassengerTrack(order, generation, enableLiveTracking, ::isCurrentAction) { receive ->
        val socket = com.yuldash.app.data.InstantLocationSocket(
            order.id, ownerGeneration = generation, onPeer = receive,
            onConnected = { connected -> if (!connected) receive(null) },
        )
        socket.connect()
        socket::close
    }
    val carPoint = remember(driverFix) { driverFix?.let { Point(it.lat, it.lng) } }
    val carBearing = driverFix?.bearing

    CompositionLocalProvider(LocalNightRide provides if (nightRide) true else null) {
        TaxiSheetScaffold(
            stop = stop,
            onStopChange = { userMoved = true; stop = it },
            map = { m ->
                if (mapContent != null) {
                    mapContent(m)
                } else {
                    InstantRouteMap(
                        from = taxiOrderMapPoint(order.fromLat, order.fromLng),
                        to = taxiOrderMapPoint(order.toLat, order.toLng),
                        modifier = m,
                        car = carPoint,
                        carBearing = carBearing,
                        recenterTick = recenterTick,
                        followPoint = carPoint,
                        followBearing = carBearing,
                        followEnabled = order.status == "onboard" && navigatorFollow && carPoint != null,
                        onFollowInterrupted = { navigatorFollow = false },
                    )
                }
            },
            halfBodyFraction = if (order.status == "onboard") 0.44f else 0.36f,
            header = {
                if (order.boardingDisputeId != null) TaxiBoardingStatus(order.boardingDisputeId)
                else AnimatedContent(
                    targetState = stop == TaxiSheetStop.Peek,
                    transitionSpec = {
                        fadeIn(tween(CanonMotion.NORMAL))
                            .togetherWith(fadeOut(tween(CanonMotion.QUICK)))
                    },
                    label = "taxiTripCompactToDetailed",
                ) { compact ->
                    if (compact) {
                        TripCompactHeader(
                            order = order,
                            onChat = openChat,
                            onCall = callDriver,
                            onSafety = { commit { showSafety = true } },
                        )
                    } else {
                        TripStatusHeader(order)
                    }
                }
            },
            body = {
                TripDriverCard(
                    order = order,
                    onChat = openChat,
                    onCall = callDriver,
                    onSafety = { commit { showSafety = true } },
                )
                if (order.status == "onboard" && order.boardingDisputeId == null) {
                    TripOnboardRouteSummary(order)
                    InstantRecordedWaiting(order)
                }
                if (order.status == "arriving") {
                    InstantWaitingRow(order)
                }
                TripPriceRow(order, !locked) { if (canChange()) commit(onOpenPayments) }
                TaxiEarlyExitActions(order, generation, earlyExit, !locked && !routeBusy, ::canChange, onOrderUpdated)
                TaxiBoardingAction(order, generation, review, !routeBusy,
                    current = { isCurrentAction() && !routeBusy && currentOrder.boardingRevision == order.boardingRevision },
                    onOrder = onOrderUpdated)
            },
            extra = {
                TripRouteBlock(
                    order = order, enabled = !locked,
                    onChangeDestination = { commit { if (!routeBusy && canChange()) showChangeDestination = true } },
                    onAddStop = { commit { if (!routeBusy && canChange()) addingStop = true } },
                    onRemoveStop = { i ->
                        if (order.stops.getOrNull(i)?.done == false) {
                            changeStops(order.stops.filterIndexed { j, st -> !st.done && j != i }, order.stops)
                        }
                    },
                )
                // Виден только ночью: днём переключать нечего.
                if (darkOutside) {
                    TripLightSwitch(
                        lightNow = wantsLight,
                        onToggle = { wantsLight = !wantsLight },
                    )
                }
                // Просил сменить адрес, водитель молчит — можно отозвать просьбу.
                if (!locked) key(order.pendingToText, order.pendingAskedAt) {
                    TripDestinationPending(order, onOrderUpdated, generation) {
                        canChange() && currentOrder.pendingToText == order.pendingToText &&
                            currentOrder.pendingAskedAt == order.pendingAskedAt && order.pendingToText.isNotBlank()
                    }
                }
                // Водитель забыл нажать «Завершить» — пассажир закрывает поездку сам.
                if (!locked && !earlyExit.locked && !order.hasPendingEarlyExit) TripFinishedPrompt(order, onOrderUpdated, generation) {
                    canChange() && !earlyExit.locked && !currentOrder.hasPendingEarlyExit && currentOrder.status == "onboard" && currentOrder.passengerCanClose
                }
                TripCancelButton(
                    order = order,
                    onCancel = { commit { if (currentOrder.status != "onboard") onCancel(order) } },
                    onConfirmNeeded = { commit { if (currentOrder.status != "onboard") cancelQuote = order } },
                )
            },
            footer = {
                if (order.status == "accepted" || order.status == "arriving") {
                    TripImComingButton(order.id, generation) {
                        isCurrentAction() && currentOrder.status in setOf("accepted", "arriving")
                    }
                }
            },
            hasFooter = order.status == "accepted" || order.status == "arriving",
            overlay = {
                if (stop == TaxiSheetStop.Peek && order.boardingDisputeId == null) {
                    TripMapStatusPill(
                        order = order,
                        modifier = Modifier
                            .align(Alignment.TopCenter)
                            .statusBarsPadding()
                            .padding(horizontal = 84.dp, vertical = CanonSpace.lg),
                    )
                }
                TripMinimizeButton(
                    onClick = { commit(onMinimize) },
                    modifier = Modifier.align(Alignment.TopStart)
                        .statusBarsPadding()
                        .padding(CanonSpace.lg),
                )
                // SOS — поверх всего и всегда на виду. Единственная кнопка, которую мы НЕ прячем
                // под «Безопасность»: у Яндекса до 112 два тапа, а это на один больше, чем есть
                // у человека в беде.
                TripSosButton(
                    onClick = { commit { NavSignals.openSosForOrder.value = NavSignals.TaxiSos(target, generation) } },
                    modifier = Modifier.align(Alignment.TopEnd)
                        .statusBarsPadding()
                        .padding(CanonSpace.lg),
                )
                TripRecenterButton(
                    following = order.status == "onboard" && navigatorFollow,
                    onClick = {
                        if (order.status == "onboard") navigatorFollow = true
                        recenterTick++
                    },
                    modifier = Modifier.align(Alignment.TopEnd)
                        .statusBarsPadding()
                        .padding(top = 80.dp, end = CanonSpace.lg),
                )
            },
        )
    }

    // ---- всё, что открывается поверх ----
    if (!locked && showChangeDestination) {
        ChangeDestinationSheet(
            order = order,
            onDismiss = { showChangeDestination = false },   // всегда, даже после смены фазы: иначе невидимое окно поверх экрана
            ownerGeneration = generation,
            isCurrentParent = { canChange() && showChangeDestination },
            // Экран сам переспросит сервер через пару секунд — новую цену и адрес возьмёт
            // оттуда, а не из нашего локального предположения.
            onChanged = {},
        )
    }
    if (!locked && addingStop) {
        PickStopSheet(
            onDismiss = { commit { addingStop = false } },
            ownerGeneration = generation,
            isCurrentParent = { canChange() && addingStop },
            onPicked = { hit ->
                commit {
                    if (addingStop) {
                        addingStop = false
                        changeStops(order.stops.filter { !it.done } +
                            com.yuldash.app.data.TaxiStop(hit.lat, hit.lon, hit.title), order.stops)
                    }
                }
            },
        )
    }
    if (showSafety) {
        TripSafetySheet(
            orderId = order.id,
            forOther = order.forOther,
            ownerGeneration = generation,
            isCurrentParent = { isCurrentAction() && showSafety },
            onShare = { commit { if (showSafety) { showSafety = false; showShare = true } } },
            onDismiss = { commit { showSafety = false } },
        )
    }
    if (showShare) {
        InstantShareDialog(orderId = order.id, onDismiss = { commit { showShare = false } },
            ownerGeneration = generation, isCurrentParent = { isCurrentAction() && showShare }, readShares = readShares,
            operations = shareOperations)
    }
    cancelQuote?.let { quote ->
        TripPaidCancelDialog(
            order = quote,
            onDismiss = { commit { if (cancelQuote === quote) cancelQuote = null } },
            onConfirm = {
                commit {
                    if (cancelQuote === quote && currentOrder.status != "onboard") {
                        cancelQuote = null
                        onCancel(quote)
                    }
                }
            },
        )
    }
}

/**
 * Состояние C: карта остаётся главным экраном, а шторка показывает только то, что нужно
 * прямо сейчас — кто едет, как связаться, сколько приготовить и где безопасность.
 */
@Composable
private fun TripCompactHeader(
    order: InstantOrderDto,
    onChat: () -> Unit,
    onCall: () -> Unit,
    onSafety: () -> Unit,
) {
    val fallback = appText("Водитель", "Йөрөтөүсе")
    val verifiedLabel = appText("Проверен", "Тикшерелгән")
    val chatLabel = appText("Написать", "Яҙырға")
    val chatDescription = appText("Написать водителю", "Йөрөтөүсегә яҙырға")
    val callLabel = appText("Позвонить", "Шылтыратыу")
    val callDescription = appText("Позвонить водителю", "Йөрөтөүсегә шылтыратыу")

    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
        Row(
            Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
        ) {
            TripDriverAvatar(url = order.driverAvatar, name = order.driverName)
            Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        order.driverName.ifBlank { fallback },
                        style = CanonHeading,
                        color = CanonText,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f, fill = false),
                    )
                    if (order.driverVerified) {
                        Spacer(Modifier.width(CanonSpace.xs))
                        Icon(
                            Icons.Default.Verified,
                            contentDescription = verifiedLabel,
                            tint = CanonGreen2,
                            modifier = Modifier.size(16.dp),
                        )
                    }
                }
                val ratingAndCar = buildList {
                    if (order.driverRating > 0) {
                        add("★ " + String.format(java.util.Locale.US, "%.1f", order.driverRating))
                    }
                    if (order.driverCar.isNotBlank()) add(order.driverCar)
                }.joinToString("  ·  ")
                if (ratingAndCar.isNotBlank()) {
                    Text(
                        ratingAndCar,
                        style = CanonMicro,
                        color = CanonMuted,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                val colorAndPlate = buildList {
                    if (order.driverCarColor.isNotBlank()) add(order.driverCarColor)
                    if (order.driverPlate.isNotBlank()) add(order.driverPlate)
                }.joinToString("  ·  ")
                if (colorAndPlate.isNotBlank()) {
                    Text(
                        colorAndPlate,
                        style = CanonMicro,
                        color = CanonMuted,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            TripCompactAction(
                icon = Icons.Default.ChatBubble,
                label = chatLabel,
                description = chatDescription,
                onClick = onChat,
            )
            if (order.driverPhone.isNotBlank()) {
                TripCompactAction(
                    icon = Icons.Default.Phone,
                    label = callLabel,
                    description = callDescription,
                    onClick = onCall,
                )
            }
        }
        TripCompactPaymentSafety(order = order, onSafety = onSafety)
    }
}

/** Маленькое действие C: тонкая иконка, но честная тач-цель 48dp и видимая подпись. */
@Composable
private fun TripCompactAction(
    icon: ImageVector,
    label: String,
    description: String,
    onClick: () -> Unit,
) {
    Column(
        modifier = Modifier.width(64.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Surface(
            onClick = onClick,
            shape = CircleShape,
            color = CanonMint,
            modifier = Modifier.minimumInteractiveComponentSize().size(48.dp),
        ) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Icon(icon, contentDescription = description, tint = CanonGreen2, modifier = Modifier.size(20.dp))
            }
        }
        Spacer(Modifier.height(CanonSpace.xs))
        Text(
            label,
            style = CanonMicro,
            color = CanonMutedStrong,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

/** Цена и безопасность в одной спокойной строке — две соседние вещи, не две тяжёлые карточки. */
@Composable
private fun TripCompactPaymentSafety(order: InstantOrderDto, onSafety: () -> Unit) {
    val safetyLabel = appText("Безопасность", "Именлек")
    val payment = "${formatTaxiKop(order.passengerPayKop)}  ·  ${PayMethods.title(order.paymentMethod)}"
    Surface(color = CanonBg, shape = CanonItemShape, modifier = Modifier.fillMaxWidth()) {
        Row(
            Modifier.fillMaxWidth().padding(start = CanonSpace.md, end = CanonSpace.xs),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(
                payMethodIcon(order.paymentMethod),
                contentDescription = null,
                tint = CanonGreen2,
                modifier = Modifier.size(18.dp),
            )
            Spacer(Modifier.width(CanonSpace.sm))
            Text(
                payment,
                style = CanonBodyStrong,
                color = CanonText,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            Surface(
                onClick = onSafety,
                shape = CanonFieldShape,
                color = CanonBg,
                modifier = Modifier.minimumInteractiveComponentSize().heightIn(min = 48.dp),
            ) {
                Row(
                    Modifier.padding(horizontal = CanonSpace.sm),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(CanonSpace.xs),
                ) {
                    Icon(
                        Icons.Default.Shield,
                        contentDescription = null,
                        tint = CanonGreen2,
                        modifier = Modifier.size(18.dp),
                    )
                    Text(safetyLabel, style = CanonMicro, color = CanonGreen2, maxLines = 1)
                }
            }
        }
    }
}

/** Плавающий статус C: не перекрывает маршрут и освобождает шторку от повторного заголовка. */
@Composable
private fun TripMapStatusPill(order: InstantOrderDto, modifier: Modifier = Modifier) {
    val fallback = appText("Водитель", "Йөрөтөүсе")
    val who = order.driverName.ifBlank { fallback }
    val status = when (order.status) {
        "arriving" -> taxiArrivalTitle(order)
        "onboard" -> appText("В пути", "Юлда")
        else -> appText("$who едет", "$who килә")
    }
    Surface(
        color = CanonSurface,
        shape = CanonItemShape,
        shadowElevation = CanonDepth.raised,
        border = BorderStroke(1.dp, CanonBorder),
        modifier = modifier,
    ) {
        Row(
            Modifier.padding(horizontal = CanonSpace.md, vertical = CanonSpace.sm),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
        ) {
            Text(
                status,
                style = CanonBodyStrong,
                color = CanonText,
                maxLines = if (order.awaitingPickupCheck) 3 else 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f, fill = false),
            )
            if (order.etaMin > 0 && order.status == "accepted") {
                AnimatedContent(targetState = order.etaMin.toInt(), label = "tripMapEta") { minutes ->
                    Text(appText("$minutes мин", "$minutes мин"), style = CanonBodyStrong, color = CanonGreen2)
                }
            }
        }
    }
}

/**
 * Статус — одной крупной строкой и минутами. Шкалы прогресса убраны обе: их было две подряд,
 * с разными наборами шагов, и человек всё равно следит за одним числом «сколько ждать».
 */
@Composable
private fun TripStatusHeader(order: InstantOrderDto) {
    val fallback = appText("Водитель", "Йөрөтөүсе")
    val who = order.driverName.ifBlank { fallback }
    val eta = order.etaMin.toInt().coerceAtLeast(0)
    val arrivalClock = remember(order.id, eta) {
        if (eta > 0) {
            java.time.LocalTime.now().plusMinutes(eta.toLong())
                .format(java.time.format.DateTimeFormatter.ofPattern("HH:mm"))
        } else null
    }
    val title = when (order.status) {
        "accepted" -> if (eta > 0) {
            appText("$who будет через $eta мин", "$who $eta минуттан була")
        } else {
            appText("$who едет к тебе", "$who һиңә килә")
        }
        "arriving" -> taxiArrivalTitle(order)
        "onboard" -> if (eta > 0) appText("В пути · $eta мин", "Юлда · $eta мин")
                     else appText("В пути", "Юлда")
        else -> appText("Водитель едет", "Йөрөтөүсе килә")
    }
    val subtitle = when (order.status) {
        "accepted" -> appText("Едет к тебе", "Һиңә килә")
        "arriving" -> if (order.awaitingPickupCheck) "" else appText("Можно выходить", "Сығырға була")
        "onboard" -> arrivalClock?.let {
            appText("Приедем около $it", "$it тирәһендә барып етәбеҙ")
        } ?: appText("Следим за маршрутом", "Юлды күҙәтәбеҙ")
        else -> ""
    }
    Column(Modifier.fillMaxWidth()) {
        // Смена фазы — главное событие экрана. Мгновенная подмена надписи читалась как сбой,
        // поэтому это движение вверх, а не щелчок.
        AnimatedContent(
            targetState = title,
            transitionSpec = {
                (fadeIn(tween(CanonMotion.NORMAL)) + slideInVertically(tween(CanonMotion.SLOW)) { it / 3 })
                    .togetherWith(fadeOut(tween(CanonMotion.QUICK)))
            },
            label = "tripPhaseTitle",
        ) { t ->
            Text(
                t,
                style = CanonTitle,
                color = CanonText,
                maxLines = if (order.awaitingPickupCheck) Int.MAX_VALUE else 2,
                overflow = TextOverflow.Ellipsis,
            )
        }
        if (subtitle.isNotBlank()) {
            Spacer(Modifier.height(CanonSpace.xs))
            Text(subtitle, style = CanonCaption, color = CanonMuted)
        }
    }
}

/** Вариант B во время движения: адрес назначения виден без раскрытия полной шторки. */
@Composable
private fun TripOnboardRouteSummary(order: InstantOrderDto) {
    val destination = order.toText.ifBlank { appText("Точка назначения", "Барыу нөктәһе") }
    Surface(color = CanonBg, shape = CanonItemShape, modifier = Modifier.fillMaxWidth()) {
        Row(
            Modifier.fillMaxWidth().padding(CanonSpace.md),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(CanonSpace.md),
        ) {
            Box(
                Modifier.size(40.dp).background(CanonTaxiBg, CircleShape),
                contentAlignment = Alignment.Center,
            ) {
                Icon(Icons.Default.Place, contentDescription = null, tint = CanonTaxiText, modifier = Modifier.size(20.dp))
            }
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
                Text(appText("Едем к месту", "Барыу урынына барабыҙ"), style = CanonMicro, color = CanonMuted)
                Text(destination, style = CanonBodyStrong, color = CanonText, maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
        }
    }
}

/**
 * Кто едет. Фото, имя, стаж, землячество, машина, госномер — и три кнопки связи.
 *
 * Стаж и «свой» здесь не украшение: человек садится в чужую машину, часто ночью, часто
 * в райцентре, где такси приезжает одно на весь город. «312 поездок» и «из Баймака» говорят
 * ему больше, чем звёздочка рейтинга, — и это ровно то, чего федеральная служба показать
 * не может.
 */
@Composable
private fun TripDriverCard(
    order: InstantOrderDto,
    onChat: () -> Unit,
    onCall: () -> Unit,
    onSafety: () -> Unit,
) {
    val nameFallback = appText("Водитель", "Йөрөтөүсе")
    val verifiedLabel = appText("Проверен", "Тикшерелгән")
    val chatLabel = appText("Написать", "Яҙырға")
    val chatDescription = appText("Написать водителю", "Йөрөтөүсегә яҙырға")
    val callLabel = appText("Позвонить", "Шылтыратыу")
    val callDescription = appText("Позвонить водителю", "Йөрөтөүсегә шылтыратыу")
    val safetyLabel = appText("Безопасность", "Именлек")
    val fromLabel = order.driverFrom.trim()

    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            TripDriverAvatar(url = order.driverAvatar, name = order.driverName)
            Spacer(Modifier.width(CanonSpace.md))
            Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        order.driverName.ifBlank { nameFallback },
                        style = CanonHeading,
                        color = CanonText,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f, fill = false),
                    )
                    if (order.driverVerified) {
                        Spacer(Modifier.width(CanonSpace.xs))
                        Icon(
                            Icons.Default.Verified,
                            contentDescription = verifiedLabel,
                            tint = CanonGreen2,
                            modifier = Modifier.size(16.dp),
                        )
                    }
                }
                // Доверие двумя строками, а не одной. Одной — не влезало: «★ 4.8 · 312 поездок ·
                // Бай…» обрывалось ровно на городе, то есть на самом ценном. Рядом ещё госномер,
                // и места на всё в одну строку нет ни на одном телефоне.
                val rated = buildList {
                    if (order.driverRating > 0) {
                        add("★ " + String.format(java.util.Locale.US, "%.1f", order.driverRating))
                    }
                    if (order.driverTrips > 0) add(tripsPhrase(order.driverTrips))
                }.joinToString("  ·  ")
                if (rated.isNotBlank()) {
                    Text(rated, style = CanonCaption, color = CanonMuted,
                         maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                // Марка и цвет остаются одной короткой строкой. Город вынесен ниже отдельно:
                // рядом с крупным госномером длинная общая строка обрезалась как «Ба…».
                val car = buildList {
                    if (order.driverCar.isNotBlank()) add(order.driverCar)
                    if (order.driverCarColor.isNotBlank()) add(order.driverCarColor)
                }.joinToString("  ·  ")
                if (car.isNotBlank()) {
                    Text(car, style = CanonCaption, color = CanonMuted,
                         maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                if (fromLabel.isNotBlank()) {
                    Text(fromLabel, style = CanonMicro, color = CanonGreen2, maxLines = 1)
                }
            }
            // ГОСНОМЕР — по нему узнают машину во дворе. «Белая Гранта» не помогает, когда
            // во дворе три белых Гранты.
            if (order.driverPlate.isNotBlank()) {
                Spacer(Modifier.width(CanonSpace.sm))
                Surface(color = CanonTaxiBg, shape = RoundedCornerShape(8.dp)) {
                    Text(
                        order.driverPlate,
                        // CanonTaxiText, а не CanonTaxiInk: ink рассчитан на жёлтый CanonTaxi,
                        // здесь подложка CanonTaxiBg — в тёмной теме контраст падал до 1.05,
                        // то есть номер был не виден совсем.
                        style = CanonBodyStrong,
                        color = CanonTaxiText,
                        modifier = Modifier.padding(horizontal = CanonSpace.sm, vertical = CanonSpace.xs),
                    )
                }
            }
        }
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
        ) {
            TripLabeledAction(
                icon = Icons.Default.ChatBubble,
                label = chatLabel,
                description = chatDescription,
                onClick = onChat,
                modifier = Modifier.weight(1f),
            )
            if (order.driverPhone.isNotBlank()) {
                TripLabeledAction(
                    icon = Icons.Default.Phone,
                    label = callLabel,
                    description = callDescription,
                    onClick = onCall,
                    modifier = Modifier.weight(1f),
                )
            }
            TripLabeledAction(
                icon = Icons.Default.Shield,
                label = safetyLabel,
                description = safetyLabel,
                onClick = onSafety,
                modifier = Modifier.weight(1f),
            )
        }
    }
}

/** Фото водителя, а без фото — буква имени. Пустой серый кружок читается как «нет данных». */
@Composable
private fun TripDriverAvatar(url: String, name: String) {
    val label = appText("Фото водителя", "Йөрөтөүсе фотоһы")
    Surface(shape = CircleShape, color = CanonMint, modifier = Modifier.size(56.dp)) {
        if (url.isNotBlank()) {
            coil.compose.AsyncImage(
                model = url,
                contentDescription = label,
                contentScale = androidx.compose.ui.layout.ContentScale.Crop,
                modifier = Modifier.fillMaxSize(),
            )
        } else {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text(
                    name.trim().take(1).uppercase().ifBlank { "?" },
                    style = CanonHeading,
                    color = CanonGreen2,
                )
            }
        }
    }
}

/** Действие A: подпись не заставляет угадывать иконку, круг остаётся лёгким, а не кнопкой-плитой. */
@Composable
private fun TripLabeledAction(
    icon: ImageVector,
    label: String,
    description: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Surface(
            onClick = onClick,
            shape = CircleShape,
            color = CanonMint,
            modifier = Modifier.minimumInteractiveComponentSize().size(48.dp),
        ) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Icon(icon, contentDescription = description, tint = CanonGreen2, modifier = Modifier.size(20.dp))
            }
        }
        Spacer(Modifier.height(CanonSpace.xs))
        Text(
            label,
            style = CanonMicro,
            color = CanonMutedStrong,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

/**
 * Сколько отдать водителю. Раньше в активном заказе суммы не было вообще: человек садился
 * в машину и вспоминал цену по памяти, а со скидкой по промокоду это прямой спор на дороге.
 */
@Composable
private fun TripPriceRow(order: InstantOrderDto, enabled: Boolean, onOpenPayments: () -> Unit = {}) {
    if (order.hasPromoDiscount) {
        TaxiPromoPayRow(
            order = order, forDriver = false, waitingShownSeparately = !enabled || order.waitingFeeKop > 0,
            showPayoutDetail = enabled,
        )
        return
    }
    Surface(
        onClick = onOpenPayments, enabled = enabled,
        color = CanonBg,
        shape = CanonItemShape,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            Modifier.fillMaxWidth().padding(CanonSpace.md),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
        ) {
            Icon(
                payMethodIcon(order.paymentMethod),
                contentDescription = null,
                tint = CanonGreen2,
                modifier = Modifier.size(20.dp),
            )
            Text(
                formatTaxiKop(order.passengerPayKop),
                style = CanonHeading,
                color = CanonText,
                maxLines = 1,
            )
            Text("·", style = CanonBody, color = CanonMuted)
            // `PayMethods.title`, а не `payMethodLabel`: второй знает только наличные и СБП,
            // и оплата картой либо корпоративный счёт показывались как «Договоримся» —
            // ровно та размытая формулировка, ради ухода от которой всё и делалось.
            Text(
                PayMethods.title(order.paymentMethod),
                style = CanonBody,
                color = CanonMuted,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            // Стрелка — единственное, что говорит «сюда можно нажать». Без неё строка
            // кликабельна, но выглядит надписью, и способ никто не меняет.
            if (enabled) Icon(
                Icons.Default.KeyboardArrowRight,
                contentDescription = appText("Сменить способ", "Ысулды алмаштырырға"),
                tint = CanonMuted,
                modifier = Modifier.size(20.dp),
            )
        }
    }
}

/** «Уже выхожу» — водитель узнаёт, что человек спускается, и не начинает считать простой зря. */
@Composable
private fun TripImComingButton(orderId: Int, generation: Long, isCurrentParent: () -> Boolean) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val currentParent by rememberUpdatedState(isCurrentParent)
    fun isCurrent(): Boolean = scope.isActive && ApiClient.isCurrentSession(generation) && currentParent()
    fun commit(action: () -> Unit) {
        ApiClient.runIfCurrentSession(generation) { if (isCurrent()) action() }
    }
    var sent by remember(orderId) { mutableStateOf(false) }
    var sending by remember(orderId) { mutableStateOf(false) }
    val label = if (sent) appText("Водитель предупреждён", "Йөрөтөүсегә әйтелде")
                else appText("Уже выхожу", "Сығып киләм")
    val failed = appText("Не получилось предупредить. Повтори.", "Әйтеп булманы. Ҡабатла.")
    AppButton(
        text = label,
        onClick = {
            if (!isCurrent() || sent || sending) return@AppButton
            sending = true
            scope.launch {
                if (!isCurrent()) return@launch
                val result = ApiClient.instantImComing(orderId, expectedGeneration = generation)
                commit {
                    result.onSuccess { sent = true }
                        .onFailure { android.widget.Toast.makeText(ctx, serverSaid(it, failed), android.widget.Toast.LENGTH_LONG).show() }
                    sending = false
                }
            }
        },
        icon = Icons.AutoMirrored.Filled.DirectionsWalk,
        loading = sending,
        enabled = !sent,
        style = AppButtonStyle.Primary,
        height = 52.dp,
    )
}

/** Маршрут: откуда, остановки, куда. Отсюда же меняют адрес и добавляют остановку. */
@Composable
private fun TripRouteBlock(
    order: InstantOrderDto, enabled: Boolean,
    onChangeDestination: () -> Unit,
    onAddStop: () -> Unit,
    onRemoveStop: (Int) -> Unit,
) {
    val active = enabled && order.status in setOf("accepted", "arriving", "onboard")
    val removeLabel = appText("Убрать остановку", "Туҡталышты алыу")
    val changeLabel = appText("Изменить адрес", "Адресты үҙгәртеү")
    Surface(color = CanonBg, shape = CanonItemShape, modifier = Modifier.fillMaxWidth()) {
        Column(
            Modifier.fillMaxWidth().padding(CanonSpace.md),
            verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
        ) {
            MobilityRouteTimeline(from = order.fromText, to = order.toText, compact = true)
            // Проеденную остановку убрать нельзя — уже проехали, спорить не о чем.
            order.stops.forEachIndexed { i, st ->
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
                ) {
                    Icon(
                        Icons.Default.Place,
                        contentDescription = null,
                        tint = if (st.done) CanonMuted else CanonGreen2,
                        modifier = Modifier.size(18.dp),
                    )
                    Text(
                        st.text,
                        style = CanonBody,
                        color = if (st.done) CanonMuted else CanonText,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    if (active && !st.done) {
                        Surface(
                            onClick = { onRemoveStop(i) },
                            shape = CircleShape,
                            color = CanonBg,
                            modifier = Modifier.minimumInteractiveComponentSize(),
                        ) {
                            Icon(
                                Icons.Default.Close,
                                contentDescription = removeLabel,
                                tint = CanonMuted,
                                modifier = Modifier.padding(CanonSpace.md).size(18.dp),
                            )
                        }
                    }
                }
            }
            if (active) {
                Column {
                    TextButton(onClick = onAddStop, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) {
                        Icon(Icons.Default.Add, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(CanonSpace.xs))
                        Text(
                            if (order.stops.isEmpty()) appText("Заехать по пути", "Юлда инеп сығыу")
                            else appText("Ещё остановка", "Тағы туҡталыш"),
                            style = CanonBody,
                            color = CanonGreen2,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    TextButton(onClick = onChangeDestination, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) {
                        Icon(Icons.Default.SwapHoriz, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(CanonSpace.xs))
                        Text(changeLabel, style = CanonBody, color = CanonGreen2, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
        }
    }
}

/** Отмена. Поздняя стоит денег — говорим это ДО тапа, а не после. */
/**
 * «Ждём ответа водителя» по крупной смене адреса — и кнопка передумать.
 *
 * Раньше пассажир нажимал «Спросить водителя», шторка закрывалась — и всё. Ни слова о том,
 * что вопрос ушёл, сколько его ждут и как его снять; человек ехал в тишине к старому адресу,
 * не понимая, услышали его или нет (аудит сценариев 30.08).
 *
 * Живой счётчик «ждём N минут» — единственный честный сигнал: срока ответа мы обещать не
 * можем, водитель за рулём и смотрит на дорогу, а не в телефон.
 */
@Composable
private fun TripDestinationPending(order: InstantOrderDto, onWithdrawn: (InstantOrderDto) -> Unit, generation: Long, isCurrentParent: () -> Boolean) {
    if (order.pendingToText.isBlank()) return
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val currentParent by rememberUpdatedState(isCurrentParent)
    fun isCurrent(): Boolean = scope.isActive && ApiClient.isCurrentSession(generation) && currentParent()
    fun commit(action: () -> Unit) {
        ApiClient.runIfCurrentSession(generation) { if (isCurrent()) action() }
    }
    var busy by remember(order.id) { mutableStateOf(false) }
    var withdrawn by remember { mutableStateOf(false) }
    val failMsg = appText("Не получилось снять вопрос. Проверь связь.",
                          "Һорауҙы алып ташлап булманы. Бәйләнеште тикшер.")

    // Минуты ожидания тикают сами: статичная надпись «ждём» через десять минут выглядит
    // как зависшее приложение.
    val askedMs = remember(order.pendingAskedAt) { order.pendingAskedAt?.let(::parseIsoUtcMillis) }
    var minutes by remember(order.pendingAskedAt) { mutableIntStateOf(0) }
    LaunchedEffect(askedMs) {
        val start = askedMs ?: return@LaunchedEffect
        while (true) {
            minutes = ((System.currentTimeMillis() - start) / 60_000L).toInt().coerceAtLeast(0)
            delay(20_000L)
        }
    }
    // Хвост «· ждём N мин» появляется только со второй минуты: «ждём 0 мин» — это шум.
    val хвостRu = if (minutes > 0) " · ждём $minutes мин" else ""
    val хвостBa = if (minutes > 0) " · $minutes мин көтәбеҙ" else ""

    Surface(color = CanonWarnBg, shape = CanonItemShape,
            border = BorderStroke(1.dp, CanonWarn.copy(alpha = 0.35f)),
            modifier = Modifier.fillMaxWidth()) {
        Column(
            Modifier.padding(CanonSpace.lg),
            verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp, color = CanonWarn)
                Spacer(Modifier.width(CanonSpace.sm))
                Text(
                    appText("Спросили водителя про новый адрес",
                            "Йөрөтөүсенән яңы адрес хаҡында һораныҡ"),
                    style = CanonBody, fontWeight = FontWeight.Bold, color = CanonText,
                )
            }
            Text(
                appText(
                    "${order.pendingToText} · ${order.pendingPrice} \u20BD$хвостRu",
                    "${order.pendingToText} · ${order.pendingPrice} һум$хвостBa",
                ),
                style = CanonCaption, color = CanonMuted,
            )
            Text(
                appText("Он за рулём и ответит, когда сможет. Пока едем по старому адресу.",
                        "Ул руль артында, мөмкинлек тыуғас яуап бирер. Әлегә элекке адрес буйынса барабыҙ."),
                style = CanonCaption, color = CanonMuted,
            )
            TextButton(
                enabled = !busy && !withdrawn,
                onClick = {
                    if (!isCurrent() || busy || withdrawn) return@TextButton
                    busy = true
                    scope.launch {
                        if (!isCurrent()) return@launch
                        val result = ApiClient.withdrawDestination(order.id, generation, order.boardingRevision)
                        if (!isCurrent()) return@launch
                        val fresh = if (result.isSuccess) ApiClient.getInstantOrder(order.id, expectedGeneration = generation).getOrNull() else null
                        commit {
                            if (fresh?.id == order.id) { withdrawn = true; onWithdrawn(fresh) }
                            result.onFailure { Toast.makeText(ctx, serverSaid(it, failMsg), Toast.LENGTH_LONG).show() }
                            busy = false
                        }
                    }
                },
                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
            ) {
                Text(appText("Передумал, едем как ехали", "Уйланым, элеккесә барабыҙ"),
                     style = CanonButton, color = CanonMuted)
            }
        }
    }
}

/**
 * «Поездка закончилась?» — выход из «В пути», когда водитель не нажал «Завершил».
 *
 * Довёз, высадил, уехал — и не закрыл поездку: сел телефон, отвлёкся, удалил приложение.
 * Пассажир после этого заперт: оценить нельзя, новую машину заказать нельзя, а само собой
 * это рассасывалось только ночной уборкой через 12 часов (аудит сценариев 30.08).
 *
 * Кнопку показывает СЕРВЕР (`passengerCanClose`) и только после расчётного времени поездки
 * плюс запас — посреди дороги её не будет. Спрашиваем подтверждением, а не одним тапом:
 * закрытие поездки необратимо и начисляет водителю комиссию.
 */
@Composable
private fun TripFinishedPrompt(order: InstantOrderDto, onClosed: (InstantOrderDto) -> Unit, generation: Long, isCurrentParent: () -> Boolean) {
    if (!order.passengerCanClose) return
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val currentParent by rememberUpdatedState(isCurrentParent)
    fun isCurrent(): Boolean = scope.isActive && ApiClient.isCurrentSession(generation) && currentParent()
    fun commit(action: () -> Unit) {
        ApiClient.runIfCurrentSession(generation) { if (isCurrent()) action() }
    }
    var ask by remember(order.id) { mutableStateOf(false) }
    var busy by remember(order.id) { mutableStateOf(false) }
    val failMsg = appText("Не получилось закрыть поездку. Проверь связь.",
                          "Сәфәрҙе ябып булманы. Бәйләнеште тикшер.")

    Surface(color = CanonMint, shape = CanonItemShape, modifier = Modifier.fillMaxWidth()) {
        Column(
            Modifier.padding(CanonSpace.lg),
            verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
        ) {
            Text(
                appText("Кажется, поездка уже закончилась", "Күрәһең, сәфәр тамамланған"),
                style = CanonBody, fontWeight = FontWeight.Bold, color = CanonGreen2,
            )
            Text(
                appText(
                    "Едешь дольше расчётного времени. Если поездка закончилась, а водитель " +
                        "не отметил это — закрой её сам, чтобы оценить поездку и заказать снова.",
                    "Иҫәпләнгән ваҡыттан оҙағыраҡ бараһың. Әгәр сәфәр тамамланған, ә водитель " +
                        "быны билдәләмәгән — үҙең яп, шунан сәфәрҙе баһалап, яңынан заказ итә алаһың.",
                ),
                style = CanonCaption, color = CanonMuted,
            )
            TextButton(
                onClick = { commit { if (!busy) ask = true } },
                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
            ) {
                Text(
                    appText("Поездка закончилась", "Сәфәр тамамланды"),
                    style = CanonButton, color = CanonGreen2,
                )
            }
        }
    }

    if (ask) {
        AlertDialog(
            onDismissRequest = { commit { if (!busy) ask = false } },
            containerColor = CanonSurface,
            title = {
                Text(appText("Закрыть поездку?", "Сәфәрҙе ябырғамы?"),
                     style = CanonHeading, color = CanonText)
            },
            text = {
                Text(
                    appText(
                        "Отметим, что поездка закончилась. Вернуть это уже нельзя — водителю начислится " +
                            "комиссия за поездку, как при обычном завершении.",
                        "Сәфәр тамамланғанын билдәләйбеҙ. Быны кире ҡайтарып булмай — водителгә " +
                            "ғәҙәти тамамлауҙағы кеүек комиссия иҫәпләнәсәк.",
                    ),
                    style = CanonCaption, color = CanonMuted,
                )
            },
            confirmButton = {
                TextButton(
                    enabled = !busy,
                    onClick = {
                        if (!isCurrent() || !ask || busy) return@TextButton
                        busy = true
                        scope.launch {
                            if (!isCurrent()) return@launch
                            val result = ApiClient.instantPassengerDone(order.id, generation, order.boardingRevision)
                            commit {
                                result.onSuccess { if (it.canReplaceTaxiOrder(current = order)) { ask = false; onClosed(it) } }
                                    .onFailure { Toast.makeText(ctx, serverSaid(it, failMsg), Toast.LENGTH_LONG).show() }
                                busy = false
                            }
                        }
                    },
                ) {
                    Text(appText("Да, закончилась", "Эйе, тамамланды"),
                         style = CanonButton, color = CanonGreen2)
                }
            },
            dismissButton = {
                TextButton(enabled = !busy, onClick = { commit { if (!busy) ask = false } }) {
                    Text(appText("Ещё едем", "Әле барабыҙ"), style = CanonButton, color = CanonMuted)
                }
            },
        )
    }
}

@Composable
private fun TripCancelButton(
    order: InstantOrderDto,
    onCancel: () -> Unit,
    onConfirmNeeded: () -> Unit,
) {
    if (order.status == "onboard") return
    val fee = formatTaxiKop(order.cancelFeeNowKop)
    val label = if (order.cancelFeeNowKop > 0) appText("Отменить · $fee", "Кире алыу · $fee")
                else appText("Отменить заказ", "Заказды кире алыу")
    OutlinedButton(
        onClick = { if (order.cancelFeeNowKop > 0) onConfirmNeeded() else onCancel() },
        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
        shape = CanonFieldShape,
        border = BorderStroke(1.dp, CanonRed.copy(alpha = 0.4f)),
    ) {
        Text(label, style = CanonButton, color = CanonRed)
    }
}

/** SOS поверх карты. Всегда на виду и всегда в одном месте — его ищут не глазами, а рукой. */
@Composable
private fun TripSosButton(onClick: () -> Unit, modifier: Modifier = Modifier) {
    val label = appText("Экстренная помощь", "Ашығыс ярҙам")
    Surface(
        onClick = onClick,
        shape = CircleShape,
        color = CanonSurface,
        shadowElevation = CanonDepth.raised,
        border = BorderStroke(1.dp, CanonRed.copy(alpha = 0.5f)),
        modifier = modifier.minimumInteractiveComponentSize().size(52.dp),
    ) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text("SOS", style = CanonBodyStrong, color = CanonRed)
        }
    }
}

/**
 * «Безопасность» — всё, кроме SOS.
 *
 * Здесь мы намеренно расходимся с Яндексом. У них под этой кнопкой лежит и 112 тоже, то есть
 * до вызова полиции два тапа. Мы вынесли SOS наружу, а внутрь убрали то, что делают спокойно
 * и осознанно: отправить маршрут близкому и позвать помощь на трассе.
 */
@Composable
private fun TripSafetySheet(
    orderId: Int,
    forOther: Boolean,
    ownerGeneration: Long,
    isCurrentParent: () -> Boolean,
    onShare: () -> Unit,
    onDismiss: () -> Unit,
) {
    val title = appText("Безопасность", "Именлек")
    val shareTitle = appText("Поделиться поездкой", "Сәфәр менән бүлешеү")
    val shareBody = appText(
        "Близкий увидит на карте, где ты едешь, и когда приедешь.",
        "Яҡының картала ҡайҙа барғаныңды һәм ҡасан етеүеңде күрер.",
    )
    val closeLabel = appText("Закрыть", "Ябырға")
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = CanonSurface,
        title = { Text(title, style = CanonHeading, color = CanonText) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
                Surface(
                    onClick = onShare,
                    color = CanonBg,
                    shape = CanonItemShape,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Row(
                        Modifier.fillMaxWidth().padding(CanonSpace.md),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(CanonSpace.md),
                    ) {
                        Icon(Icons.Default.Shield, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(20.dp))
                        Column(Modifier.weight(1f)) {
                            Text(shareTitle, style = CanonBodyStrong, color = CanonText)
                            Text(shareBody, style = CanonCaption, color = CanonMuted)
                        }
                    }
                }
                // Зимний протокол: мягче SOS, но настоящий. Четыре часа трассы Сибай–Уфа
                // в метель — это как раз такси, а не попутка.
                RoadsideHelpAction(key = orderId, ownerGeneration = ownerGeneration,
                    isCurrentParent = isCurrentParent) { lat, lng, generation ->
                    ApiClient.instantRoadsideHelp(orderId, lat, lng, expectedGeneration = generation)
                }
                if (forOther) TaxiGuestAccess(orderId, ownerGeneration, driver = false, isCurrent = isCurrentParent)
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) {
                Text(closeLabel, style = CanonButton, color = CanonGreen2)
            }
        },
    )
}

/**
 * Тонкая полоска «Ильдар едет · 3 мин» поверх приложения.
 *
 * Появляется, когда поездка идёт, а человек ушёл с её экрана — в чат, в профиль, в попутку.
 * Смысл именно в этом: за четыре часа трассы Сибай–Уфа он туда точно уйдёт, и терять из виду
 * машину при этом не должен. Тап возвращает обратно.
 *
 * Здесь же живёт наблюдатель: пока сигнал активной поездки не погашен, раз в пятнадцать секунд
 * спрашиваем сервер, не закончилась ли она. Опрос идёт ТОЛЬКО во время поездки — в остальное
 * время компонент не делает ни одного запроса.
 */
@Composable
internal fun ActiveTripBar(onOpen: () -> Unit) {
    val generation by ApiClient.sessionChanges.collectAsState()
    val publication = TaxiNavigationState.currentTrip(generation)
    val tripId = publication?.orderId ?: 0
    val onScreen = TaxiNavigationState.tripOnScreen(generation)
    var order by remember(publication) { mutableStateOf<InstantOrderDto?>(null) }

    // A receipt also distinguishes 91 -> 0 -> 91 within the same session.
    RepeatWhileVisible(publication, generation) {
        val expected = publication ?: return@RepeatWhileVisible
        while (TaxiNavigationState.currentTrip(generation) === expected) {
            val fresh = ApiClient.getInstantOrder(tripId, expectedGeneration = generation).getOrNull()
            var terminal = false
            val current = TaxiNavigationState.runIfCurrentTrip(expected) {
                if (fresh?.id == tripId) {
                    order = fresh
                    if (fresh.isTerminal) terminal = TaxiNavigationState.finishTrip(expected)
                }
            }
            if (!current || terminal) return@RepeatWhileVisible
            // A temporary network failure keeps the trip and retries on the next visible tick.
            kotlinx.coroutines.delay(15_000)
        }
    }

    val o = order
    AnimatedVisibility(
        visible = publication != null && !onScreen && o != null && !o.isTerminal &&
            TaxiNavigationState.currentTrip(generation) === publication,
        enter = fadeIn(tween(CanonMotion.NORMAL)) + slideInVertically(tween(CanonMotion.NORMAL)) { -it },
        exit = fadeOut(tween(CanonMotion.QUICK)),
    ) {
        if (o == null) return@AnimatedVisibility
        val whoDefault = appText("Водитель", "Йөрөтөүсе")
        val phase = when (o.status) {
            "arriving" -> appText("на месте", "урынында")
            "onboard" -> appText("в пути", "юлда")
            else -> appText("едет", "килә")
        }
        val who = o.driverName.ifBlank { whoDefault }
        val eta = if (o.etaMin > 0 && o.status == "accepted") "  ·  ${o.etaMin.toInt()} " + appText("мин", "мин") else ""
        Surface(
            onClick = {
                if (publication != null) TaxiNavigationState.runIfCurrentTrip(publication) {
                    if (!TaxiNavigationState.tripOnScreen(generation) && !o.isTerminal) onOpen()
                }
            },
            color = CanonGreen2,
            shape = CanonFieldShape,
            shadowElevation = CanonDepth.raised,
            modifier = Modifier.fillMaxWidth().padding(horizontal = CanonSpace.lg, vertical = CanonSpace.sm),
        ) {
            Row(
                Modifier.fillMaxWidth().padding(horizontal = CanonSpace.md, vertical = CanonSpace.sm),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
            ) {
                Text(if (o.awaitingPickupCheck) taxiArrivalTitle(o) else "$who $phase$eta",
                    style = CanonBodyStrong, color = CanonOnAccent, maxLines = if (o.awaitingPickupCheck) 3 else 1,
                    overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                Text(appText("Открыть", "Асырға"), style = CanonCaption, color = CanonOnAccent)
            }
        }
    }
}

/**
 * «42 поездки», а не «42 поездок».
 *
 * Мелочь, по которой отличают своё приложение от переведённого машиной: русское числительное
 * согласуется с существительным, и человек это слышит, даже когда не читает вслух.
 * В башкирском счётное слово после числа не меняется — там форма одна.
 */
@Composable
private fun tripsPhrase(n: Int): String {
    val ru = when {
        n % 100 in 11..14 -> "поездок"
        n % 10 == 1 -> "поездка"
        n % 10 in 2..4 -> "поездки"
        else -> "поездок"
    }
    return "$n " + appText(ru, "сәфәр")
}

/**
 * «Светлее» — вернуть светлый вид ночью.
 *
 * Тёмный экран ночью правильнее почти для всех, но не для всех: при некоторых проблемах
 * со зрением светлый текст на тёмном читается хуже, а не лучше. Поэтому автоматика решает
 * за человека только по умолчанию, а последнее слово оставляет ему.
 */
@Composable
private fun TripLightSwitch(lightNow: Boolean, onToggle: () -> Unit) {
    val label = if (lightNow) appText("Ночной вид", "Төнгө күренеш")
                else appText("Светлее", "Яҡтыраҡ")
    val hint = if (lightNow) appText("Вернуть тёмный экран", "Ҡараңғы экранға ҡайтыу")
               else appText("Если тёмный экран читать труднее", "Ҡараңғы экранды уҡыуы ауырыраҡ булһа")
    Surface(
        onClick = onToggle,
        color = CanonBg,
        shape = CanonItemShape,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            Modifier.fillMaxWidth().padding(CanonSpace.md),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(CanonSpace.md),
        ) {
            Icon(
                if (lightNow) Icons.Default.DarkMode else Icons.Default.LightMode,
                contentDescription = null,
                tint = CanonGreen2,
                modifier = Modifier.size(20.dp),
            )
            Column(Modifier.weight(1f)) {
                Text(label, style = CanonBodyStrong, color = CanonText)
                Text(hint, style = CanonCaption, color = CanonMuted)
            }
        }
    }
}

/** Свернуть поездку, не отменяя её: активная полоска останется поверх остальных вкладок. */
@Composable
private fun TripMinimizeButton(onClick: () -> Unit, modifier: Modifier = Modifier) {
    Surface(
        onClick = onClick,
        shape = CircleShape,
        color = CanonSurface,
        shadowElevation = CanonDepth.raised,
        border = BorderStroke(1.dp, CanonBorder),
        modifier = modifier.minimumInteractiveComponentSize().size(48.dp),
    ) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Icon(
                Icons.Default.KeyboardArrowDown,
                contentDescription = appText("Свернуть поездку", "Сәфәрҙе йыйыу"),
                tint = CanonText,
                modifier = Modifier.size(24.dp),
            )
        }
    }
}

/** «Вернуть карту»: в поездке возвращает слежение, до посадки показывает весь маршрут. */
@Composable
private fun TripRecenterButton(
    following: Boolean = false,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val label = if (following) appText("Камера следует за машиной", "Камера машина артынан бара")
                else appText("Вернуться к движению", "Хәрәкәткә кире ҡайтыу")
    Surface(
        onClick = onClick,
        shape = CircleShape,
        color = CanonSurface,
        shadowElevation = CanonDepth.raised,
        modifier = modifier.minimumInteractiveComponentSize().size(48.dp),
    ) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Icon(
                Icons.Default.MyLocation,
                contentDescription = label,
                tint = if (following) CanonTaxiText else CanonGreen2,
                modifier = Modifier.size(20.dp),
            )
        }
    }
}
