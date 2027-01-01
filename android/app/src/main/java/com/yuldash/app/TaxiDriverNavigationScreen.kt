package com.yuldash.app

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.asPaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBars
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ChatBubble
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.MyLocation
import androidx.compose.material.icons.filled.Phone
import androidx.compose.material.icons.filled.Place
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.minimumInteractiveComponentSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.InstantOrderDto

private val DriverNavigatorButtonSize = 48.dp
private val DriverNavigatorSosSize = 52.dp

/**
 * Навигационное состояние водителя после посадки пассажира.
 *
 * Это честный слой поверх MapKit full: карта следует за GPS и курсом, но манёвры и голос
 * не рисуются выдуманными. Для них оставлена явная кнопка внешнего голосового навигатора;
 * настоящий встроенный turn-by-turn подключается только после активации платного NaviKit.
 */
@Composable
internal fun TaxiDriverOnboardNavigator(
    order: InstantOrderDto,
    locationFix: TaxiLocationFix?,
    busy: Boolean,
    actionError: String?,
    onBack: () -> Unit,
    onChat: () -> Unit,
    onCall: () -> Unit,
    onSafety: () -> Unit,
    onOpenExternalNavigator: () -> Unit,
    onFinish: () -> Unit,
    tripControls: @Composable () -> Unit = {},
    review: TaxiBoardingReview? = null,
    generation: Long? = null,
    canUpdateTrip: () -> Boolean = { false },
    onTripUpdated: (InstantOrderDto) -> Unit = {},
    mapContent: (@Composable (Modifier) -> Unit)? = null,
    finishBlocked: Boolean = false,
    breakdownActions: @Composable () -> Unit = {},
) {
    val earlyExit = if (generation != null) rememberTaxiEarlyExitReview(order, generation) else null
    val earlyFinishLocked by rememberUpdatedState(order.hasPendingEarlyExit || earlyExit?.locked == true)
    val reviewLocked = review?.locked == true
    var stop by remember(order.id) { mutableStateOf(TaxiSheetStop.Half) }
    var following by rememberSaveable(order.id) { mutableStateOf(true) }
    var recenterTick by remember(order.id) { mutableIntStateOf(0) }
    val destination = taxiOrderMapPoint(order.toLat, order.toLng)
    val shortWindow = LocalConfiguration.current.screenHeightDp < 480
    val actionTop = if (shortWindow) CanonSpace.sm else CanonSpace.lg
    val recenterTop = if (shortWindow) actionTop else 80.dp
    val controlsBottom = maxOf(actionTop + DriverNavigatorSosSize, recenterTop + DriverNavigatorButtonSize)
    val mapControlsSpace = WindowInsets.statusBars.asPaddingValues().calculateTopPadding() + controlsBottom + CanonSpace.sm

    TaxiSheetScaffold(
        stop = stop,
        onStopChange = { stop = it },
        map = { modifier ->
            if (mapContent != null) {
                mapContent(modifier)
            } else {
                InstantRouteMap(
                    from = taxiOrderMapPoint(order.fromLat, order.fromLng),
                    to = destination,
                    car = locationFix?.point,
                    carBearing = locationFix?.headingDegrees?.toDouble(),
                    followPoint = locationFix?.point,
                    followBearing = locationFix?.headingDegrees?.toDouble(),
                    followEnabled = following && locationFix != null,
                    followFocusY = 0.28f,
                    onFollowInterrupted = { following = false },
                    recenterTick = recenterTick,
                    modifier = modifier,
                )
            }
        },
        halfBodyFraction = 0.42f,
        mapControlsTopSpace = mapControlsSpace,
        header = {
            if (order.boardingDisputeId != null) TaxiBoardingStatus(order.boardingDisputeId)
            else DriverNavigatorHeader(order)
        },
        body = {
            // Изменения маршрута, способа расчёта и стоянка требуют решения водителя.
            // Держим слот первым в прокручиваемой части: срочное действие не теряется
            // за обычными сведениями о пассажире и остаётся доступно в полной шторке.
            val boardingConfirmed = !reviewLocked && order.boardingDisputeId == null
            if (boardingConfirmed && generation != null && earlyExit != null) {
                TaxiEarlyExitActions(order, generation, earlyExit, !finishBlocked && canUpdateTrip(),
                    current = { canUpdateTrip() && !finishBlocked }, onOrder = onTripUpdated)
            }
            if (boardingConfirmed) tripControls()
            if (boardingConfirmed) breakdownActions()
            if (!actionError.isNullOrBlank()) {
                Text(actionError, style = CanonCaption, color = CanonRed)
            }
            DriverNavigatorPassengerCard(
                order = order,
                boardingConfirmed = boardingConfirmed,
                onChat = onChat,
                onCall = onCall,
                onSafety = onSafety,
            )
            DriverNavigatorDestination(order)
            DriverNavigatorPayment(order, showRecordedWaiting = boardingConfirmed)
            OutlinedButton(
                onClick = onOpenExternalNavigator,
                enabled = destination != null,
                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                shape = CanonFieldShape,
                border = BorderStroke(1.dp, CanonBorder),
            ) {
                YuldashDirectionGlyph(contentDescription = null, modifier = Modifier.size(18.dp))
                Spacer(Modifier.width(CanonSpace.sm))
                Text(
                    appText("Открыть голосовой навигатор", "Тауышлы навигаторҙы асыу"),
                    style = CanonButton,
                    color = CanonGreen2,
                )
            }
            if (order.boardingDisputeId == null && generation != null && review != null) {
                TaxiBoardingAction(order, generation, review, canUpdateTrip(), canUpdateTrip, onTripUpdated)
            }
        },
        extra = {
            Surface(color = CanonBg, shape = CanonItemShape, modifier = Modifier.fillMaxWidth()) {
                Column(
                    Modifier.fillMaxWidth().padding(CanonSpace.md),
                    verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
                ) {
                    MobilityRouteTimeline(from = order.fromText, to = order.toText, compact = true)
                    order.stops.filter { !it.done }.forEach { stopItem ->
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
                        ) {
                            Icon(Icons.Default.Place, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(18.dp))
                            Text(
                                stopItem.text,
                                style = CanonBody,
                                color = CanonText,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                    }
                }
            }
        },
        hasFooter = order.boardingDisputeId == null,
        footer = {
            AppButton(
                text = appText("Завершить поездку", "Сәфәрҙе тамамлау"),
                onClick = { if (!earlyFinishLocked) onFinish() },
                loading = busy,
                enabled = !busy && !reviewLocked && !finishBlocked && !earlyFinishLocked,
                style = AppButtonStyle.Primary,
                height = 54.dp,
            )
        },
        overlay = {
            DriverNavigatorCircleButton(
                icon = Icons.Default.KeyboardArrowDown,
                description = appText("Свернуть поездку", "Сәфәрҙе йыйыу"),
                onClick = onBack,
                modifier = Modifier.align(Alignment.TopStart).statusBarsPadding().padding(top = actionTop, start = CanonSpace.lg),
            )
            DriverNavigatorSosButton(
                onClick = onSafety,
                modifier = Modifier.align(Alignment.TopEnd).statusBarsPadding().padding(top = actionTop, end = CanonSpace.lg),
            )
            DriverNavigatorCircleButton(
                icon = Icons.Default.MyLocation,
                description = if (following) {
                    appText("Камера следует за машиной", "Камера машина артынан бара")
                } else {
                    appText("Вернуться к движению", "Хәрәкәткә кире ҡайтыу")
                },
                active = following,
                onClick = { following = true; recenterTick++ },
                modifier = Modifier.align(if (shortWindow) Alignment.TopCenter else Alignment.TopEnd)
                    .statusBarsPadding().padding(top = recenterTop, end = if (shortWindow) 0.dp else CanonSpace.lg),
            )
        },
    )
}

@Composable
private fun DriverNavigatorHeader(order: InstantOrderDto) {
    val eta = order.etaMin.toInt().coerceAtLeast(0)
    val arrival = remember(order.id, eta) {
        if (eta > 0) java.time.LocalTime.now().plusMinutes(eta.toLong())
            .format(java.time.format.DateTimeFormatter.ofPattern("HH:mm")) else null
    }
    Column(
        Modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(CanonSpace.xs),
    ) {
        Text(
            if (eta > 0) appText("В пути · $eta мин", "Юлда · $eta мин")
            else appText("В пути", "Юлда"),
            style = CanonTitle,
            color = CanonText,
        )
        Text(
            arrival?.let { appText("Приедем около $it", "$it тирәһендә барып етәбеҙ") }
                ?: appText("Следим за маршрутом", "Юлды күҙәтәбеҙ"),
            style = CanonCaption,
            color = CanonGreen2,
        )
    }
}

@Composable
private fun DriverNavigatorPassengerCard(
    order: InstantOrderDto,
    boardingConfirmed: Boolean,
    onChat: () -> Unit,
    onCall: () -> Unit,
    onSafety: () -> Unit,
) {
    Column(
        Modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(CanonSpace.md),
    ) {
        Row(
            Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(CanonSpace.md),
        ) {
            Surface(shape = CircleShape, color = CanonMint, modifier = Modifier.size(52.dp)) {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Text(
                        order.passengerName.trim().take(1).uppercase().ifBlank { "?" },
                        style = CanonHeading,
                        color = CanonGreen2,
                    )
                }
            }
            Column(Modifier.weight(1f)) {
                Text(
                    order.passengerName.ifBlank { appText("Пассажир", "Пассажир") },
                    style = CanonHeading,
                    color = CanonText,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                if (boardingConfirmed) {
                    Text(appText("Пассажир в машине", "Пассажир машинала"), style = CanonCaption, color = CanonMuted)
                }
            }
        }

        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
        ) {
            DriverNavigatorAction(
                icon = Icons.Default.ChatBubble,
                label = appText("Чат", "Чат"),
                onClick = onChat,
                modifier = Modifier.weight(1f),
            )
            if (order.passengerPhone.isNotBlank()) {
                DriverNavigatorAction(
                    icon = Icons.Default.Phone,
                    label = if (order.contactIsCustomer) appText("Заказчик", "Заказсы") else appText("Звонок", "Шылтыратыу"),
                    onClick = onCall,
                    modifier = Modifier.weight(1f),
                )
            }
            DriverNavigatorAction(
                icon = Icons.Default.Shield,
                label = appText("Безопасность", "Именлек"),
                onClick = onSafety,
                modifier = Modifier.weight(1f),
            )
        }
    }
}

@Composable
private fun DriverNavigatorAction(
    icon: ImageVector,
    label: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(modifier = modifier, horizontalAlignment = Alignment.CenterHorizontally) {
        Surface(
            onClick = onClick,
            shape = CircleShape,
            color = CanonMint,
            modifier = Modifier.minimumInteractiveComponentSize().size(48.dp),
        ) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Icon(icon, contentDescription = label, tint = CanonGreen2, modifier = Modifier.size(19.dp))
            }
        }
        Text(label, style = CanonMicro, color = CanonMutedStrong, maxLines = 1)
    }
}

@Composable
private fun DriverNavigatorDestination(order: InstantOrderDto) {
    Surface(color = CanonBg, shape = CanonItemShape, modifier = Modifier.fillMaxWidth()) {
        Row(
            Modifier.fillMaxWidth().padding(CanonSpace.md),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(CanonSpace.md),
        ) {
            Box(Modifier.size(40.dp).background(CanonTaxiBg, CircleShape), contentAlignment = Alignment.Center) {
                Icon(Icons.Default.Place, contentDescription = null, tint = CanonTaxiText, modifier = Modifier.size(20.dp))
            }
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
                Text(appText("До места осталось", "Барып етергә ҡалды"), style = CanonMicro, color = CanonMuted)
                Text(
                    order.toText.ifBlank { appText("Точка назначения", "Барыу нөктәһе") },
                    style = CanonBodyStrong,
                    color = CanonText,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

@Composable
private fun DriverNavigatorPayment(order: InstantOrderDto, showRecordedWaiting: Boolean) {
    val separateWaiting = showRecordedWaiting && order.waitingFeeKop > 0
    Surface(color = CanonBg, shape = CanonItemShape, modifier = Modifier.fillMaxWidth()) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(CanonSpace.md),
            verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
        ) {
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
            ) {
                Text(
                    if (!showRecordedWaiting || separateWaiting) appText("За поездку без ожидания", "Сәфәр өсөн (көтөүһеҙ)")
                    else if (order.forOther) appText("Заказчик платит", "Заказсы түләй")
                    else appText("Пассажир платит", "Пассажир түләй"),
                    style = CanonCaption, color = CanonMuted, modifier = Modifier.weight(1f),
                )
                Text(formatTaxiKop(order.passengerPayKop), style = CanonHeading, color = CanonText)
            }
            if (separateWaiting) InstantRecordedWaiting(order)
        }
    }
}

@Composable
private fun DriverNavigatorCircleButton(
    icon: ImageVector,
    description: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    active: Boolean = false,
) {
    Surface(
        onClick = onClick,
        shape = CircleShape,
        color = CanonSurface,
        shadowElevation = CanonDepth.raised,
        border = BorderStroke(1.dp, if (active) CanonTaxiText else CanonBorder),
        modifier = modifier.minimumInteractiveComponentSize().size(DriverNavigatorButtonSize),
    ) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Icon(icon, contentDescription = description, tint = if (active) CanonTaxiText else CanonGreen2, modifier = Modifier.size(21.dp))
        }
    }
}

@Composable
private fun DriverNavigatorSosButton(onClick: () -> Unit, modifier: Modifier = Modifier) {
    Surface(
        onClick = onClick,
        shape = CircleShape,
        color = CanonSurface,
        shadowElevation = CanonDepth.raised,
        border = BorderStroke(1.dp, CanonRed.copy(alpha = 0.5f)),
        modifier = modifier.minimumInteractiveComponentSize().size(DriverNavigatorSosSize),
    ) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text("SOS", style = CanonBodyStrong, color = CanonRed)
        }
    }
}

/**
 * Изменяемая часть активной поездки водителя. Один блок используют и обычная карточка
 * до посадки, и полноэкранный навигатор после посадки.
 */
@Composable
internal fun DriverMutableTripControls(
    order: InstantOrderDto,
    onDestinationAck: () -> Unit,
    onDestinationAccept: () -> Unit,
    onDestinationDecline: (String) -> Unit,
    onPaymentAck: () -> Unit,
    onStopToggle: () -> Unit,
) {
    DriverDestinationCard(
        order = order,
        onAck = onDestinationAck,
        onAccept = onDestinationAccept,
        onDecline = onDestinationDecline,
    )
    DriverPayMethodCard(order = order, onAck = onPaymentAck)
    if (order.stops.isNotEmpty()) {
        Surface(color = CanonMint, shape = CanonItemShape) {
            Column(
                Modifier.fillMaxWidth().padding(CanonSpace.md),
                verticalArrangement = Arrangement.spacedBy(CanonSpace.xs),
            ) {
                Text(
                    appText("Остановки по пути", "Юлдағы туҡталыштар"),
                    style = CanonCaption,
                    color = CanonMuted,
                )
                order.stops.forEach { stop ->
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
                    ) {
                        Icon(
                            Icons.Default.Place,
                            contentDescription = null,
                            tint = if (stop.done) CanonMuted else CanonGreen2,
                            modifier = Modifier.size(18.dp),
                        )
                        Text(
                            stop.text,
                            style = CanonBody,
                            color = if (stop.done) CanonMuted else CanonText,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
            }
        }
    }
    DriverStopButton(order = order, onToggle = onStopToggle)
}
