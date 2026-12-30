package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.scaleIn
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.IosShare
import androidx.compose.material.icons.filled.Payments
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.Place
import androidx.compose.material.icons.filled.Schedule
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Verified
import androidx.compose.material3.Icon
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import android.os.SystemClock
import android.widget.Toast
import androidx.compose.runtime.Composable
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.util.concurrent.atomic.AtomicBoolean
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.TripReceiptDto
import com.yuldash.app.data.deniesCompletedContact
import com.yuldash.app.data.getCompletedBookingContact
import com.yuldash.app.data.lostItemDisplayDeadline

/*
 * ════════════════════════════════════════════════════════════════════════════
 *  Квитанция завершённой поездки — GET /trips/{booking_id}/receipt
 * ════════════════════════════════════════════════════════════════════════════
 *  Тёплая карточка «как договорились»: маршрут, дата, места, сумма, способ оплаты,
 *  водитель (+ «Проверен»). Не платёж — запись о поездке. Можно поделиться текстом.
 *  Состояния: загрузка / ошибка+повтор / 409 «ещё не завершена» → спокойный текст.
 */

private data class ReceiptOwner(val generation: Long, val bookingId: Int)

@Composable
internal fun TripReceiptScreen(
    bookingId: Int,
    onBack: () -> Unit,
    onOpenCompletedChat: ((Int) -> Unit)? = null,
) {
    val generation by ApiClient.sessionChanges.collectAsState()
    val authorityRevision by com.yuldash.app.data.OfflineTripSnapshots.version.collectAsState()
    val owner = remember(generation, bookingId) { ReceiptOwner(generation, bookingId) }
    val latestOwner by rememberUpdatedState(owner)
    val mounted = remember(owner) { AtomicBoolean(true) }
    DisposableEffect(owner) { onDispose { mounted.set(false) } }
    fun current() = mounted.get() && latestOwner == owner && owner.bookingId > 0 && ApiClient.isCurrentSession(owner.generation)
    var receipt by remember(owner) { mutableStateOf<TripReceiptDto?>(null) }
    var loading by remember(owner) { mutableStateOf(true) }
    var errorStatus by remember(owner) { mutableStateOf<Int?>(null) }
    var reload by remember(owner) { mutableIntStateOf(0) }

    LaunchedEffect(owner, reload) {
        receipt = null
        if (!current()) { loading = false; errorStatus = -1; return@LaunchedEffect }
        loading = true; errorStatus = null
        val result = ApiClient.getTripReceipt(owner.bookingId, expectedGeneration = owner.generation)
        if (!current()) return@LaunchedEffect
        result.onSuccess {
            if (it.bookingId == owner.bookingId && it.role in setOf("passenger", "driver")) receipt = it else errorStatus = -1
        }.onFailure { errorStatus = (it as? ApiException)?.status ?: -1 }
        loading = false
    }

    Scaffold(containerColor = CanonBg, topBar = { ScreenTopBar(appText("Квитанция", "Квитанция"), onBack) }) { padding ->
        Column(
            Modifier.padding(padding).fillMaxSize().verticalScroll(rememberScrollState()).padding(CanonSpace.lg),
            verticalArrangement = Arrangement.spacedBy(CanonSpace.md),
        ) {
            when {
                loading -> ReceiptSkeleton()
                errorStatus == 409 -> ReceiptPendingCard()
                errorStatus != null || receipt == null || authorityRevision.let { !com.yuldash.app.data.OfflineTripSnapshots.allowsHistory(receipt!!) } -> AppErrorState(onRetry = {
                    if (current()) { receipt = null; loading = true; errorStatus = null; reload++ }
                })
                else -> {
                    val value = requireNotNull(receipt)
                    TripAuthorityContent({ current() && com.yuldash.app.data.OfflineTripSnapshots.allowsHistory(value) }) {
                        ReceiptCard(value, owner.generation, onOpenCompletedChat) {
                            current() && com.yuldash.app.data.OfflineTripSnapshots.allowsHistory(value)
                        }
                    }
                }
            }
        }
    }
}

// ─────────────────── Карточка квитанции ───────────────────

@Composable
private fun ReceiptCard(
    r: TripReceiptDto,
    expectedGeneration: Long,
    onOpenCompletedChat: ((Int) -> Unit)?,
    canAct: () -> Boolean,
) {
    val mounted = remember(r, expectedGeneration) { AtomicBoolean(true) }
    DisposableEffect(mounted) { onDispose { mounted.set(false) } }
    fun current() = mounted.get() && canAct() && ApiClient.isCurrentSession(expectedGeneration)
    val ctx = LocalContext.current
    val lostScope = rememberCoroutineScope()
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var lostUntil by remember(r.bookingId, expectedGeneration) { mutableStateOf<Long?>(null) }
    var lostBusy by remember(r.bookingId, expectedGeneration) { mutableStateOf(false) }
    var directContactDenied by remember(r.bookingId, expectedGeneration) { mutableStateOf(false) }
    var contactRevision by remember(r.bookingId, expectedGeneration) { mutableIntStateOf(0) }
    val lostOpened = (lostUntil ?: 0L) > SystemClock.elapsedRealtime()
    val isDriver = r.role == "driver"
    var thanked by remember(r.bookingId, expectedGeneration) { mutableStateOf(false) }
    var thanksBusy by remember(r.bookingId, expectedGeneration) { mutableStateOf(false) }
    // Уже говорил «рәхмәт» — не предлагаем второй раз (как в чеке такси).
    LaunchedEffect(r.bookingId, isDriver, expectedGeneration) {
        if (!isDriver && current()) ApiClient.getBookingTipInfo(r.bookingId, expectedGeneration).onSuccess { if (current()) thanked = it.alreadyThanked }
    }
    val lostErr = appText("Не получилось. Проверь сеть и повтори.", "Булманы. Селтәрҙе тикшереп ҡабатла.")
    DisposableEffect(lifecycle, r.bookingId, expectedGeneration) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME && (lostUntil ?: 0L) <= SystemClock.elapsedRealtime()) lostUntil = null
        }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer) }
    }
    LaunchedEffect(lostUntil) {
        val deadline = lostUntil ?: return@LaunchedEffect
        delay((deadline - SystemClock.elapsedRealtime()).coerceAtLeast(0L))
        if (lostUntil == deadline) lostUntil = null
    }

    fun denyDirectContact() {
        contactRevision++
        directContactDenied = true
        lostUntil = null
    }

    fun reportLostItem() {
        if (lostBusy || !current()) return
        lostBusy = true
        lostScope.launch {
            try {
                val result = ApiClient.bookingLostItem(r.bookingId, expectedGeneration)
                if (!current()) return@launch
                val openUntil = result.getOrNull()
                if (openUntil == null) {
                    val failure = result.exceptionOrNull()
                    if (failure.deniesCompletedContact()) denyDirectContact()
                    Toast.makeText(ctx, failure?.let { serverSaid(it, lostErr) } ?: lostErr, Toast.LENGTH_LONG).show()
                    return@launch
                }
                val fresh = ApiClient.getCompletedBookingContact(r.bookingId, r.role, expectedGeneration)
                if (!current()) return@launch
                val contact = fresh.getOrNull()
                if (fresh.exceptionOrNull().deniesCompletedContact() || contact?.canSendMessage == false) denyDirectContact()
                lostUntil = contact?.takeIf { it.canSendMessage }?.deadlineElapsedMs?.let { deadline ->
                    lostItemDisplayDeadline(openUntil, deadline, SystemClock.elapsedRealtime(), System.currentTimeMillis())
                }
                if (lostUntil != null) directContactDenied = false
                else Toast.makeText(ctx, lostErr, Toast.LENGTH_LONG).show()
            } finally {
                if (current()) lostBusy = false
            }
        }
    }
    // Оценка позже — прямо в квитанции (приёмка 18.10, п.7): ушла — строка «Твоя оценка» сразу на месте.
    var ratedStars by remember(r.bookingId, expectedGeneration) { mutableIntStateOf(0) }
    var rateBusy by remember(r.bookingId, expectedGeneration) { mutableStateOf(false) }
    val rateErr = appText("Оценка не ушла. Проверь сеть и попробуй ещё раз.", "Баһа ебәрелмәне. Селтәрҙе тикшереп, тағы бер тапҡыр ҡара.")
    val bankPayment = rememberRideshareCardPayment(r, expectedGeneration, canRead = ::current)
    val cardCheckout = rememberRideshareCardCheckout(r, expectedGeneration, bankPayment) { current() }
    val bankObligated = bankPayment.replacesDirectPayment(r.cardPaymentObligation)
    val bankReplacesDirect = bankObligated || cardCheckout.holdsDirect
    val showBank = bankObligated || bankPayment.payment?.hasOperation == true
    val payLabel = if (bankReplacesDirect) appText("Оплата картой", "Карта менән түләү") else payMethodLabel(r.payMethod)
    val shareChooser = appText("Поделиться квитанцией", "Квитанция менән бүлешеү")
    // Строки для шеринга считаем ЗАРАНЕЕ (appText — @Composable, внутри buildString его звать нельзя).
    val shTitle = appText("Юлдаш · Квитанция поездки", "Юлдаш · Сәфәр квитанцияһы")
    val shAmount = appText("Сумма", "Сумма")
    val shFare = appText("Согласованная сумма", "Килешелгән сумма")
    val shPastFare = appText("Прежняя согласованная сумма", "Элекке килешелгән сумма")
    val recordedAmountLabel = appText("Сумма в записи о поездке", "Сәфәр яҙмаһындағы сумма")
    val recordedAmount = if (r.amount > 0) fareAmount(r.amount.toLong()) else appText("Договорная", "Килешеү буйынса")
    val shDriver = appText("Водитель", "Йөрөтөүсе")
    val fare = r.detourFareAgreement
    val baggageFare = r.baggageFareAgreement
    val baggageSectionLabel = appText("Цена участка", "Юл өлөшө хаҡы")
    val baggageExtraLabel = appText("Доплата за багаж", "Багаж өсөн өҫтәмә хаҡ")
    val baggageDetourLabel = appText("Доля заезда", "Өҫтәмә инеү өлөшө")
    val baggageTotalLabel = if (baggageFare?.current == true) appText("Согласованная сумма с багажом", "Багаж менән килешелгән сумма")
        else appText("Ранее согласованная сумма с багажом", "Багаж менән алдан килешелгән сумма")
    val shareText = buildString {
        appendLine(shTitle)
        appendLine("${r.fromCity} → ${r.toCity}")
        appendLine(formatDepart(r.departAt))
        if (baggageFare != null) {
            val prices = baggageFare.fare
            appendLine("$recordedAmountLabel · $recordedAmount")
            appendLine("$baggageSectionLabel · ${fareAmount(prices.sectionRubles)}")
            appendLine("$baggageExtraLabel · ${fareAmount(prices.baggageRubles)}")
            prices.detourRubles?.let { appendLine("$baggageDetourLabel · ${fareAmount(it)}") }
            prices.totalRubles?.let { appendLine("$baggageTotalLabel · ${fareAmount(it)}") }
        } else if (fare == null) {
            appendLine("$shAmount: ${r.amount} ₽ · $payLabel")
        } else {
            val fareLabel = if (fare.current) shFare else shPastFare
            appendLine("$recordedAmountLabel · $recordedAmount")
            appendLine("$fareLabel: ${fareAmount(fare.fare.totalRubles)}")
        }
        if (r.driverName.isNotBlank()) appendLine("$shDriver: ${r.driverName}")
    }

    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        ReceiptIdentityCard(if (ratedStars > 0) r.copy(myStars = ratedStars) else r)
        AnimatedVisibility(!isDriver && r.canRate && r.myStars == 0 && ratedStars == 0) {
            ReceiptRateDriver(rateBusy) { stars ->
                if (rateBusy || !current()) return@ReceiptRateDriver
                rateBusy = true
                lostScope.launch {
                    ApiClient.rateBooking(r.bookingId, stars)
                        .onSuccess { if (current()) ratedStars = stars }
                        .onFailure { if (current()) Toast.makeText(ctx, serverSaid(it, rateErr), Toast.LENGTH_LONG).show() }
                    if (current()) rateBusy = false
                }
            }
        }

        if (showBank) RideshareCardPaymentSummary(bankPayment.copy(refresh = cardCheckout.refresh), isDriver) {
            RideshareCardCheckoutActions(cardCheckout, insideSummary = true)
        } else RideshareCardCheckoutActions(cardCheckout, insideSummary = false)

        if (!bankReplacesDirect || fare != null || baggageFare != null) AppCard {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        if (fare == null && baggageFare == null) {
                            Text(appText("Сумма поездки", "Сәфәр суммаһы"), color = CanonMuted, fontSize = 14.sp)
                            Text("${r.amount} ₽", color = CanonText, fontSize = 34.sp, fontWeight = FontWeight.Bold)
                        } else {
                            Text(recordedAmountLabel, color = CanonMutedStrong, style = CanonCaption)
                            Text(recordedAmount, color = CanonText, style = CanonBodyStrong)
                        }
                    }
                    if (r.paid && !bankReplacesDirect) {
                        Surface(shape = RoundedCornerShape(999.dp), color = CanonMint) {
                            Row(Modifier.padding(horizontal = 12.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                                Icon(Icons.Default.CheckCircle, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(16.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(appText("Оплачено", "Түләнгән"), color = CanonGreen2, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                            }
                        }
                    }
                }
                if (!bankReplacesDirect) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Icon(Icons.Default.Payments, contentDescription = null, tint = CanonMuted, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(8.dp))
                        Text(payLabel, color = CanonMutedStrong, fontSize = 14.sp, fontWeight = FontWeight.Medium)
                    }
                    Text(
                        appText("Это запись о поездке, как вы договорились. Оплата — напрямую между вами.",
                            "Был — килешкәнсә сәфәр яҙмаһы. Түләү — туранан-тура араларҙа."),
                        color = CanonMuted, fontSize = 12.sp, lineHeight = 17.sp,
                    )
                }
            }
        }

        if (baggageFare != null) BaggageFareReceiptCard(baggageFare)
        else fare?.let { DetourFareReceiptCard(it) }

        // Забытая вещь — обеим сторонам, ровно как в такси. Пока чат попутки не закрывался,
        // выход был не нужен; после того как мы закрыли его через сутки после поездки, телефон
        // с заднего сиденья стало не вернуть: номер второй стороны уже не виден (аудит 2026-08-06).
        AppCard {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Surface(color = CanonWarnBg, shape = CircleShape) {
                        Icon(Icons.Default.Search, contentDescription = null, tint = CanonWarn,
                            modifier = Modifier.padding(8.dp).size(18.dp))
                    }
                    Spacer(Modifier.width(12.dp))
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(appText("Забыл вещь?", "Әйбер оноттоңмо?"),
                            color = CanonText, fontSize = 16.sp, fontWeight = FontWeight.Bold)
                        Text(
                            if (lostOpened)
                                appText("Чат открыт. Напиши о забытой вещи.",
                                    "Чат асыҡ. Онотолған әйбер тураһында яҙ.")
                            else
                                appText("Запрос открывает чат на 48 часов. Если номер доступен, его можно увидеть в это же время.",
                                    "Һорау чатты 48 сәғәткә аса. Номерға рөхсәт булһа, уны ошо ваҡытта ҡарап була."),
                            color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp,
                        )
                    }
                }
                if (!lostOpened) {
                    AppButton(
                        text = if (isDriver) appText("Пассажир оставил вещь в машине", "Юлсы машинала әйбер ҡалдырҙы")
                            else appText("Я забыл вещь в машине", "Машинала әйбер ҡалдырҙым"),
                        onClick = ::reportLostItem,
                        style = AppButtonStyle.Secondary,
                        icon = Icons.Default.Search,
                        loading = lostBusy,
                    )
                }
                if (onOpenCompletedChat != null) {
                    AppButton(
                        text = appText("Открыть чат поездки", "Сәфәр чатын асыу"),
                        onClick = { if (current()) onOpenCompletedChat(r.bookingId) },
                        style = AppButtonStyle.Secondary,
                    )
                }
                val observedContactRevision = contactRevision
                if (directContactDenied) {
                    Text(appText("Связь по телефону сейчас недоступна.", "Әле телефон аша бәйләнеп булмай."),
                        style = CanonCaption, color = CanonMuted)
                } else key(observedContactRevision) {
                    CompletedRidePhoneAction(r.bookingId, r.role, expectedGeneration, canUse = {
                        current() && !directContactDenied && contactRevision == observedContactRevision
                    })
                }
            }
        }

        // «Рәхмәт» водителю — тёплый жест без денег. Сервер умел это с самого начала (ручку
        // и придумали для попуток), но кнопка появилась только в чеке такси, и обе ручки
        // никто не звал (аудит 2026-08-06). Сосед, подвёзший бесплатно, спасибо заслуживает
        // не меньше таксиста — а денег тут не двигается вовсе.
        if (!isDriver) {
            AppCard {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Surface(color = CanonMint, shape = CircleShape) {
                            Icon(Icons.Default.Favorite, contentDescription = null, tint = CanonGreen2,
                                modifier = Modifier.padding(8.dp).size(18.dp))
                        }
                        Spacer(Modifier.width(12.dp))
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Text(
                                if (thanked) appText("Рәхмәт сказан 💚", "Рәхмәт әйтелде 💚")
                                else appText("Сказать рәхмәт", "Рәхмәт әйтеү"),
                                color = CanonText, fontSize = 16.sp, fontWeight = FontWeight.Bold,
                            )
                            Text(
                                appText("Тёплое спасибо водителю — без денег.", "Йөрөтөүсегә йылы рәхмәт — аҡсаһыҙ."),
                                color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp,
                            )
                        }
                    }
                    if (!thanked) {
                        AppButton(
                            text = appText("Сказать рәхмәт", "Рәхмәт әйтеү"),
                            onClick = {
                                if (thanksBusy || !current()) return@AppButton
                                thanksBusy = true
                                lostScope.launch {
                                    if (!current()) return@launch
                                    ApiClient.sayBookingThanks(r.bookingId, expectedGeneration)
                                        .onSuccess { if (current()) thanked = true }
                                        .onFailure { if (current()) Toast.makeText(ctx, serverSaid(it, lostErr), Toast.LENGTH_LONG).show() }
                                    if (current()) thanksBusy = false
                                }
                            },
                            style = AppButtonStyle.Accent,
                            icon = Icons.Default.Favorite,
                            loading = thanksBusy,
                        )
                    }
                }
            }
        }

        // Тёплое спасибо + шеринг
        Text(
            appText("Спасибо, что едешь с Юлдашем 💚", "Юлдаш менән йөрөгәнең өсөн рәхмәт 💚"),
            color = CanonMuted, fontSize = 14.sp, textAlign = TextAlign.Center, modifier = Modifier.fillMaxWidth(),
        )
        AppButton(
            text = appText("Поделиться", "Бүлешеү"),
            onClick = { if (current()) ApiClient.runIfCurrentSession(expectedGeneration) { if (current()) shareRide(ctx, shareText, shareChooser) } },
            style = AppButtonStyle.Secondary,
            icon = Icons.Default.IosShare,
        )
    }
}

/** Both raw choices must be known; empty means the corresponding parent endpoint. */
internal fun receiptPersonalSegment(r: TripReceiptDto, nowElapsedMs: Long = SystemClock.elapsedRealtime()): String? {
    if (r.role == "driver" && (r.completedContactDeadlineElapsedMs ?: 0L) <= nowElapsedMs) return null
    val pickup = r.pickupStop?.ifEmpty { r.fromCity }?.takeIf(String::isNotBlank) ?: return null
    val dropoff = r.dropoffStop?.ifEmpty { r.toCity }?.takeIf(String::isNotBlank) ?: return null
    return "$pickup → $dropoff"
}

/** Read-only production summary; the instrumentation host exercises this exact component, without network/actions. */
@Composable
internal fun ReceiptIdentityCard(r: TripReceiptDto) {
    val segment = if (r.role != "driver" || completedContactWindowVisible(r.completedContactDeadlineElapsedMs))
        receiptPersonalSegment(r) else null
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
        // Шапка «Поездка завершена» — фиксированный ink-зелёный (белый текст читаем в обеих темах).
        Surface(shape = CanonCardShape, color = CanonGreenInk) {
            Column(
                Modifier
                    .fillMaxWidth()
                    .background(Brush.verticalGradient(listOf(CanonGreenInk, CanonGreenInkDark)), CanonCardShape)
                    .padding(CanonSpace.lg),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
            ) {
                AnimatedVisibility(visible = true, enter = scaleIn(tween(CanonMotion.SLOW)) + fadeIn()) {
                    Box(Modifier.size(56.dp).background(CanonOnAccent.copy(alpha = 0.16f), CircleShape), contentAlignment = Alignment.Center) {
                        Icon(Icons.Default.CheckCircle, contentDescription = null, tint = CanonOnAccent, modifier = Modifier.size(34.dp))
                    }
                }
                Text(appText("Поездка завершена", "Сәфәр тамамланды"), color = CanonOnAccent, style = CanonHeading)
                Text("${r.fromCity} → ${r.toCity}", color = CanonOnAccent.copy(alpha = 0.92f), style = CanonBody, textAlign = TextAlign.Center)
            }
        }

        // Детали
        AppCard {
            Column(Modifier.padding(CanonSpace.xs)) {
                segment?.let {
                    Column(
                        Modifier.fillMaxWidth().padding(CanonSpace.md),
                        verticalArrangement = Arrangement.spacedBy(CanonSpace.xs),
                    ) {
                        Text(appText("Твой участок", "Һинең юл өлөшөң"), style = CanonCaption, color = CanonMuted)
                        Text(it, modifier = Modifier.fillMaxWidth(), style = CanonBodyStrong, color = CanonText)
                    }
                    ReceiptDivider()
                }
                ReceiptRow(Icons.Default.Place, appText("Рейс", "Сәфәр"), "${r.fromCity} → ${r.toCity}")
                ReceiptDivider()
                ReceiptRow(Icons.Default.Schedule, appText("Дата и время", "Көн һәм ваҡыт"), formatDepart(r.departAt))
                ReceiptDivider()
                ReceiptRow(
                    Icons.Default.Person,
                    appText("Мест", "Урын"),
                    r.seats.toString(),
                )
                if (r.driverName.isNotBlank()) {
                    ReceiptDivider()
                    ReceiptDriverRow(r.driverName, r.driverVerified)
                }
                if (r.myStars in 1..5) {
                    ReceiptDivider()
                    ReceiptRow(Icons.Default.Star, appText("Твоя оценка", "Һинең баһаң"), starsText(r.myStars))
                }
            }
        }

    }
}

@Composable
internal fun ReceiptRow(icon: ImageVector, label: String, value: String) {
    Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
        Surface(color = CanonMint, shape = CircleShape) {
            Icon(icon, contentDescription = null, tint = CanonGreen2, modifier = Modifier.padding(8.dp).size(18.dp))
        }
        Spacer(Modifier.width(12.dp))
        Text(label, color = CanonMuted, fontSize = 14.sp)
        Spacer(Modifier.weight(1f))
        Text(value, color = CanonText, fontSize = 16.sp, fontWeight = FontWeight.Bold, textAlign = TextAlign.End)
    }
}

@Composable
internal fun ReceiptDriverRow(name: String, verified: Boolean) {
    Row(Modifier.fillMaxWidth().padding(CanonSpace.md), verticalAlignment = Alignment.Top) {
        Surface(color = CanonMint, shape = CircleShape) {
            Icon(Icons.Default.Person, contentDescription = null, tint = CanonGreen2, modifier = Modifier.padding(8.dp).size(18.dp))
        }
        Spacer(Modifier.width(CanonSpace.md))
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
            Text(appText("Водитель", "Йөрөтөүсе"), color = CanonMuted, style = CanonCaption)
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.Top) {
                if (verified) {
                    Icon(Icons.Default.Verified, contentDescription = appText("Проверен", "Тикшерелгән"), tint = CanonGreen2, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(CanonSpace.xs))
                }
                Text(name, modifier = Modifier.weight(1f), color = CanonText, style = CanonBodyStrong)
            }
        }
    }
}

@Composable
internal fun ReceiptDivider() {
    Box(Modifier.fillMaxWidth().padding(horizontal = 12.dp).height(1.dp).background(CanonHairlineGreen))
}

// ─────────────────── Состояния ───────────────────

@Composable
private fun ReceiptSkeleton() {
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        SkeletonBox(widthFraction = 1f, height = 120.dp, shape = CanonCardShape)
        SkeletonCard(lines = 4)
        SkeletonCard(lines = 2)
    }
}

/** 409: поездка ещё не завершена — спокойный, тёплый текст без тревоги. */
@Composable
private fun ReceiptPendingCard() {
    AppCard {
        Column(
            Modifier.padding(24.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Surface(color = CanonMint, shape = CircleShape) {
                Icon(Icons.Default.Schedule, contentDescription = null, tint = CanonGreen2, modifier = Modifier.padding(16.dp).size(30.dp))
            }
            Text(appText("Квитанция ещё не готова", "Квитанция әҙер түгел"), color = CanonText, fontWeight = FontWeight.Bold, fontSize = 19.sp, textAlign = TextAlign.Center)
            Text(
                appText("Она появится после завершения поездки. Хорошей дороги!", "Ул сәфәр тамамланғас барлыҡҡа килер. Юлың уң булһын!"),
                color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp, textAlign = TextAlign.Center,
            )
        }
    }
}

