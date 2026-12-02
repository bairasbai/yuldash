package com.yuldash.app

// В «Моих откликах» водитель сначала видит, чей ход, затем цену и действия.
// Типографика и сетка обеих сторон торга живут в BargainUi.kt.

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Bolt
import androidx.compose.material.icons.filled.Cancel
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Handshake
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.SwapHoriz
import androidx.compose.material3.Icon
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import android.widget.Toast
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.RequestTravelerApi
import com.yuldash.app.data.ResponseDto
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

@Composable
internal fun DriverResponsesScreen(onBack: () -> Unit, onOpenTrip: (Int) -> Unit = {}) {
    val session by ApiClient.sessionChanges.collectAsState()
    val ownerRole by ApiClient.roleChanges.collectAsState()
    var mounted by remember(session, ownerRole) { mutableStateOf(true) }
    DisposableEffect(session, ownerRole) { onDispose { mounted = false } }
    fun current() = mounted && ApiClient.isCurrentSession(session) && ApiClient.cachedRole() == ownerRole
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    var rows by remember(session, ownerRole) { mutableStateOf<List<ResponseDto>>(emptyList()) }
    var loading by remember(session, ownerRole) { mutableStateOf(true) }
    var error by remember(session, ownerRole) { mutableStateOf(false) }
    var busy by remember(session, ownerRole) { mutableStateOf(false) }
    var tick by remember(session, ownerRole) { mutableStateOf(0) }
    var pendingFailure by remember(session, ownerRole) { mutableStateOf<Pair<Int, String>?>(null) }
    var counterFor by remember(session, ownerRole) { mutableStateOf<ResponseDto?>(null) }
    var travelerConsent by remember(session, ownerRole) { mutableStateOf<Triple<Int, String, Int>?>(null) }
    val failMsg = appText("Не получилось. Проверь сеть и повтори.", "Булманы. Селтәрҙе тикшереп ҡабатла.")
    val waitingMsg = appText("Ждём подтверждения владельца заявки.", "Ғариза хужаһының раҫлауын көтәбеҙ.")

    LaunchedEffect(tick, session, ownerRole) {
        loading = true
        error = false
        val failure = pendingFailure
        val result = ApiClient.getMyResponses()
        if (!isActive || !current()) return@LaunchedEffect
        result.onSuccess { rows = it }.onFailure { error = true }
        loading = false
        if (failure != null && pendingFailure == failure) {
            val saved = result.getOrNull()?.any {
                it.id == failure.first && it.status == "accepted" && it.acceptedBookingId != null
            } == true
            if (!saved) Toast.makeText(ctx, failure.second, Toast.LENGTH_LONG).show()
            pendingFailure = null
            busy = false
        }
    }

    Scaffold(containerColor = CanonBg, topBar = { ScreenTopBar(appText("Мои отклики", "Минең яуаптарым"), onBack) }) { padding ->
        // Торг ведут двое: пассажир отвечает на твою цену, пока ты смотришь этот экран.
        // Без жеста единственным способом увидеть ответ было выйти и зайти заново.
        AppPullRefresh(
            refreshing = loading && rows.isNotEmpty(),
            onRefresh = { tick++ },
            modifier = Modifier.padding(padding),
        ) {
        DriverResponsesContent(
            loading = loading,
            error = error,
            responses = rows,
            busy = busy,
            onRetry = { tick++ },
            onAccept = { r ->
                if (busy || !current()) return@DriverResponsesContent
                if (r.status == "accepted") {
                    r.acceptedBookingId?.let(onOpenTrip)
                    return@DriverResponsesContent
                }
                if (r.status != "offered" || !r.canAccept) return@DriverResponsesContent
                busy = true; val id = r.id
                scope.launch {
                    if (!current()) return@launch
                    ApiClient.acceptResponse(id)
                        .onSuccess { bid -> if (current()) { busy = false; tick++; onOpenTrip(bid) } }
                        .onFailure { failure ->
                            if (!current()) return@onFailure
                            if ((failure as? ApiException)?.detailCode == RequestTravelerApi.CONFIRMATION_REQUIRED) {
                                val offer = RequestTravelerApi.offer(id, session).getOrNull()
                                if (!current()) return@onFailure
                                val version = offer?.optString("version").orEmpty()
                                if (version.length == 64 && offer?.optString("last_offer_by") == "passenger") {
                                    travelerConsent = Triple(id, version, offer.optInt("price"))
                                    busy = false
                                    return@onFailure
                                }
                            }
                            pendingFailure = id to serverSaid(failure, failMsg)
                            tick++
                        }
                }
            },
            onCounter = { r -> if (current() && !busy) counterFor = r },
            onDecline = { r ->
                if (busy || !current()) return@DriverResponsesContent
                busy = true; val id = r.id
                scope.launch {
                    if (!current()) return@launch
                    ApiClient.declineResponse(id)
                        .onFailure { if (current()) Toast.makeText(ctx, (it as? com.yuldash.app.data.ApiException)?.message ?: failMsg, Toast.LENGTH_SHORT).show() }
                    if (current()) { busy = false; tick++ }
                }
            },
        )
        }
    }

    travelerConsent?.let { (id, version, price) ->
        RequestTravelerConsentDialog(price, busy, onDismiss = { travelerConsent = null }) {
            if (busy || !current()) return@RequestTravelerConsentDialog
            busy = true
            scope.launch {
                RequestTravelerApi.consent(id, version, session)
                    .onSuccess { if (current()) Toast.makeText(ctx, waitingMsg, Toast.LENGTH_LONG).show() }
                    .onFailure { if (current()) Toast.makeText(ctx, serverSaid(it, failMsg), Toast.LENGTH_LONG).show() }
                if (current()) { busy = false; travelerConsent = null; tick++ }
            }
        }
    }
    counterFor?.let { target ->
        CounterPriceDialog(
            current = target.onTable,
            roundsLeft = (BARGAIN_MAX_TOTAL_UI - target.bargainRounds).coerceAtLeast(1),
            busy = busy,
            onDismiss = { counterFor = null },
            onSend = { price ->
                if (!current() || busy) return@CounterPriceDialog
                busy = true; val id = target.id
                scope.launch {
                    if (!current()) return@launch
                    ApiClient.counterOffer(id, price)
                        .onFailure { if (current()) Toast.makeText(ctx, (it as? com.yuldash.app.data.ApiException)?.message ?: failMsg, Toast.LENGTH_LONG).show() }
                    if (current()) { busy = false; counterFor = null; tick++ }
                }
            },
        )
    }
}

/** Чистый рендер: все состояния (загрузка / ошибка+повтор / пусто / список) — данные параметрами. */
@Composable
internal fun DriverResponsesContent(
    loading: Boolean,
    error: Boolean,
    responses: List<ResponseDto>,
    busy: Boolean,
    onRetry: () -> Unit,
    onAccept: (ResponseDto) -> Unit,
    onCounter: (ResponseDto) -> Unit = {},
    onDecline: (ResponseDto) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    // Сколько откликов ждут именно тебя — ради этого числа сюда и заходят. Считаем один раз
    // на список, а не на каждую перерисовку.
    val myTurn = remember(responses) { responses.count { it.canAccept } }
    // Пока уходит запрос, список приглушаем: видно, что ответ ещё в пути, и второй раз не жмут.
    val liveness by animateFloatAsState(if (busy) 0.6f else 1f, tween(CanonMotion.QUICK), label = "responsesBusy")

    LazyColumn(
        modifier
            .graphicsLayer { alpha = liveness }
            .padding(horizontal = BargainRowPad),
        verticalArrangement = Arrangement.spacedBy(BargainGap),
        contentPadding = PaddingValues(top = BargainGapTight, bottom = 24.dp),
    ) {
        item(key = "lede") { ResponsesLede(myTurn) }
        // Торг живой: пассажир мог ответить прямо сейчас. Если обновить не вышло, а отклики
        // на экране остались — молчать нельзя, иначе водитель ждёт хода, который уже сделан.
        if (error && responses.isNotEmpty()) {
            item(key = "stale") { AppStaleStrip(onRetry = onRetry) }
        }
        when {
            // Скелетон той же формы, что карточка: список не «прыгает», когда данные придут.
            // Показываем его ТОЛЬКО когда показывать больше нечего — уже загруженные отклики
            // не прячем за скелетоном при каждом обновлении (правило UiKit).
            loading && responses.isEmpty() -> items(3) { i -> Box(Modifier.appearIn(i)) { ResponseSkeletonCard() } }
            error && responses.isEmpty() -> item(key = "error") {
                Box(Modifier.appearIn(0)) {
                    AppErrorState(
                        onRetry = onRetry,
                        title = appText("Отклики не загрузились", "Яуаптар йөкләнмәне"),
                        text = appText(
                            "Проверь интернет и повтори — торг никуда не денется.",
                            "Интернетты тикшереп ҡабатла — һатыулашыу юғалмай.",
                        ),
                    )
                }
            }
            responses.isEmpty() -> item(key = "empty") {
                Box(Modifier.appearIn(0)) {
                    AppEmptyState(
                        title = appText("Ты пока никому не откликнулся", "Һин әле бер кемгә лә яуап бирмәнең"),
                        text = appText(
                            "Открой «Заявки пассажиров» и предложи свою цену — торг начинается с первого хода.",
                            "«Пассажир заявкалары»н асып, үҙ хаҡыңды тәҡдим ит — һатыулашыу беренсе сираттан башлана.",
                        ),
                        icon = Icons.Default.Handshake,
                        actionLabel = appText("Обновить", "Яңыртыу"),
                        onAction = onRetry,
                    )
                }
            }
            else -> {
                // Обновление не прошло, но отклики на экране есть — говорим об этом строкой,
                // а не подменой всего списка карточкой ошибки.
                if (error) item(key = "stale") { ResponsesStaleNotice(onRetry) }
                // Каскад появления ограничен: на длинном списке ждать полсекунды нижнюю карточку незачем.
                itemsIndexed(responses, key = { _, r -> r.id }) { i, r ->
                    DriverResponseCard(r, i.coerceAtMost(6), busy, onAccept, onCounter, onDecline)
                }
            }
        }
    }
}

/** Шапка экрана: зачем он нужен + сколько откликов ждут твоего хода прямо сейчас. */
@Composable
private fun ResponsesLede(myTurn: Int) {
    Column(
        Modifier.appearIn(0),
        verticalArrangement = Arrangement.spacedBy(BargainGapTight),
    ) {
        Text(
            appText(
                "Здесь видно, где пассажир ответил на твою цену. Торгуемся по очереди — можно принять или предложить своё.",
                "Бында пассажир хаҡыңа яуап биргән урындар күренә. Сиратлап һатыулашабыҙ — ҡабул итергә йәки үҙеңдекен тәҡдим итергә була.",
            ),
            color = CanonMutedStrong,
            fontSize = BargainBody,
            lineHeight = BargainBodyLine,
        )
        // Пилюля появляется и исчезает плавно, вместе с высотой шапки — иначе после каждого
        // обновления список дёргался бы вниз-вверх ровно на её высоту.
        AnimatedVisibility(
            visible = myTurn > 0,
            enter = fadeIn(tween(CanonMotion.NORMAL)) + expandVertically(tween(CanonMotion.NORMAL)),
            exit = fadeOut(tween(CanonMotion.QUICK)) + shrinkVertically(tween(CanonMotion.QUICK)),
        ) {
            Surface(color = CanonMint, shape = CircleShape) {
                Row(
                    Modifier.padding(horizontal = BargainGap, vertical = BargainGapTight),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Icon(
                        Icons.Default.Bolt,
                        contentDescription = null,   // текст рядом называет то же самое
                        tint = CanonGreen2,
                        modifier = Modifier.size(BargainIconSmall),
                    )
                    Spacer(Modifier.width(BargainGapHair))
                    AnimatedContent(
                        targetState = myTurn,
                        transitionSpec = { fadeIn(tween(CanonMotion.NORMAL)) togetherWith fadeOut(tween(CanonMotion.QUICK)) },
                        label = "myTurnCount",
                    ) { count ->
                        Text(
                            appText("Твой ход: $count", "Һинең сират: $count"),
                            color = CanonGreen2,
                            fontSize = BargainMeta,
                            lineHeight = BargainMetaLine,
                            fontWeight = FontWeight.Bold,
                        )
                    }
                }
            }
        }
    }
}

/**
 * Обновление не прошло, но старые отклики на экране. Прятать их за карточкой ошибки нельзя:
 * человек потеряет и то, что уже видел. Список остаётся, сверху — честная строка с повтором.
 * Вся строка и есть кнопка: тач-цель 48dp, промахнуться нечем.
 */
@Composable
private fun ResponsesStaleNotice(onRetry: () -> Unit) {
    Surface(
        onClick = onRetry,
        color = CanonWarnBg,
        shape = CanonItemShape,
        modifier = Modifier.fillMaxWidth().heightIn(min = BargainTouch).appearIn(0),
    ) {
        Row(
            Modifier.padding(horizontal = BargainRowPad, vertical = BargainGapTight),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(
                Icons.Default.Refresh,
                // Значок сам несёт действие, подписи рядом у него нет — озвучиваем на двух языках.
                contentDescription = appText("Повторить", "Ҡабатлау"),
                tint = CanonWarn,
                modifier = Modifier.size(BargainIconSmall),
            )
            Spacer(Modifier.width(BargainGapTight))
            Text(
                appText(
                    "Не удалось обновить. Показываем последнее, что пришло. Нажми, чтобы повторить.",
                    "Яңыртып булманы. Һуңғы килгәнде күрһәтәбеҙ. Ҡабатлау өсөн баҫ.",
                ),
                color = CanonWarn,
                fontSize = BargainMeta,
                lineHeight = BargainMetaLine,
                fontWeight = FontWeight.Bold,
            )
        }
    }
}

/**
 * Скелетон повторяет карточку отклика блок в блок: пилюля статуса, цена справа, плашка торга,
 * кнопка. Тогда в момент прихода данных ничего не перескакивает — просто проявляется содержимое.
 */
@Composable
private fun ResponseSkeletonCard() {
    AppCard {
        Column(
            Modifier.padding(BargainCardPad),
            verticalArrangement = Arrangement.spacedBy(BargainGap),
        ) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.Top) {
                Column(
                    Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(BargainGapTight),
                ) {
                    SkeletonBox(widthFraction = 0.55f, height = 20.dp, shape = CircleShape)
                    SkeletonBox(widthFraction = 0.35f, height = 12.dp)
                }
                Spacer(Modifier.width(BargainGap))
                SkeletonBox(modifier = Modifier.width(72.dp), height = 24.dp)
            }
            SkeletonBox(widthFraction = 0.8f, height = 12.dp)
            SkeletonBox(height = 72.dp, shape = CanonItemShape)          // плашка торга
            SkeletonBox(height = 56.dp, shape = RoundedCornerShape(14.dp))   // кнопка действия
        }
    }
}

/**
 * Карточка отклика глазами водителя. Порядок чтения задан жёстко, сверху вниз:
 * что за отклик → по какой цене поедешь → что просил пассажир → как шёл торг → что можно сделать.
 *
 * @param index номер в списке, только для каскада появления
 */
@Composable
private fun DriverResponseCard(
    r: ResponseDto,
    index: Int,
    busy: Boolean,
    onAccept: (ResponseDto) -> Unit,
    onCounter: (ResponseDto) -> Unit,
    onDecline: (ResponseDto) -> Unit,
) {
    AppCard(modifier = Modifier.appearIn(index)) {
        Column(
            Modifier.padding(BargainCardPad),
            verticalArrangement = Arrangement.spacedBy(BargainGap),
        ) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.Top) {
                Column(
                    Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(BargainGapTight),
                ) {
                    DealPill(r)
                    // Своё первое предложение водитель забывает первым — напоминаем тихой строкой.
                    if (r.haggled && r.price > 0) {
                        Text(
                            appText("Ты предлагал ${r.price} ₽", "Һин ${r.price} һ тәҡдим иткәйнең"),
                            color = CanonMuted,
                            fontSize = BargainMeta,
                            lineHeight = BargainMetaLine,
                        )
                    }
                }
                if (r.onTable > 0) {
                    Spacer(Modifier.width(BargainGap))
                    Column(
                        horizontalAlignment = Alignment.End,
                        verticalArrangement = Arrangement.spacedBy(BargainGapHair),
                    ) {
                        // Подпись честная в каждом состоянии: «на столе» только пока торг живой,
                        // иначе это цена поездки или последняя названная — врать над цифрой нельзя.
                        Text(
                            when (r.status) {
                                "accepted" -> appText("Цена поездки", "Сәфәр хаҡы")
                                "declined" -> appText("Последняя цена", "Һуңғы хаҡ")
                                // Заявка закрылась по времени — цена уже ни к чему не ведёт.
                                "expired" -> appText("Последняя цена", "Һуңғы хаҡ")
                                else -> appText("Сейчас на столе", "Хәҙер өҫтәлдә")
                            },
                            color = CanonMuted,
                            fontSize = BargainMeta,
                            lineHeight = BargainMetaLine,
                            textAlign = TextAlign.End,
                        )
                        // Цена — главное число карточки, и меняется она НЕ подстановкой: старая
                        // уходит вверх, новая приходит снизу. Иначе человек не замечает, что
                        // пассажир сходил, и жмёт «согласиться» на цену, которой уже нет.
                        AnimatedContent(
                            targetState = r.onTable,
                            transitionSpec = {
                                (fadeIn(tween(CanonMotion.NORMAL)) + slideInVertically(tween(CanonMotion.NORMAL)) { it / 2 }) togetherWith
                                    (fadeOut(tween(CanonMotion.QUICK)) + slideOutVertically(tween(CanonMotion.QUICK)) { -it / 2 })
                            },
                            label = "onTablePrice",
                        ) { price ->
                            Text(
                                "$price ₽",
                                color = CanonGreen2,
                                fontWeight = FontWeight.Bold,
                                fontSize = BargainPrice,
                                lineHeight = BargainPriceLine,
                                letterSpacing = (-0.2f).sp,
                                maxLines = 1,
                            )
                        }
                    }
                }
            }
            BoundResponseRouteNote(r)
            if (r.comment.isNotBlank()) {
                Text(r.comment, color = CanonText, fontSize = BargainBody, lineHeight = BargainBodyLine)
            }
            // Ход торга — на утопленной подложке: это «квитанция» разговора, а не сам разговор.
            Surface(color = CanonBg, shape = CanonItemShape, modifier = Modifier.fillMaxWidth()) {
                Box(Modifier.padding(BargainRowPad)) { BargainSummary(r) }
            }
            if (r.status == "accepted" && r.acceptedBookingId != null) {
                AppButton(appText("Открыть бронь", "Бронде асыу"), { onAccept(r) }, enabled = !busy,
                    style = AppButtonStyle.Secondary)
            }
            BargainActions(r, busy, onAccept, onCounter, onDecline)
        }
    }
}

/**
 * Состояние сделки одной пилюлей — чтобы карточка читалась за полсекунды.
 * Цвета меняются плавно: «идёт торг» → «договорились» не должно быть перескоком.
 */
@Composable
private fun DealPill(r: ResponseDto) {
    val agreed = r.status == "accepted"
    val failed = r.status == "declined" || r.status == "expired"
    val bg by animateColorAsState(
        when {
            agreed -> CanonMint
            failed -> CanonDangerBg
            r.haggled -> CanonWarnBg
            else -> CanonBg
        },
        tween(CanonMotion.SLOW),
        label = "dealPillBg",
    )
    val fg by animateColorAsState(
        when {
            agreed -> CanonGreen2
            failed -> CanonRed
            r.haggled -> CanonWarn
            else -> CanonMutedStrong
        },
        tween(CanonMotion.SLOW),
        label = "dealPillFg",
    )
    val icon: ImageVector = when {
        agreed -> Icons.Default.CheckCircle
        failed -> Icons.Default.Cancel
        r.haggled -> Icons.Default.SwapHoriz
        else -> Icons.Default.Handshake
    }
    val label = when {
        agreed -> appText("Договорились", "Килештек")
        failed -> appText("Не договорились", "Килешмәнек")
        r.travelerWaitingForOwner -> appText("Ждём владельца заявки", "Ғариза хужаһын көтәбеҙ")
        r.haggled -> appText("Идёт торг", "Һатыулашыу бара")
        else -> appText("Твой отклик", "Һинең яуабың")
    }
    Surface(
        color = bg,
        shape = CircleShape,
        // Спокойное состояние почти сливается с карточкой — держим его волоском рамки.
        border = if (agreed || failed || r.haggled) null else BorderStroke(1.dp, CanonBorder),
    ) {
        Row(
            Modifier.padding(horizontal = BargainGap, vertical = BargainGapTight),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(
                icon,
                contentDescription = null,   // подпись пилюли говорит ровно то же
                tint = fg,
                modifier = Modifier.size(BargainIconSmall),
            )
            Spacer(Modifier.width(BargainGapHair))
            AnimatedContent(
                targetState = label,
                transitionSpec = { fadeIn(tween(CanonMotion.NORMAL)) togetherWith fadeOut(tween(CanonMotion.QUICK)) },
                label = "dealPillLabel",
            ) { text ->
                Text(
                    text,
                    color = fg,
                    fontSize = BargainMeta,
                    lineHeight = BargainMetaLine,
                    fontWeight = FontWeight.Bold,
                )
            }
        }
    }
}

/** Согласие, встречная цена и отказ с доступной областью нажатия. */
@Composable
private fun BargainActions(
    r: ResponseDto,
    busy: Boolean,
    onAccept: (ResponseDto) -> Unit,
    onCounter: (ResponseDto) -> Unit,
    onDecline: (ResponseDto) -> Unit,
) {
    if (r.status != "offered") return
    Column(verticalArrangement = Arrangement.spacedBy(BargainGapTight)) {
        if (r.canAccept) {
            val amount = fmtRub(r.onTable).replace(' ', '\u00A0')
            AppButton(
                text = appText("Согласиться на $amount ₽", "$amount һ менән килешеү"),
                onClick = { onAccept(r) },
                style = AppButtonStyle.Accent,
                icon = Icons.Default.Handshake,
                enabled = !busy,
            )
        }
        if (r.canCounter) {
            AppButton(
                text = appText("Своя цена", "Үҙ хаҡым"),
                onClick = { onCounter(r) },
                style = AppButtonStyle.Secondary,
                enabled = !busy,
            )
        }
        TextButton(
            onClick = { onDecline(r) },
            enabled = !busy,
            modifier = Modifier.fillMaxWidth().heightIn(min = BargainTouch),
        ) {
            Text(
                appText("Отказаться от торга", "Һатыулашыуҙан баш тартыу"),
                color = CanonMutedStrong,
                fontSize = BargainBody,
                lineHeight = BargainBodyLine,
            )
        }
    }
}
