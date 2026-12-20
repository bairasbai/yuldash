package com.yuldash.app

// ============================ Админ: заявки курьеров (C1) ============================
// По паттерну AdminTaxiScreen: умная обёртка держит стейт+сеть, LazyColumn рисует все состояния.
// Заявки курьеров: имя, телефон, транспорт, «кто пригласил», селфи с документом (Coil+Bearer),
// Одобрить / Отклонить (с причиной). Pending — сверху. Бэкенд: GET /admin/courier-applications,
// POST /admin/courier-applications/{id}/approve, POST .../{id}/reject {reason}.

import android.widget.Toast
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.LocalShipping
import androidx.compose.material.icons.filled.TwoWheeler
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImagePainter
import coil.request.CachePolicy
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.CourierApplicationDto
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

@Composable
internal fun AdminCourierScreen(onBack: () -> Unit) {
    // Селфи курьера — паспортные данные постороннего человека (волна 30).
    SecureWindow()
    val generation by ApiClient.sessionChanges.collectAsState()
    key(generation) { AdminCourierForSession(generation, onBack) }
}

@Composable
private fun AdminCourierForSession(generation: Long, onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    val token = ApiClient.currentToken().orEmpty()

    var filter by remember { mutableStateOf("pending") }
    var apps by remember { mutableStateOf<List<CourierApplicationDto>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    var refreshing by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var readNumber by remember { mutableIntStateOf(0) }
    var documentEpoch by remember { mutableIntStateOf(0) }

    var rejectingId by remember { mutableStateOf<Int?>(null) }
    var rejectReason by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }

    val approvedMsg = appText("Курьер одобрен", "Курьер раҫланды")
    val rejectedMsg = appText("Заявка отклонена", "Заявка кире ҡағылды")
    val actionErrMsg = appText("Не получилось. Проверь сеть и повтори.", "Булманы. Селтәрҙе тикшереп ҡабатла.")
    val loadErr = appText("Не удалось загрузить. Проверь интернет.", "Йөкләп булманы. Интернетты тикшер.")

    fun reload(pull: Boolean = false) {
        ApiClient.runIfCurrentSession(generation) {
            if (!scope.isActive) return@runIfCurrentSession
            val request = ++readNumber
            documentEpoch += 1
            loading = !pull
            refreshing = pull
            error = null
            scope.launch(start = CoroutineStart.UNDISPATCHED) {
                val result = ApiClient.adminListCourierApps()
                currentCoroutineContext().ensureActive()
                ApiClient.runIfCurrentSession(generation) {
                    if (request == readNumber) {
                        result.onSuccess { apps = it }
                            .onFailure { error = (it as? com.yuldash.app.data.ApiException)?.message ?: loadErr }
                        loading = false
                        refreshing = false
                    }
                }
            }
        }
    }

    fun selectFilter(next: String) {
        if (filter != next) {
            documentEpoch += 1
            filter = next
        }
    }

    fun tableReady() = !loading && !refreshing && error == null

    fun currentRow(a: CourierApplicationDto, epoch: Int): Boolean =
        epoch == documentEpoch && scope.isActive && ApiClient.isCurrentSession(generation) &&
            (filter == "all" || a.status == filter) &&
            apps.any { it.id == a.id && it.selfieUrl == a.selfieUrl && it.status == a.status }

    fun moderate(allowed: () -> Boolean, request: suspend () -> Result<Unit>, onSuccess: () -> Unit) {
        ApiClient.runIfCurrentSession(generation) {
            if (busy || !allowed()) return@runIfCurrentSession
            busy = true
            scope.launch(start = CoroutineStart.UNDISPATCHED) {
                try {
                    val result = request()
                    currentCoroutineContext().ensureActive()
                    ApiClient.runIfCurrentSession(generation) {
                        result.onSuccess { onSuccess(); reload() }
                            .onFailure { Toast.makeText(ctx, actionErrMsg, Toast.LENGTH_SHORT).show() }
                    }
                } finally {
                    busy = false
                }
            }
        }
    }

    LaunchedEffect(Unit) { reload() }

    // pending — сверху, затем по дате (свежие выше); клиентский фильтр по статусу.
    // remember(apps, filter): без него фильтр и сортировка всего списка пересчитывались
    // на КАЖДОЙ перерисовке — то есть десятки раз в секунду при прокрутке. Список заявок
    // до 200 штук, так что это заметная работа впустую.
    val visible = remember(apps, filter) {
        apps
            .filter { filter == "all" || it.status == filter }
            .sortedWith(
                compareByDescending<CourierApplicationDto> { it.status == "pending" }
                    .thenByDescending { it.createdAt },
            )
    }

    // Какое состояние сейчас на экране. Отдельным значением — чтобы скелетон, ошибка, «пусто»
    // и список сменяли друг друга плавно, а не подменялись кадром.
    val phase = when {
        loading && apps.isEmpty() -> "load"
        error != null && apps.isEmpty() -> "err"
        visible.isEmpty() -> "empty"
        else -> "ok"
    }

    Scaffold(containerColor = CanonBg, topBar = { ScreenTopBar(appText("Курьеры", "Курьерҙар"), onBack) }) { padding ->
        AppPullRefresh(
            refreshing = refreshing,
            onRefresh = { if (!refreshing) reload(pull = true) },
            modifier = Modifier.padding(padding),
        ) {
            LazyColumn(
                Modifier.padding(horizontal = 16.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
                contentPadding = PaddingValues(vertical = 16.dp),
            ) {
                item {
                    Text(
                        appText(
                            "Заявки «Стать курьером»: сверь селфи с документом, транспорт и кто пригласил, потом одобри или отклони с причиной.",
                            "«Курьер булыу» заявкалары: документ менән селфины, транспортты һәм кем саҡырғанын тикшер, аҙаҡ раҫла йәки сәбәп менән кире ҡаҡ.",
                        ),
                        color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp,
                    )
                }
                item {
                    Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        CourierFilterChip(appText("На проверке", "Тикшереүҙә"), filter == "pending") { selectFilter("pending") }
                        CourierFilterChip(appText("Одобрены", "Раҫланған"), filter == "approved") { selectFilter("approved") }
                        CourierFilterChip(appText("Отклонены", "Кире ҡағылған"), filter == "rejected") { selectFilter("rejected") }
                        CourierFilterChip(appText("Все", "Барыһы"), filter == "all") { selectFilter("all") }
                    }
                }
                // Заявки не обновились, прежние остались: свежая заявка курьера не появилась,
                // а экран сделал вид, что всё разобрано.
                if (error != null && apps.isNotEmpty()) {
                    item(key = "stale") { AppStaleStrip(onRetry = { reload() }) }
                }
                item(key = "state") {
                    AnimatedContent(
                        targetState = phase,
                        transitionSpec = { fadeIn(tween(CanonMotion.QUICK)) togetherWith fadeOut(tween(CanonMotion.QUICK)) },
                        label = "admin-courier-state",
                    ) { p ->
                        when (p) {
                            "load" -> Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                                SkeletonCard(lines = 4)
                                SkeletonCard(lines = 4)
                            }
                            "err" -> ListedError(error ?: "") { reload() }
                            "empty" -> ListedEmpty(
                                appText("Заявок нет", "Заявка юҡ"),
                                appText("Здесь появятся соседи, которые хотят возить посылки.", "Бында бандероль илтергә теләгән күршеләр күренер."),
                            )
                            // Сам список — lazy-элементами ниже: их нельзя держать внутри AnimatedContent,
                            // иначе прокрутка перестанет быть ленивой.
                            else -> Spacer(Modifier.height(0.dp))
                        }
                    }
                }
                if (phase == "ok") {
                    items(visible.size, key = { "capp-" + visible[it].id }) { i ->
                        val a = visible[i]
                        val epoch = documentEpoch
                        val docUrl = courierOwnDocumentUrl(a.selfieUrl)
                        var proof by remember(epoch, a.id, a.selfieUrl, token) { mutableStateOf(CourierPhotoAttempt()) }
                        val attempt = proof
                        val photoCurrent = {
                            proof === attempt && attempt.active && tableReady() && currentRow(a, epoch) &&
                                token.isNotBlank() && ApiClient.currentToken() == token &&
                                docUrl != null && courierOwnDocumentUrl(a.selfieUrl) == docUrl
                        }
                        val noName = appText("Без имени", "Исемһеҙ")
                        Box(Modifier.appearIn(i.coerceAtMost(6))) {
                            Surface(color = CanonSurface, shape = CanonItemShape, border = BorderStroke(1.dp, CanonBorder)) {
                                Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Row(verticalAlignment = Alignment.CenterVertically) {
                                        Text(a.name.ifBlank { noName }, color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp, modifier = Modifier.weight(1f))
                                        CourierStatusBadge(a.status)
                                    }
                                    if (a.phone.isNotBlank()) Text(a.phone, color = CanonMuted, fontSize = 14.sp)
                                    Row(verticalAlignment = Alignment.CenterVertically) {
                                        Icon(
                                            if (a.transport == "cargo") Icons.Default.LocalShipping else Icons.Default.TwoWheeler,
                                            // BA-draft
                                            contentDescription = if (a.transport == "cargo")
                                                appText("Грузовой транспорт", "Йөк транспорты")
                                            else appText("Мопед или мотоцикл", "Мопед йәки мотоцикл"),
                                            tint = CanonGreen2, modifier = Modifier.size(18.dp),
                                        )
                                        Spacer(Modifier.width(8.dp))
                                        Text(appText("Транспорт: ", "Транспорт: ") + courierTransportLabel(a.transport), color = CanonText, fontSize = 14.sp)
                                    }
                                    a.invitedBy?.takeIf { it.isNotBlank() }?.let {
                                        Text(appText("Пригласил: ", "Саҡырҙы: ") + it, color = CanonGreen2, fontSize = 14.sp, fontWeight = FontWeight.SemiBold)
                                    }
                                    if (a.selfieUrl.isNotBlank()) {
                                        Text(appText("Селфи с документом (сверь лицо)", "Документ менән селфи (йөҙҙө сағыштыр)"), color = CanonMuted, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                                    }
                                    if (tableReady() && docUrl != null && token.isNotBlank()) {
                                        key(attempt) {
                                            CourierDocImage(docUrl, token, attempt, photoCurrent, onRetry = {
                                                if (photoCurrent()) {
                                                    attempt.invalidate()
                                                    proof = CourierPhotoAttempt()
                                                }
                                            })
                                        }
                                    } else if (tableReady() && a.status == "pending") {
                                        Text(
                                            if (a.selfieUrl.isBlank()) appText("Нет файла", "Файл юҡ")
                                            else appText("Не удалось загрузить файл", "Файлды йөкләп булманы"),
                                            color = CanonMuted, fontSize = 14.sp,
                                        )
                                    }
                                    if (a.status == "rejected" && a.rejectReason.isNotBlank()) {
                                        Text(appText("Причина: ", "Сәбәбе: ") + a.rejectReason, color = CanonRed, fontSize = 14.sp, lineHeight = 20.sp)
                                    }
                                    if (a.status == "pending") {
                                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                            Button(
                                                onClick = {
                                                    moderate(
                                                        allowed = { photoCurrent() && attempt.ready },
                                                        request = { ApiClient.adminApproveCourier(a.id) },
                                                        onSuccess = { Toast.makeText(ctx, approvedMsg, Toast.LENGTH_SHORT).show() },
                                                    )
                                                },
                                                enabled = !busy && attempt.ready && token.isNotBlank() && photoCurrent(),
                                                modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                                                shape = RoundedCornerShape(14.dp),
                                                colors = ButtonDefaults.buttonColors(containerColor = CanonGreen2),
                                            ) { Text(appText("Одобрить", "Раҫлау"), fontWeight = FontWeight.Bold) }
                                            OutlinedButton(
                                                onClick = {
                                                    if (rejectingId == a.id) { rejectingId = null } else { rejectingId = a.id; rejectReason = "" }
                                                },
                                                enabled = !busy,
                                                modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                                                shape = RoundedCornerShape(14.dp),
                                            ) { Text(appText("Отклонить", "Кире ҡағыу"), color = CanonRed, fontWeight = FontWeight.Bold) }
                                        }
                                        AnimatedVisibility(visible = rejectingId == a.id) {
                                            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                                OutlinedTextField(
                                                    value = rejectReason,
                                                    onValueChange = { rejectReason = it.take(300) },
                                                    label = { Text(appText("Почему отклоняешь (увидит курьер)", "Ниңә кире ҡағаһың (курьер күрер)")) },
                                                    modifier = Modifier.fillMaxWidth(),
                                                    shape = RoundedCornerShape(14.dp),
                                                )
                                                Button(
                                                    onClick = {
                                                        val reason = rejectReason.trim()
                                                        moderate(
                                                            allowed = { currentRow(a, epoch) && rejectingId == a.id && reason.isNotBlank() },
                                                            request = { ApiClient.adminRejectCourier(a.id, reason) },
                                                            onSuccess = {
                                                                Toast.makeText(ctx, rejectedMsg, Toast.LENGTH_SHORT).show()
                                                                rejectingId = null
                                                            },
                                                        )
                                                    },
                                                    enabled = rejectReason.isNotBlank() && !busy,
                                                    modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                                                    shape = RoundedCornerShape(14.dp),
                                                    colors = ButtonDefaults.buttonColors(containerColor = CanonRed),
                                                ) { Text(appText("Отклонить с причиной", "Сәбәп менән кире ҡағыу"), fontWeight = FontWeight.Bold) }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

/** Чип фильтра статуса заявок курьеров (тач-цель ≥48dp).
 *  Админ щёлкает фильтрами часто — цвета переезжают, а не подменяются кадром (как на экранах курьера). */
@Composable
private fun CourierFilterChip(label: String, active: Boolean, onClick: () -> Unit) {
    val bg by animateColorAsState(if (active) CanonMint else CanonSurface, tween(CanonMotion.QUICK), label = "acf-bg")
    val line by animateColorAsState(if (active) CanonGreen2 else CanonBorder, tween(CanonMotion.QUICK), label = "acf-line")
    val ink by animateColorAsState(if (active) CanonGreen2 else CanonMuted, tween(CanonMotion.QUICK), label = "acf-ink")
    Surface(
        onClick = onClick,
        color = bg,
        shape = RoundedCornerShape(14.dp),
        border = BorderStroke(1.dp, line),
        modifier = Modifier
            .height(48.dp)
            .semantics(mergeDescendants = true) {
                role = Role.RadioButton
                selected = active
            },
    ) {
        Box(Modifier.padding(horizontal = 16.dp), contentAlignment = Alignment.Center) {
            Text(label, color = ink, fontWeight = FontWeight.Bold, fontSize = 14.sp)
        }
    }
}

/** Бейдж статуса заявки курьера. */
@Composable
private fun CourierStatusBadge(status: String) {
    val (label, fg, bg) = when (status) {
        "approved" -> Triple(appText("Одобрен", "Раҫланған"), CanonGreen2, CanonMint)
        "rejected" -> Triple(appText("Отклонён", "Кире ҡағылған"), CanonRed, CanonDangerBg)
        else -> Triple(appText("На проверке", "Тикшереүҙә"), CanonWarn, CanonWarnBg)
    }
    Surface(color = bg, shape = RoundedCornerShape(8.dp)) {
        Text(label, color = fg, fontWeight = FontWeight.Bold, fontSize = 12.sp, modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp))
    }
}

private fun courierOwnDocumentUrl(url: String): String? {
    val model = ownImageModel(url) ?: return null
    return if (model.startsWith("/")) ownImageModel(ApiClient.apiBase().trimEnd('/') + model) else model
}

private enum class CourierPhotoPhase { Loading, Ready, Failed }

private class CourierPhotoAttempt {
    var active by mutableStateOf(true)
        private set
    var phase by mutableStateOf(CourierPhotoPhase.Loading)
    val ready get() = active && phase == CourierPhotoPhase.Ready

    fun invalidate() {
        active = false
        phase = CourierPhotoPhase.Loading
    }
}

/** Приватный запрос не сохраняет документ в общем кэше картинок. */
@Composable
private fun CourierDocImage(
    url: String,
    token: String,
    attempt: CourierPhotoAttempt,
    isCurrent: () -> Boolean,
    onRetry: () -> Unit,
) {
    val ctx = LocalContext.current
    val request = remember(ctx, url, token, attempt) {
        authedImageRequest(ctx, url, token).newBuilder()
            .memoryCachePolicy(CachePolicy.DISABLED)
            .diskCachePolicy(CachePolicy.DISABLED)
            .build()
    }

    DisposableEffect(attempt) {
        onDispose { attempt.invalidate() }
    }
    coil.compose.AsyncImage(
        model = request,
        contentDescription = appText("Фото документа курьера", "Курьер документы фотоһы"),
        modifier = Modifier.fillMaxWidth().height(200.dp).clip(RoundedCornerShape(14.dp)).background(CanonSurface),
        contentScale = ContentScale.Crop,
        onState = { state ->
            if (isCurrent()) {
                attempt.phase = when (state) {
                    is AsyncImagePainter.State.Success ->
                        if (state.result.request.data == url) CourierPhotoPhase.Ready else CourierPhotoPhase.Failed
                    is AsyncImagePainter.State.Error -> CourierPhotoPhase.Failed
                    else -> CourierPhotoPhase.Loading
                }
            }
        },
    )
    if (attempt.phase == CourierPhotoPhase.Failed) {
        Text(
            appText("Не удалось загрузить файл", "Файлды йөкләп булманы"),
            color = CanonMuted, fontSize = 14.sp,
        )
        OutlinedButton(onClick = onRetry, modifier = Modifier.heightIn(min = 48.dp)) {
            Text(appText("Повторить загрузку файла", "Файлды ҡабат йөкләргә"))
        }
    }
}
