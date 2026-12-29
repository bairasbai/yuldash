package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AccountBalance
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.CreditCard
import androidx.compose.material.icons.filled.Handshake
import androidx.compose.material.icons.filled.Payments
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.SwapHoriz
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.Analytics
import com.yuldash.app.data.TaxiPaymentChanges
import com.yuldash.app.data.TaxiPaymentOrder
import com.yuldash.app.data.TaxiPaymentPhase
import com.yuldash.app.data.TaxiPaymentState
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import androidx.lifecycle.viewmodel.compose.viewModel
import com.yuldash.app.data.ApiClient
import androidx.compose.runtime.rememberCoroutineScope

/**
 * Способы расчёта с водителем.
 *
 * Это НЕ кошелёк и не платёжный экран: деньги через приложение не идут. Пассажир платит
 * водителю сам — наличными или переводом по СБП, — а здесь записывается договорённость,
 * о которой узнают обе стороны. Спор «я думал, ты переводом» случается ровно потому, что
 * до высадки об этом никто не говорил.
 *
 * Карты и корпоративный счёт стоят строкой «скоро» намеренно. Принимать деньги без договора
 * с банком, кассы и чеков нельзя, а немой вопрос «а картой можно?» человек задаёт себе
 * каждый заказ. Нажатие считается заявкой — по ней и решим, когда включать эквайринг.
 */
/** Ключ памяти выбора: где лежит последний способ расчёта. */
internal const val PAY_METHOD_PREF = "pay_method"

internal object PayMethods {
    const val CASH = "cash"
    const val SBP = "sbp"
    const val NEGOTIATE = "negotiate"
    const val CARD = "card"
    const val CORPORATE = "corporate"

    /** Название способа на языке человека. Неизвестное → «договоримся»: это умолчание. */
    @Composable
    fun title(method: String): String = when (method) {
        CASH -> appText("Наличными", "Наличный менән")
        SBP -> appText("Переводом по СБП", "СБП аша күсереү")
        CARD -> appText("Картой в приложении", "Ҡушымтала карта менән")
        CORPORATE -> appText("Корпоративный счёт", "Корпоратив иҫәп")
        else -> appText("Договоримся на месте", "Урында килешәбеҙ")
    }

    /** Короткая подпись для кнопки на экране заказа: там места на одно слово. */
    @Composable
    fun short(method: String): String = when (method) {
        CASH -> appText("Наличные", "Наличный")
        SBP -> appText("СБП", "СБП")
        CARD -> appText("Карта", "Карта")
        CORPORATE -> appText("Счёт", "Иҫәп")
        else -> appText("Договоримся", "Килешәбеҙ")
    }

    fun icon(method: String): ImageVector = when (method) {
        CASH -> Icons.Default.Payments
        SBP -> Icons.Default.SwapHoriz
        CARD -> Icons.Default.CreditCard
        CORPORATE -> Icons.Default.AccountBalance
        else -> Icons.Default.Handshake
    }
}

@Composable
internal fun PaymentMethodsScreen(
    current: String,
    onPick: (String) -> Unit,
    onBack: () -> Unit,
    /** Номер идущей поездки (0 = поездки нет). Если она идёт, смена способа уходит на сервер:
     *  про наличные человек вспоминает уже сидя в машине, и водителю об этом сообщат. */
    activeOrderId: Int = 0,
    navigationScreen: State<Screen> = viewModel<YuldashViewModel>().screen,
) {
    // Какой из будущих способов человек попросил. Держим до ухода с экрана: это ответ
    // на его нажатие, а не системное сообщение — исчезать через секунду он не должен.
    var wanted by remember { mutableStateOf<String?>(null) }
    val generation by ApiClient.sessionChanges.collectAsState()
    val changes = TaxiPaymentChanges.live
    val states by changes.states.collectAsState()
    val trip = TaxiNavigationState.currentTrip(generation)?.takeIf { it.orderId == activeOrderId }
    val order = remember(generation, activeOrderId) { TaxiPaymentOrder(generation, activeOrderId) }
    val currentRoute by rememberUpdatedState(navigationScreen)
    val routeActive = currentRoute.value == Screen.PaymentMethods
    val screen = remember(order, trip, routeActive) { Any() }
    val scope = key(routeActive) { rememberCoroutineScope() }
    val currentScreen by rememberUpdatedState(screen)
    val latestPick by rememberUpdatedState(onPick)
    var attached by remember(screen) { mutableStateOf(false) }
    val state = states[order]
    val phase = state?.phase
    val uncertain = phase == TaxiPaymentPhase.UNKNOWN || phase == TaxiPaymentPhase.CHECKING
    val reading = phase == TaxiPaymentPhase.LOADING
    val checking = phase == TaxiPaymentPhase.CHECKING
    val sending = state?.requested?.takeIf { phase == TaxiPaymentPhase.SENDING }
    val confirmedHere = trip != null && state?.confirmedFor === trip
    fun needsRefresh(value: TaxiPaymentState?): Boolean =
        trip != null && value?.confirmedFor !== trip &&
            (value == null || value.phase == TaxiPaymentPhase.READY || value.phase == TaxiPaymentPhase.REJECTED)

    val refreshNeeded = routeActive && needsRefresh(state)
    val selectedMethod = if (activeOrderId <= 0) current else state?.confirmed?.takeIf { confirmedHere && !uncertain }
    val blocked = !routeActive || (activeOrderId > 0 &&
        (trip == null || refreshNeeded || reading || sending != null || uncertain))

    DisposableEffect(screen) {
        attached = true
        onDispose { attached = false }
    }

    fun isCurrentScreen(): Boolean =
        attached && currentScreen === screen && currentRoute.value == Screen.PaymentMethods

    fun canUseTrip(): Boolean = isCurrentScreen() && trip != null &&
        TaxiNavigationState.currentTrip(generation) === trip

    LaunchedEffect(screen, routeActive) {
        if (trip == null || !canUseTrip()) return@LaunchedEffect
        changes.refresh(order, trip)
        // An in-flight command is shared by order id. A replacement publication
        // waits for it to settle, then reads its own snapshot before showing a selection.
        changes.states.map { it[order] }.distinctUntilChanged().collect { payment ->
            if (needsRefresh(payment) && canUseTrip()) changes.refresh(order, trip)
        }
    }

    fun rememberConfirmed(method: String?) {
        if (method == null || !canUseTrip() || trip == null) return
        TaxiNavigationState.runIfCurrentTrip(trip) {
            if (isCurrentScreen()) {
                latestPick(method)
                Analytics.log("instant_payment_$method")
            }
        }
    }

    fun choose(method: String) {
        if (!isCurrentScreen() || ApiClient.queueSessionGeneration() != generation) return
        if (activeOrderId <= 0) {
            latestPick(method)
            return
        }
        if (trip == null || !canUseTrip()) return
        scope.launch { rememberConfirmed(changes.choose(order, trip, method, ::canUseTrip)) }
    }

    fun verify() {
        if (trip == null || !canUseTrip()) return
        scope.launch { rememberConfirmed(changes.verify(order, trip, ::canUseTrip)) }
    }

    fun refresh() {
        if (trip == null || !canUseTrip()) return
        scope.launch { changes.refresh(order, trip) }
    }

    Scaffold(
        containerColor = CanonBg,
        topBar = { ScreenTopBar(appText("Способы оплаты", "Түләү ысулдары"), onBack) },
    ) { padding ->
        Column(
            Modifier
                .fillMaxSize()
                .padding(padding)
                .verticalScroll(rememberScrollState())
                .padding(CanonSpace.lg),
            verticalArrangement = Arrangement.spacedBy(CanonSpace.lg),
        ) {
            Image(
                painter = painterResource(R.drawable.yuldash_payment_wallet),
                contentDescription = null,
                contentScale = ContentScale.Fit,
                modifier = Modifier.fillMaxWidth().height(140.dp),
            )

            PaySectionTitle(appText("Как рассчитаетесь", "Нисек иҫәпләшәһегеҙ"))
            Surface(color = CanonSurface, shape = CanonCardShape, modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.fillMaxWidth()) {
                    PayMethodRow(
                        method = PayMethods.CASH,
                        subtitle = appText("Отдашь деньги водителю в конце поездки",
                                           "Сәфәр аҙағында аҡсаны йөрөтөүсегә бирәһең"),
                        selected = selectedMethod == PayMethods.CASH,
                        ждёт = sending == PayMethods.CASH,
                        занято = blocked,
                        onClick = { choose(PayMethods.CASH) },
                    )
                    PayDivider()
                    PayMethodRow(
                        method = PayMethods.SBP,
                        subtitle = appText("Переведёшь на телефон водителя",
                                           "Йөрөтөүсенең телефонына күсерәһең"),
                        selected = selectedMethod == PayMethods.SBP,
                        ждёт = sending == PayMethods.SBP,
                        занято = blocked,
                        onClick = { choose(PayMethods.SBP) },
                    )
                    PayDivider()
                    PayMethodRow(
                        method = PayMethods.NEGOTIATE,
                        subtitle = appText("Обсудишь с водителем", "Йөрөтөүсе менән һөйләшерһең"),
                        selected = selectedMethod == PayMethods.NEGOTIATE,
                        ждёт = sending == PayMethods.NEGOTIATE,
                        занято = blocked,
                        onClick = { choose(PayMethods.NEGOTIATE) },
                    )
                }
            }

            if (reading || refreshNeeded) {
                PayNote(appText("Проверяем заказ…", "Заказды тикшерәбеҙ…"))
            }
            AnimatedVisibility(
                visible = activeOrderId > 0 && (uncertain || phase == TaxiPaymentPhase.REJECTED ||
                    phase == TaxiPaymentPhase.READ_FAILED || trip == null),
                enter = fadeIn(tween(CanonMotion.NORMAL)) + expandVertically(),
                exit = fadeOut(tween(CanonMotion.QUICK)) + shrinkVertically(),
            ) {
                when {
                    uncertain -> PayResultRow(
                        text = appText(
                            "Способ оплаты мог измениться. Проверь заказ.",
                            "Түләү ысулы үҙгәргән булыуы мөмкин. Заказды тикшер.",
                        ),
                        checking = checking,
                        onCheck = ::verify,
                    )
                    phase == TaxiPaymentPhase.READ_FAILED -> PayResultRow(
                        text = appText("Не получилось проверить заказ.", "Заказды тикшереп булманы."),
                        onCheck = ::refresh,
                    )
                    trip == null -> PayResultRow(
                        text = appText("Открой текущую поездку, чтобы поменять способ оплаты.",
                            "Түләү ысулын үҙгәртеү өсөн ағымдағы сәфәрҙе ас."),
                    )
                    else -> PayResultRow(
                        text = appText("Не получилось изменить способ оплаты. Выбери способ ещё раз.",
                            "Түләү ысулын үҙгәртеп булманы. Ысулды тағы бер тапҡыр һайла."),
                    )
                }
            }

            // Реквизитов до принятия заказа ещё нет: телефон водителя открывается только
            // после того, как он взял заказ. Промолчать здесь — значит выглядеть забывчивым.
            AnimatedVisibility(
                visible = selectedMethod == PayMethods.SBP,
                enter = fadeIn(tween(CanonMotion.NORMAL)) + expandVertically(),
                exit = fadeOut(tween(CanonMotion.QUICK)) + shrinkVertically(),
            ) {
                PayNote(
                    if (activeOrderId > 0) appText(
                        "Номер водителя — в карточке поездки, кнопка «Позвонить».",
                        "Йөрөтөүсенең номеры — сәфәр карточкаһында, «Шылтыратырға» төймәһе.",
                    ) else appText(
                        "Номер для перевода появится, когда водитель примет заказ.",
                        "Күсереү өсөн номер йөрөтөүсе заказды алғас күренәсәк.",
                    )
                )
            }

            PaySectionTitle(appText("Скоро", "Тиҙҙән"))
            Surface(color = CanonSurface, shape = CanonCardShape, modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.fillMaxWidth()) {
                    PaySoonRow(
                        method = PayMethods.CARD,
                        subtitle = appText("Спишем с карты автоматически",
                                           "Картанан автоматик рәүештә алабыҙ"),
                        onClick = {
                            wanted = PayMethods.CARD
                            Analytics.log("pay_wanted_card")
                        },
                    )
                    PayDivider()
                    PaySoonRow(
                        method = PayMethods.CORPORATE,
                        subtitle = appText("Поездки за счёт компании",
                                           "Компания иҫәбенә сәфәрҙәр"),
                        onClick = {
                            wanted = PayMethods.CORPORATE
                            Analytics.log("pay_wanted_corporate")
                        },
                    )
                }
            }

            AnimatedVisibility(
                visible = wanted != null,
                enter = fadeIn(tween(CanonMotion.NORMAL)) + expandVertically(),
                exit = fadeOut(tween(CanonMotion.QUICK)) + shrinkVertically(),
            ) {
                PayNote(appText(
                    "Записали. Сообщим, как только заработает — таких просьб мы считаем.",
                    "Яҙып ҡуйҙыҡ. Эшләй башлаһа, хәбәр итәбеҙ — бындай һорауҙарҙы иҫәпләйбеҙ.",
                ))
            }

            // Справка переехала сюда из профиля: «почему напрямую» — это не мелкий текст,
            // а суть договорённости, и место ей рядом с самим выбором.
            Surface(color = CanonSurface, shape = CanonCardShape, modifier = Modifier.fillMaxWidth()) {
                Column(
                    Modifier.fillMaxWidth().padding(CanonSpace.md),
                    verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
                ) {
                    Text(
                        appText("Почему платим напрямую", "Ниңә тура түләйбеҙ"),
                        style = CanonBodyStrong, color = CanonText,
                    )
                    Text(
                        appText(
                            "Юлдаш не берёт деньги за поездку и не удерживает комиссию с этой " +
                                "суммы: пассажир рассчитывается с водителем сам. Приложение лишь " +
                                "записывает, о чём договорились, — чтобы на высадке не спорить.",
                            "Юлдаш сәфәр өсөн аҡса алмай һәм был сумманан комиссия тотмай: пассажир " +
                                "йөрөтөүсе менән үҙе иҫәпләшә. Ҡушымта тик нимә тураһында килешеүҙе " +
                                "яҙып ҡуя — төшкәндә бәхәсләшмәҫ өсөн.",
                        ),
                        style = CanonCaption, color = CanonMuted,
                    )
                }
            }
        }
    }
}

@Composable
private fun PaySectionTitle(text: String) {
    Text(text, style = CanonBodyStrong, color = CanonMuted,
         modifier = Modifier.padding(start = CanonSpace.xs))
}

@Composable
private fun PayDivider() {
    Box(
        Modifier
            .padding(start = 64.dp)
            .fillMaxWidth()
            .height(1.dp)
            .background(CanonBorder),
    )
}

/** Пояснение под списком: серым, без рамки — это не ошибка и не предупреждение. */
@Composable
private fun PayNote(text: String) {
    Text(text, style = CanonCaption, color = CanonMuted,
         modifier = Modifier.padding(horizontal = CanonSpace.xs))
}

@Composable
private fun PayMethodRow(
    method: String,
    subtitle: String,
    selected: Boolean,
    onClick: () -> Unit,
    /** Этот способ прямо сейчас летит на сервер — вместо галочки крутилка. */
    ждёт: Boolean = false,
    /** Что-то уже летит: второе нажатие подряд только запутает обоих. */
    занято: Boolean = false,
) {
    val title = PayMethods.title(method)
    Surface(
        onClick = onClick,
        enabled = !занято,
        color = if (selected) CanonTaxiBg else CanonSurface,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 64.dp).padding(CanonSpace.md),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(PayMethods.icon(method), contentDescription = null, tint = CanonGreen2,
                 modifier = Modifier.size(28.dp))
            Spacer(Modifier.width(CanonSpace.md))
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(title, style = CanonBodyStrong, color = CanonText,
                     maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(subtitle, style = CanonCaption, color = CanonMuted,
                     maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
            Spacer(Modifier.width(CanonSpace.sm))
            // Галочка вместо кружка-радио: выбранное должно читаться как «сделано»,
            // а не как «одна из настроек».
            Box(
                Modifier.size(28.dp)
                    .background(
                        if (selected && !ждёт) CanonTaxi else CanonBg,
                        CircleShape,
                    ),
                contentAlignment = Alignment.Center,
            ) {
                when {
                    // Пока ответа нет — крутилка: выбор ещё не состоялся, и показывать
                    // галочку значило бы соврать.
                    ждёт -> CircularProgressIndicator(
                        modifier = Modifier.size(18.dp),
                        color = CanonGreen2,
                        strokeWidth = 2.dp,
                    )
                    selected -> Icon(
                        Icons.Default.Check,
                        contentDescription = appText("Выбрано", "Һайланған"),
                        // Не CanonText: он в тёмной теме светлый, и белая галочка на жёлтом
                        // круге пропадала (≈1.4:1 при норме 3:1). Ink — тёмный «на жёлтом».
                        tint = CanonTaxiInk, modifier = Modifier.size(18.dp),
                    )
                }
            }
        }
    }
}

@Composable
private fun PayResultRow(text: String, checking: Boolean = false, onCheck: (() -> Unit)? = null) {
    Surface(color = CanonWarnBg, shape = CanonCardShape, modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.fillMaxWidth().padding(CanonSpace.md), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Text(text, style = CanonCaption, color = CanonText)
            if (onCheck != null) {
                Surface(
                    onClick = onCheck,
                    enabled = !checking,
                    color = CanonSurface,
                    shape = CanonItemShape,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Row(
                        Modifier.heightIn(min = 48.dp).padding(horizontal = CanonSpace.md),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(CanonSpace.xs),
                    ) {
                        Icon(Icons.Default.Refresh, contentDescription = null, tint = CanonText, modifier = Modifier.size(18.dp))
                        Text(
                            if (checking) appText("Проверяем заказ…", "Заказды тикшерәбеҙ…")
                            else appText("Проверить способ оплаты", "Түләү ысулын тикшерергә"),
                            style = CanonBodyStrong, color = CanonText,
                        )
                    }
                }
            }
        }
    }
}

/** Способ, которого пока нет. Приглушён, но нажимается: нажатие — это заявка. */
@Composable
private fun PaySoonRow(method: String, subtitle: String, onClick: () -> Unit) {
    Surface(onClick = onClick, color = CanonSurface, modifier = Modifier.fillMaxWidth()) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 64.dp).padding(CanonSpace.md),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(PayMethods.icon(method), contentDescription = null, tint = CanonMuted,
                 modifier = Modifier.size(28.dp))
            Spacer(Modifier.width(CanonSpace.md))
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(PayMethods.title(method), style = CanonBodyStrong, color = CanonMutedStrong,
                     maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(subtitle, style = CanonCaption, color = CanonMuted,
                     maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
            Spacer(Modifier.width(CanonSpace.sm))
            Surface(color = CanonBg, shape = CanonTinyShape) {
                Text(
                    appText("скоро", "тиҙҙән"),
                    style = CanonCaption, color = CanonMutedStrong,
                    modifier = Modifier.padding(horizontal = CanonSpace.sm, vertical = 2.dp),
                )
            }
        }
    }
}
