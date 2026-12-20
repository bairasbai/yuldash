package com.yuldash.app

// «Пульс такси» (B7b-3) — живая панель админа: кто на линии, активные заказы, счётчики дня,
// воронка «смотрят цену → заказывают», разбивка по городам. Автообновление ~30с,
// честные состояния: скелетон / ошибка / пусто.

import android.util.JsonReader
import android.util.JsonToken
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.DirectionsCar
import androidx.compose.material.icons.filled.LocationOn
import androidx.compose.material3.Icon
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.PriceComplaintDto
import com.yuldash.app.data.TaxiFunnelDto
import com.yuldash.app.data.TaxiPulseDto
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.ReceiveChannel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull
import java.io.IOException
import java.io.StringReader
import java.net.SocketTimeoutException
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private const val TAXI_PULSE_INTERVAL_MS = 30_000L
private const val TAXI_PULSE_DEADLINE_MS = 20_000L
// A cancelled blocking read can outlive its screen. A new screen waits for its source only.
private val pulseReadLock = Mutex()
private val priceComplaintsReadLock = Mutex()

internal enum class AdminTaxiReadError { CONNECTION, ACCESS, TIMEOUT }

internal data class AdminTaxiSnapshot<T>(val value: T, val updatedAt: Long)

internal data class AdminTaxiFeed<T>(
    val snapshot: AdminTaxiSnapshot<T>? = null,
    val pending: Boolean = true,
    val error: AdminTaxiReadError? = null,
)

internal suspend fun <T> pollAdminTaxiFeed(
    retries: ReceiveChannel<Unit>,
    isCurrent: () -> Boolean,
    snapshot: () -> AdminTaxiFeed<T>,
    publish: (AdminTaxiFeed<T>) -> Unit,
    clock: () -> Long = System::currentTimeMillis,
    readLock: Mutex = Mutex(),
    read: suspend () -> Result<T>,
) = coroutineScope {
    while (isActive && isCurrent()) {
        // Losing visibility can leave a manual retry queued. This read already serves it.
        retries.tryReceive()
        val previous = snapshot()
        publish(previous.copy(pending = true))
        val worker = async {
            try {
                readLock.withLock {
                    if (!isCurrent()) throw CancellationException("Admin session changed")
                    read()
                }
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                Result.failure(error)
            }
        }
        val result = withTimeoutOrNull(TAXI_PULSE_DEADLINE_MS) { worker.await() }
        if (result == null) worker.cancel()
        ensureActive()
        if (!isCurrent()) return@coroutineScope

        val next = result?.fold(
            onSuccess = { AdminTaxiFeed(AdminTaxiSnapshot(it, clock()), pending = false) },
            onFailure = { error ->
                val denied = error is ApiException && (error.status == 401 || error.status == 403)
                when {
                    denied -> AdminTaxiFeed(pending = false, error = AdminTaxiReadError.ACCESS)
                    error is SocketTimeoutException -> AdminTaxiFeed(pending = false, error = AdminTaxiReadError.TIMEOUT)
                    else -> previous.copy(pending = false, error = AdminTaxiReadError.CONNECTION)
                }
            },
        ) ?: AdminTaxiFeed(pending = false, error = AdminTaxiReadError.TIMEOUT)
        publish(next)

        // Publish the deadline before waiting for blocking transport to unwind.
        if (result == null) worker.join()
        withTimeoutOrNull(TAXI_PULSE_INTERVAL_MS) { retries.receive() }
    }
}

@Composable
private fun <T> rememberAdminTaxiFeed(
    generation: Long,
    readLock: Mutex,
    read: suspend () -> Result<T>,
): Pair<AdminTaxiFeed<T>, () -> Unit> {
    var feed by remember(generation) { mutableStateOf(AdminTaxiFeed<T>()) }
    val retries = remember(generation) { Channel<Unit>(Channel.CONFLATED) }
    RepeatWhileVisible(generation) {
        pollAdminTaxiFeed(
            retries = retries,
            isCurrent = { ApiClient.isCurrentSession(generation) },
            snapshot = { feed },
            publish = { next -> ApiClient.runIfCurrentSession(generation) { feed = next } },
            readLock = readLock,
            read = read,
        )
    }
    val retry: () -> Unit = {
        ApiClient.runIfCurrentSession(generation) {
            if (!feed.pending && feed.error != null && retries.trySend(Unit).isSuccess) {
                feed = feed.copy(pending = true)
            }
        }
    }
    return feed to retry
}

@Composable
private fun AdminTaxiReadProblem(message: String, pending: Boolean, retry: () -> Unit) {
    AppCard {
        Column(Modifier.padding(CanonSpace.md), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Text(
                message,
                color = CanonText,
                style = CanonCaption,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
            AppButton(text = appText("Повторить", "Ҡабатлау"), onClick = retry, loading = pending)
        }
    }
}

@Composable
internal fun AdminTaxiPulseScreen(onBack: () -> Unit) {
    val generation by ApiClient.sessionChanges.collectAsState()
    val (pulse, retryPulse) = rememberAdminTaxiFeed(generation, pulseReadLock) { ApiClient.getTaxiPulse() }
    val (complaints, retryComplaints) = rememberAdminTaxiFeed(generation, priceComplaintsReadLock) { ApiClient.getPriceComplaints() }

    Scaffold(containerColor = CanonBg, topBar = { ScreenTopBar(appText("Пульс такси", "Такси пульсы"), onBack) }) { padding ->
        LazyColumn(
            Modifier.padding(padding).padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
            contentPadding = PaddingValues(vertical = 16.dp),
        ) {
            item {
                Text(
                    appText("Живая сводка: обновляется каждые 30 секунд.", "Йәнле күҙәтеү: һәр 30 секунд һайын яңыра."),
                    color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp,
                )
            }
            val p = pulse.snapshot?.value
            val updatedAt = pulse.snapshot?.updatedAt
            if (pulse.error != null) {
                item {
                    val message = when {
                        pulse.error == AdminTaxiReadError.ACCESS ->
                            appText("Доступ к сводке ограничен.", "Сводкаға инеү сикләнгән.")
                        p != null ->
                            appText("Не удалось обновить сводку. Показаны последние данные.", "Сводканы яңыртып булманы. Һуңғы мәғлүмәт күрһәтелә.")
                        else -> appText("Не удалось загрузить сводку.", "Сводканы йөкләп булманы.")
                    }
                    AdminTaxiReadProblem(message, pulse.pending, retryPulse)
                }
            }
            if (updatedAt != null) {
                item {
                    val time = remember(updatedAt) {
                        SimpleDateFormat("HH:mm:ss", Locale.ROOT).format(Date(updatedAt))
                    }
                    Text(appText("Обновлено $time", "Яңыртылды $time"), color = CanonMuted, style = CanonCaption)
                }
            }
            when {
                pulse.pending && p == null && pulse.error == null -> item {
                    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) { repeat(3) { SkeletonCard(lines = 2) } }
                }
                p != null -> {
                    item {
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            PulseTile(
                                value = "${p.driversOnline}",
                                label = appText("на линии", "линияла"),
                                accent = true,
                                modifier = Modifier.weight(1f).appearIn(0),
                            )
                            PulseTile(
                                value = "${p.ordersActive}",
                                label = appText("активных заказов", "актив заказ"),
                                accent = true,
                                modifier = Modifier.weight(1f).appearIn(0),
                            )
                        }
                    }
                    item {
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            PulseTile("${p.ordersToday}", appText("заказов сегодня", "бөгөн заказ"), modifier = Modifier.weight(1f).appearIn(1))
                            PulseTile("${p.doneToday}", appText("завершено", "тамамланды"), modifier = Modifier.weight(1f).appearIn(1))
                        }
                    }
                    item {
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            PulseTile("${p.cancelledToday}", appText("отмен", "кире алыу"), modifier = Modifier.weight(1f).appearIn(2))
                            PulseTile("${p.noShowToday}", appText("не вышли", "сыҡманы"), modifier = Modifier.weight(1f).appearIn(2))
                            PulseTile(
                                value = p.avgSearchSec?.let { formatSearchSec(it) } ?: "—",
                                label = appText("средний подбор", "уртаса эҙләү"),
                                modifier = Modifier.weight(1f).appearIn(2),
                            )
                        }
                    }
                    p.funnel?.let { f ->
                        item { PulseFunnelCard(f, Modifier.appearIn(3)) }
                    }
                    item {
                        Text(appText("По городам", "Ҡалалар буйынса"), color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp, modifier = Modifier.appearIn(4))
                    }
                    if (p.byCity.isEmpty()) {
                        item {
                            InfoCard(
                                title = appText("Пока тихо", "Әлегә тыныс"),
                                text = appText("Нет водителей на линии и активных заказов", "Линияла йөрөтөүселәр һәм актив заказдар юҡ"),
                                icon = Icons.Default.DirectionsCar,
                            )
                        }
                    } else {
                        p.byCity.forEachIndexed { i, c ->
                            item {
                                Surface(
                                    color = CanonSurface, shape = CanonItemShape,
                                    border = BorderStroke(1.dp, CanonBorder),
                                    modifier = Modifier.fillMaxWidth().appearIn(4 + i),
                                ) {
                                    Row(Modifier.padding(horizontal = 12.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                                        Icon(Icons.Default.LocationOn, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(18.dp))
                                        Spacer(Modifier.width(8.dp))
                                        Text(c.city, color = CanonText, fontSize = 16.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
                                        PulseDotStat(c.online, appText("на линии", "линияла"), CanonGreen2)
                                        Spacer(Modifier.width(12.dp))
                                        PulseDotStat(c.active, appText("заказы", "заказдар"), CanonTaxi)
                                    }
                                }
                            }
                        }
                    }
                }
            }
            val complaintItems = complaints.snapshot?.value
            item { SectionHeader(appText("Не согласны с ценой", "Хаҡ менән килешмәйҙәр")) }
            if (complaints.error != null) {
                item {
                    val message = when {
                        complaints.error == AdminTaxiReadError.ACCESS ->
                            appText("Доступ к списку жалоб ограничен.", "Зарҙар исемлегенә инеү сикләнгән.")
                        complaintItems != null ->
                            appText("Не удалось обновить жалобы. Показан последний список.", "Зарҙарҙы яңыртып булманы. Һуңғы исемлек күрһәтелә.")
                        else -> appText("Не удалось загрузить жалобы.", "Зарҙарҙы йөкләп булманы.")
                    }
                    AdminTaxiReadProblem(message, complaints.pending, retryComplaints)
                }
            } else if (complaints.pending && complaintItems == null) {
                item { SkeletonCard(lines = 2) }
            }
            if (complaintItems != null) {
                if (complaintItems.isEmpty()) {
                    item { Text(appText("Жалоб нет", "Зарҙар юҡ"), color = CanonMuted, style = CanonCaption) }
                }
                items(complaintItems, key = { it.id }) { c -> PriceComplaintCard(c) }
            }
            item { Spacer(Modifier.height(12.dp)) }
        }
    }
}

/**
 * Воронка «смотрят цену → заказывают». Главная цифра для правки тарифа: без неё падение
 * заказов после надбавки выглядит как «людей мало», а не как «дорого».
 *
 * Проценты приходят как Double? — null значит «никто не смотрел». Показывать в этом случае
 * 0% нельзя: «не приходили» и «пришли и ушли из-за цены» — противоположные новости.
 */
@Composable
private fun PulseFunnelCard(f: TaxiFunnelDto, modifier: Modifier = Modifier) {
    Surface(
        color = CanonSurface, shape = CanonItemShape,
        border = BorderStroke(1.dp, CanonBorder), modifier = modifier.fillMaxWidth(),
    ) {
        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    appText("Смотрят цену → заказывают", "Хаҡты ҡарайҙар → заказ бирәләр"),
                    color = CanonText, fontSize = 16.sp, fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f),
                )
                Text(
                    f.percentToday?.let { formatPercent(it) } ?: "—",
                    color = CanonGreen2, fontSize = 24.sp, fontWeight = FontWeight.Bold,
                )
            }
            Text(
                if (f.viewsToday == 0)
                    appText("Сегодня цену ещё никто не смотрел", "Бөгөн хаҡты әле бер кем ҡараманы")
                else
                    appText(
                        "Сегодня: ${f.ordersToday} из ${f.viewsToday} заказали",
                        "Бөгөн: ${f.viewsToday} кешенән ${f.ordersToday} заказ бирҙе",
                    ),
                color = CanonMuted, fontSize = 12.sp, lineHeight = 17.sp,
            )
            if (f.viewsPeriod > 0) {
                Text(
                    appText(
                        "За ${f.windowDays} дней: ${f.percentPeriod?.let { formatPercent(it) } ?: "—"} · ${f.ordersPeriod} из ${f.viewsPeriod}",
                        "${f.windowDays} көнгә: ${f.percentPeriod?.let { formatPercent(it) } ?: "—"} · ${f.viewsPeriod} кешенән ${f.ordersPeriod}",
                    ),
                    color = CanonMuted, fontSize = 12.sp, lineHeight = 17.sp,
                )
                FunnelBars(f.byDay.reversed())
            }
        }
    }
}

/**
 * Столбики по дням, старые слева. Высота — просмотры, залитая часть снизу — заказы:
 * видно и «сколько людей приходило», и «сколько из них доехало до кнопки», одним взглядом.
 */
@Composable
private fun FunnelBars(days: List<com.yuldash.app.data.TaxiFunnelDayDto>) {
    if (days.isEmpty()) return
    val maxViews = days.maxOf { it.views }.coerceAtLeast(1)
    Row(
        Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.Bottom,
    ) {
        days.forEach { d ->
            // Столбик тянется из нуля: панель «оживает», а не подставляет готовую картинку.
            val viewsH by animateFloatAsState(
                BAR_MAX_DP * d.views / maxViews, tween(CanonMotion.SLOW), label = "funnelViews",
            )
            val ordersH by animateFloatAsState(
                BAR_MAX_DP * d.orders / maxViews, tween(CanonMotion.SLOW), label = "funnelOrders",
            )
            Column(
                Modifier.weight(1f),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Box(Modifier.height(BAR_MAX_DP.dp), contentAlignment = Alignment.BottomCenter) {
                    Surface(
                        color = CanonMint, shape = CanonTinyShape,
                        modifier = Modifier.fillMaxWidth().height(viewsH.dp.coerceAtLeast(3.dp)),
                    ) {
                        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.BottomCenter) {
                            Surface(
                                color = CanonGreen2, shape = CanonTinyShape,
                                modifier = Modifier.fillMaxWidth().height(ordersH.dp),
                            ) {}
                        }
                    }
                }
                Text(dayLabel(d.day), color = CanonMuted, fontSize = 12.sp, maxLines = 1)
            }
        }
    }
}

/** Высота самого высокого столбика воронки, dp. */
private const val BAR_MAX_DP = 44f

/** «2026-08-28» → «28»: в неделе число дня однозначно, а места в столбике мало. */
private fun dayLabel(iso: String): String = iso.takeLast(2)

/** «26.5» → «27%»: доля процента в такой метрике — шум, а не точность. */
private fun formatPercent(p: Double): String = "${Math.round(p)}%"

private val complaintNumber = Regex("[+-]?(?:[0-9]+(?:\\.[0-9]*)?|\\.[0-9]+)(?:[eE][+-]?[0-9]+)?")

private val complaintRadixNumber = Regex("0(?:[xX][0-9a-fA-F]+|[oO][0-7]+|[bB][01]+)")

private fun parseComplaintAmount(text: String): Double? {
    if (complaintNumber.matches(text)) return text.toDoubleOrNull()
    if (!complaintRadixNumber.matches(text)) return null

    val radix = when (text[1].lowercaseChar()) {
        'x' -> 16
        'o' -> 8
        else -> 2
    }
    return text.substring(2).toBigInteger(radix).toDouble()
}

internal fun formatPriceComplaintBreakdown(raw: String): String {
    if (raw.isBlank()) return ""

    return try {
        JsonReader(StringReader(raw)).use { reader ->
            if (reader.peek() != JsonToken.BEGIN_OBJECT) return ""
            reader.beginObject()
            val amounts = linkedMapOf<String, String?>()
            while (reader.hasNext()) {
                val key = reader.nextName()
                amounts[key] = when (reader.peek()) {
                    JsonToken.NUMBER, JsonToken.STRING -> {
                        val text = reader.nextString()
                        val amount = parseComplaintAmount(text.trim())
                        text.takeIf { amount != null && amount.isFinite() && amount != 0.0 }
                    }
                    else -> {
                        reader.skipValue()
                        null
                    }
                }
            }
            reader.endObject()
            if (reader.peek() != JsonToken.END_DOCUMENT) return ""

            amounts.mapNotNull { (key, value) -> value?.let { "$key: $it" } }.joinToString(" · ")
        }
    } catch (_: IOException) {
        ""
    } catch (_: IllegalStateException) {
        ""
    }
}

/** Одна жалоба: сумма, причина словами и то, что человек дописал сам. */
@Composable
private fun PriceComplaintCard(c: PriceComplaintDto) {
    val breakdown = remember(c.breakdown) { formatPriceComplaintBreakdown(c.breakdown) }
    val reason = when (c.reason) {
        "expensive_for_distance" -> appText("дорого для такого расстояния", "был ара өсөн ҡиммәт")
        "was_cheaper" -> appText("минуту назад было дешевле", "бер минут элек арзаныраҡ ине")
        "line_unclear" -> appText("не понял строку в счёте", "иҫәптәге юлды аңламаған")
        else -> appText("другое", "башҡа")
    }
    Surface(color = CanonSurface, shape = CanonItemShape,
        border = BorderStroke(1.dp, CanonBorder), modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("${c.price} ₽", color = CanonText, fontSize = 16.sp, fontWeight = FontWeight.Bold)
                Spacer(Modifier.width(8.dp))
                Text(reason, color = CanonMuted, fontSize = 12.sp, modifier = Modifier.weight(1f))
            }
            if (c.comment.isNotBlank()) {
                Text(c.comment, color = CanonText, fontSize = 12.sp, lineHeight = 17.sp)
            }
            if (breakdown.isNotEmpty()) {
                Text(breakdown, color = CanonMuted, fontSize = 12.sp, lineHeight = 17.sp)
            }
        }
    }
}

/** Средний подбор: до 100с — секундами, дальше — минутами (панель читается с одного взгляда). */
private fun formatSearchSec(sec: Double): String =
    if (sec < 100) "${sec.toInt()} с" else "${(sec / 60).toInt()} мин"

/** Плитка цифры: крупное значение + спокойная подпись; акцентные — мятная подложка. */
@Composable
private fun PulseTile(value: String, label: String, modifier: Modifier = Modifier, accent: Boolean = false) {
    Surface(
        color = if (accent) CanonMint else CanonSurface,
        shape = CanonItemShape,
        border = BorderStroke(1.dp, if (accent) CanonGreen2.copy(alpha = 0.35f) else CanonBorder),
        modifier = modifier,
    ) {
        Column(Modifier.padding(horizontal = 12.dp, vertical = 12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(value, color = if (accent) CanonGreen2 else CanonText, fontSize = 24.sp, fontWeight = FontWeight.Bold, maxLines = 1)
            Text(label, color = CanonMuted, fontSize = 12.sp, maxLines = 1)
        }
    }
}

/** «● 3 на линии» — компактная пара точка-цифра-подпись в строке города. */
@Composable
private fun PulseDotStat(count: Int, label: String, color: androidx.compose.ui.graphics.Color) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Surface(color = color, shape = CircleShape, modifier = Modifier.size(8.dp)) {}
        Spacer(Modifier.width(4.dp))
        Text("$count", color = CanonText, fontSize = 16.sp, fontWeight = FontWeight.Bold)
        Spacer(Modifier.width(4.dp))
        Text(label, color = CanonMuted, fontSize = 12.sp)
    }
}
