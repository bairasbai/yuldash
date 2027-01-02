package com.yuldash.app

// ============================ «Мои поездки на такси» (пассажир) ============================
// Зачем экран: чек за поездку жил ровно одну сессию — он открывался только из финальной карточки
// только что завершённого заказа. Закрыл экран → чек потерян навсегда. А чек нужен позже: справка
// на работу, спор по сумме, «забыл вещь в машине», просто «сколько я потратил за месяц».
// У Яндекс Такси история поездок — базовый экран, у нас её не было вовсе.
//
// Что показываем: завершённые и отменённые заказы сверху вниз, с датой, маршрутом и суммой.
// Тап по завершённой → чек. Все состояния (загрузка / пусто / ошибка) + обновление жестом.

import android.widget.Toast
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.History
import androidx.compose.material.icons.filled.LocalTaxi
import androidx.compose.material.icons.filled.Star
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.InstantOrderDto
import kotlinx.coroutines.launch

/**
 * История поездок пассажира на такси.
 *
 * @param onOpenReceipt открыть чек за поездку (для завершённых)
 */
@Composable
internal fun MyTaxiTripsScreen(onBack: () -> Unit, onOpenReceipt: (Int) -> Unit) {
    val generation by ApiClient.sessionChanges.collectAsState()
    key(generation) { MyTaxiTripsContent(generation, onBack, onOpenReceipt) }
}

@Composable
private fun MyTaxiTripsContent(generation: Long, onBack: () -> Unit, onOpenReceipt: (Int) -> Unit) {
    var orders by remember { mutableStateOf<List<InstantOrderDto>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf(false) }
    var reload by remember { mutableStateOf(0) }

    LaunchedEffect(reload) {
        loading = true
        ApiClient.getMyInstantOrders(limit = 50, expectedGeneration = generation)
            .onSuccess { list ->
                // Показываем только завершённое: активный заказ живёт на своём экране,
                // здесь он бы сбивал с толку («поездка идёт, а я в истории»).
                orders = list.filter { it.status == "done" || it.status == "cancelled" || it.status == "expired" }
                error = false
            }
            .onFailure { error = true }
        loading = false
    }

    Scaffold(
        containerColor = CanonBg,
        topBar = { ScreenTopBar(appText("Мои поездки на такси", "Такситағы сәфәрҙәрем"), onBack) },
    ) { padding ->
        AppPullRefresh(
            refreshing = loading && orders.isNotEmpty(),
            onRefresh = { reload++ },
            modifier = Modifier.padding(padding),
        ) {
            LazyColumn(
                modifier = Modifier.fillMaxSize().padding(horizontal = 16.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
                contentPadding = PaddingValues(top = 12.dp, bottom = 24.dp),
            ) {
                // Список не обновился, а на экране остались прежние поездки. Раньше это было
                // молчанием: жест срабатывал вхолостую, свежая поездка не появлялась, и человек
                // решал, что чека за неё просто нет.
                if (error && orders.isNotEmpty()) {
                    item(key = "stale") { AppStaleStrip(onRetry = { reload++ }) }
                }
                when {
                    loading && orders.isEmpty() -> item {
                        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                            repeat(3) { SkeletonCard(lines = 2) }
                        }
                    }
                    error && orders.isEmpty() -> item { AppErrorState(onRetry = { reload++ }) }
                    orders.isEmpty() -> item {
                        AppEmptyState(
                            title = appText("Поездок пока нет", "Сәфәрҙәр әлегә юҡ"),
                            text = appText(
                                "Здесь появятся все твои поездки на такси — с чеком за каждую.",
                                "Бында такситағы бөтә сәфәрҙәрең күренер — һәр береһе өсөн чек менән.",
                            ),
                            icon = Icons.Default.History,
                        )
                    }
                    else -> items(orders, key = { it.id }) { o ->
                        TaxiTripHistoryCard(
                            order = o,
                            generation = generation,
                            onClick = { if (o.status == "done") onOpenReceipt(o.id) },
                        )
                    }
                }
            }
        }
    }
}

/** Срок очереди действует и в открытой истории, где нет опроса заказа. */
@Composable
internal fun rememberTaxiQueueActive(waitUntil: String?): Boolean {
    val deadline = remember(waitUntil) { waitUntil?.let(::parseIsoUtcMillis) } ?: return false
    var live by remember(deadline) { mutableStateOf(deadline > System.currentTimeMillis()) }
    LaunchedEffect(deadline) {
        kotlinx.coroutines.delay((deadline - System.currentTimeMillis()).coerceAtLeast(0L))
        live = false
    }
    return live
}

/** Карточка одной поездки: дата, маршрут, сумма. Завершённая — открывает чек. */
@Composable
private fun TaxiTripHistoryCard(order: InstantOrderDto, generation: Long, onClick: () -> Unit) {
    val done = order.status == "done"
    val waiting = order.status == "expired" && rememberTaxiQueueActive(order.waitUntil)
    val systemTimeout = order.status == "expired" &&
        order.cancelBy == "system" && order.cancelReason == "stuck_timeout"
    // Сумма, которую человек РЕАЛЬНО отдал: со скидкой по промокоду, если она была. Полная цена
    // здесь была бы враньём — в истории ищут, сколько потратили, а не прейскурант. Фолбэк на
    // старый сервер уже внутри passengerPayKop, второй раз его городить не нужно.
    // Копейки не режем: цена такси считается по тарифу и суржу, круглой почти не бывает.
    // «188 ₽» в списке против «188,50 ₽» в чеке — первый же повод усомниться в приложении.
    val payKop = order.passengerPayKop
    AppCard(onClick = if (done) onClick else null) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Surface(color = if (done) CanonMint else CanonWarnBg, shape = CircleShape) {
                    Icon(
                        Icons.Default.LocalTaxi,
                        contentDescription = null,
                        tint = if (done) CanonGreen2 else CanonWarn,
                        modifier = Modifier.padding(8.dp).size(20.dp),
                    )
                }
                Spacer(Modifier.width(8.dp))
                Column(Modifier.weight(1f)) {
                    Text(
                        tripDayLabel(order.createdAt),
                        color = CanonText, fontSize = 16.sp, fontWeight = FontWeight.Bold,
                    )
                    Text(
                        when {
                            done -> appText("Поездка завершена", "Сәфәр тамамланды")
                            order.status == "cancelled" -> appText("Отменена", "Кире алынған")
                            order.isScheduledTimeout -> scheduledTimeoutTitle()
                            waiting -> appText("Ожидание машины", "Машина көтөү")
                            systemTimeout -> appText("Поиск завершён", "Эҙләү тамамланды")
                            else -> appText("Машину не нашли", "Машина табылманы")
                        },
                        color = if (done) CanonMuted else CanonWarn, fontSize = 12.sp,
                    )
                }
                if (done && !order.hasPassengerEarlyExit && payKop > 0) {
                    Text(
                        kopToRub(payKop),
                        color = CanonText, fontSize = 19.sp, fontWeight = FontWeight.Bold,
                    )
                }
            }
            TripRouteLine(appText("Откуда", "Ҡайҙан"), order.fromText)
            TripRouteLine(appText("Куда", "Ҡайҙа"), order.toText)
            if (order.isScheduledTimeout) Text(scheduledTimeoutBody(), style = CanonBody, color = CanonText)
            if (order.status == "cancelled" && order.cancelFeeKop > 0) {
                // Это зафиксированная плата за отмену, а не факт списания.
                val fee = kopToRub(order.cancelFeeKop)
                Text(
                    appText("Плата за отмену: $fee", "Кире алыу өсөн түләү: $fee"),
                    color = CanonMuted,
                    style = CanonBody,
                )
            }
            if (done) {
                Text(
                    appText("Нажми, чтобы открыть чек", "Чекты асыр өсөн баҫ"),
                    color = CanonGreen2, fontSize = 12.sp, fontWeight = FontWeight.SemiBold,
                )
            }
            if (done || order.status == "cancelled" || (order.status == "expired" && !waiting)) {
                ClosedTaxiGuestAccess(order, generation)
            }
            // Оценка жила ТОЛЬКО на свежем финальном экране: закрыл его — и оценить поездку
            // было негде, хотя окно оценки открыто 60 дней. Человек, который вспомнил про
            // водителя вечером, упирался в стену (аудит сценариев 30.08).
            if (order.canRate) {
                var open by rememberSaveable(order.id) { mutableStateOf(order.myStars > 0) }
                AnimatedVisibility(visible = !open) {
                    TextButton(
                        onClick = { open = true },
                        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                    ) {
                        Icon(Icons.Default.Star, contentDescription = null,
                             tint = CanonStar, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(8.dp))
                        Text(
                            appText("Оценить поездку", "Сәфәрҙе баһалау"),
                            color = CanonGreen2, fontSize = 14.sp, fontWeight = FontWeight.SemiBold,
                        )
                    }
                }
                AnimatedVisibility(visible = open) {
                    TaxiHistoryRating(order, generation)
                }
            }
        }
    }
}

/** Строка маршрута: подпись + адрес. Длинный адрес переносится, а не режется многоточием. */
@Composable
private fun TripRouteLine(label: String, value: String) {
    if (value.isBlank()) return
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(label, color = CanonMuted, fontSize = 14.sp, modifier = Modifier.width(64.dp))
        Text(value, color = CanonText, fontSize = 14.sp, lineHeight = 20.sp, modifier = Modifier.fillMaxWidth())
    }
}

/** ISO-время с сервера (UTC) → «ДД.ММ.ГГГГ, ЧЧ:ММ» в часах человека.
 *  Нарезка строки показывала бы UTC как местное — поездка в 23:10 попадала бы во вчерашний
 *  день, и человек не нашёл бы её в истории там, где ищет (разбор №2, 2026-08-03). */
@Composable
private fun tripDayLabel(iso: String?): String {
    if (iso.isNullOrBlank()) return appText("Поездка", "Сәфәр")
    val ms = parseIsoUtcMillis(iso) ?: return iso.substringBefore('T')
    val c = java.util.Calendar.getInstance().apply { timeInMillis = ms }
    return String.format(
        java.util.Locale.US, "%02d.%02d.%04d, %02d:%02d",
        c.get(java.util.Calendar.DAY_OF_MONTH), c.get(java.util.Calendar.MONTH) + 1,
        c.get(java.util.Calendar.YEAR),
        c.get(java.util.Calendar.HOUR_OF_DAY), c.get(java.util.Calendar.MINUTE),
    )
}

@Composable
private fun TaxiHistoryRating(order: InstantOrderDto, generation: Long) {
    val isDriver = order.role == "driver"
    val isCurrent = LocalTaxiCompletionActive.current
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    var stars by remember(order.id, order.myStars) { mutableIntStateOf(order.myStars) }
    var sending by remember(order.id) { mutableStateOf(false) }
    var showReport by remember(order.id) { mutableStateOf(false) }
    val thanksMsg = appText("Спасибо за оценку!", "Баһа өсөн рәхмәт!")
    val rateFail = appText("Не получилось оценить. Проверь сеть.", "Баһалап булманы. Селтәрҙе тикшер.")
    val sentMsg = appText("Жалоба отправлена. Спасибо, разберёмся.", "Ялыу ебәрелде. Рәхмәт, тикшерербеҙ.")
    val sendFail = appText("Не удалось отправить. Проверь сеть.", "Ебәреп булманы. Селтәрҙе тикшер.")
    Card(colors = CardDefaults.cardColors(containerColor = CanonSurface), shape = CanonItemShape, modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.fillMaxWidth().padding(16.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                if (isDriver) appText("Как прошла поездка с пассажиром?", "Пассажир менән сәфәр нисек үтте?")
                else appText("Как прошла поездка?", "Сәфәр нисек үтте?"),
                color = CanonText, fontSize = 16.sp, fontWeight = FontWeight.Bold, textAlign = TextAlign.Center,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                (1..5).forEach { n ->
                    val filled = n <= stars
                    val scale by animateFloatAsState(if (filled) 1f else 0.86f, label = "star$n")
                    val starCd = starsText(n)
                    // Тач-цель ≥48dp (иконка визуально 40dp внутри), анимация масштаба сохранена.
                    Box(
                        modifier = Modifier
                            .size(48.dp)
                            .clickable(enabled = order.canRate && !sending) {
                                if (sending || !isCurrent(order.id)) return@clickable
                                sending = true
                                scope.launch {
                                    val result = ApiClient.rateInstantOrder(order.id, n, expectedGeneration = generation, expectedRole = order.role)
                                    sending = false
                                    if (!isCurrent(order.id) || !ApiClient.isCurrentSession(generation)) return@launch
                                    result.onSuccess {
                                        stars = n
                                        Toast.makeText(ctx, thanksMsg, Toast.LENGTH_SHORT).show()
                                    }.onFailure { Toast.makeText(ctx, serverSaid(it, rateFail), Toast.LENGTH_LONG).show() }
                                }
                            },
                        contentAlignment = Alignment.Center,
                    ) {
                        Icon(
                            Icons.Default.Star,
                            contentDescription = starCd,
                            tint = if (filled) CanonStar else CanonMuted,
                            modifier = Modifier.size(40.dp).graphicsLayer { scaleX = scale; scaleY = scale },
                        )
                    }
                }
            }
            Text(
                appText("Оценка анонимна — видно только средний рейтинг.", "Баһа аноним — тик уртаса рейтинг күренә."),
                color = CanonMuted, fontSize = 12.sp, textAlign = TextAlign.Center,
            )
            // «Рәхмәт» — сразу здесь, а не только в чеке: до чека нужно догадаться, а сказать
            // спасибо хочется в ту же минуту. Денег не двигаем: это жест, а не чаевые, и кнопки
            // с суммой у нас нет намеренно — платёж идёт мимо приложения, и такая кнопка врала бы.
            if (!isDriver) InstantThanksRow(orderId = order.id, generation = generation)
            TextButton(onClick = { showReport = true }) {
                Text(
                    if (isDriver) appText("Пожаловаться на пассажира", "Пассажирға ялыу")
                    else appText("Пожаловаться на водителя", "Йөрөтөүсегә ялыу"),
                    color = CanonMuted, fontSize = 14.sp,
                )
            }
        }
    }
    if (showReport) {
        ReportCategoryDialog(
            title = if (isDriver) appText("Жалоба на пассажира", "Пассажирға ялыу")
            else appText("Жалоба на водителя", "Йөрөтөүсегә ялыу"),
            categories = if (isDriver) reportCategoriesPassenger() else reportCategoriesDriver(),
            onDismiss = { showReport = false },
            onSend = { category, details ->
                showReport = false
                scope.launch {
                    if (!isCurrent(order.id)) return@launch
                    ApiClient.reportUser(reason = details, category = category, orderId = order.id, expectedGeneration = generation)
                        .onSuccess { Toast.makeText(ctx, sentMsg, Toast.LENGTH_SHORT).show() }
                        .onFailure { Toast.makeText(ctx, serverSaid(it, sendFail), Toast.LENGTH_LONG).show() }
                }
            },
        )
    }
}

/**
 * «Сказать рәхмәт» водителю — строкой на экране завершения.
 *
 * Механизм существовал давно: ручка на сервере, метод в клиенте, кнопка в чеке. Но чек человек
 * открывает редко — сначала надо догадаться, что он есть. Тёплое спасибо жило за двумя тапами
 * от той минуты, когда его хочется сказать.
 *
 * Это же и наш ответ чаевым: кнопки с суммой у нас нет намеренно — платёж идёт мимо приложения,
 * и такая кнопка врала бы. Жест ничего не стоит и до водителя доходит.
 */
@Composable
private fun InstantThanksRow(orderId: Int, generation: Long) {
    val isCurrent = LocalTaxiCompletionActive.current
    val scope = rememberCoroutineScope()
    var thanked by remember(orderId) { mutableStateOf(false) }
    var busy by remember(orderId) { mutableStateOf(false) }
    // Спрашиваем сервер, не благодарил ли он уже: предлагать второй раз то, что человек
    // сделал минуту назад, — мелкая, но обидная небрежность.
    LaunchedEffect(orderId) {
        ApiClient.getInstantTipInfo(orderId, expectedGeneration = generation).onSuccess { thanked = it.alreadyThanked }
    }
    Surface(
        onClick = {
            if (thanked || busy || !isCurrent(orderId)) return@Surface
            busy = true
            scope.launch {
                ApiClient.sayInstantThanks(orderId, expectedGeneration = generation).onSuccess { thanked = true }
                busy = false
            }
        },
        color = if (thanked) CanonMint else CanonBg,
        shape = CanonItemShape,
        modifier = Modifier.fillMaxWidth(),
    ) {
        // По центру, как и всё в карточке оценки: заголовок, звёзды, подпись и «пожаловаться»
        // центрированы, и один блок, прижатый влево, ломал ось — глаз спотыкался именно
        // на нём, хотя виноват был не он, а разнобой.
        Column(
            Modifier.fillMaxWidth().padding(CanonSpace.md).heightIn(min = 48.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(CanonSpace.xs),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
            ) {
                // Одно сердце, а не два: рядом с иконкой стояло ещё и эмодзи в тексте.
                Icon(
                    Icons.Default.Favorite,
                    contentDescription = null,
                    tint = CanonGreen2,
                    modifier = Modifier.size(18.dp),
                )
                Text(
                    if (thanked) appText("«Рәхмәт» сказан", "Рәхмәт әйтелде")
                    else appText("Понравилось? Скажи «рәхмәт»", "Оҡшанымы? Рәхмәт әйт"),
                    style = CanonBodyStrong,
                    color = CanonText,
                    textAlign = TextAlign.Center,
                )
            }
            Text(
                if (thanked) appText("Водитель это увидит", "Йөрөтөүсе быны күрер")
                else appText("Тёплое спасибо водителю — без денег", "Йөрөтөүсегә йылы рәхмәт — аҡсаһыҙ"),
                style = CanonCaption,
                color = CanonMuted,
                textAlign = TextAlign.Center,
            )
        }
    }
}
