package com.yuldash.app

// ═══════════════════ M1: Админ — модерация бизнесов-партнёров (купоны) ═══════════════════
// По паттерну AdminWaitlistScreen: умная обёртка держит стейт+сеть, LazyColumn рисует все состояния.
// Заявки со статусом pending — сверху. Карточка бизнеса + «Одобрить» / «Отклонить с причиной».

import android.widget.Toast
import androidx.compose.foundation.BorderStroke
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
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Phone
import androidx.compose.material.icons.filled.Place
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.yuldash.app.data.AdminPartnerDto
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import kotlinx.coroutines.launch

@Composable
internal fun AdminPartnersScreen(onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    val owner = ApiClient.sessionChanges.collectAsState().value
    var list by remember(owner) { mutableStateOf<List<AdminPartnerDto>>(emptyList()) }
    var loading by remember(owner) { mutableStateOf(true) }
    var error by remember(owner) { mutableStateOf<String?>(null) }
    var loadId by remember(owner) { mutableIntStateOf(0) }
    var busyId by remember(owner) { mutableIntStateOf(0) }
    var rejectTarget by remember(owner) { mutableStateOf<AdminPartnerDto?>(null) }

    val loadErr = appText("Не удалось загрузить. Проверь интернет.", "Йөкләп булманы. Интернетты тикшер.")
    val actionErr = appText("Не получилось. Проверь сеть и повтори.", "Булманы. Селтәрҙе тикшереп ҡабатла.")
    val approvedMsg = appText("Бизнес одобрен", "Бизнес раҫланды")
    val rejectedMsg = appText("Бизнес отклонён", "Бизнес кире ҡағылды")

    fun reload() {
        val session = owner
        val request = ++loadId
        loading = true; error = null
        scope.launch {
            ApiClient.getAdminPartners(session)
                .onSuccess { fresh ->
                    if (request != loadId || !ApiClient.isCurrentSession(session)) return@onSuccess
                    // pending — сверху, затем по дате (свежие выше)
                    list = fresh.sortedWith(compareByDescending<AdminPartnerDto> { it.status == "pending" }.thenByDescending { it.createdAt })
                }
                .onFailure {
                    if (request == loadId && ApiClient.sessionChanges.value == session) error = (it as? ApiException)?.message ?: loadErr
                }
            if (request == loadId && ApiClient.sessionChanges.value == session) loading = false
        }
    }
    LaunchedEffect(owner) { reload() }

    fun showActionError(error: Throwable) {
        val api = error as? ApiException
        Toast.makeText(ctx, api?.message ?: actionErr, Toast.LENGTH_SHORT).show()
        if (api?.status == 409) reload()
    }

    val pendingCount = list.count { it.status == "pending" }

    Scaffold(containerColor = CanonBg, topBar = { ScreenTopBar(appText("Бизнесы-партнёры", "Партнёр-бизнестар"), onBack) }) { padding ->
        // Обновление жестом: очередь пополняют пользователи, а не админ. Раньше проверить
        // «не пришло ли новое» можно было только выйдя с экрана и зайдя обратно.
        AppPullRefresh(
            refreshing = loading && list.isNotEmpty(),
            onRefresh = { reload() },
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
                        "Проверь заведения, которые хотят размещать купоны. Одобри — бизнес сможет публиковать скидки.",
                        "Купон ҡуйырға теләгән урындарҙы тикшер. Раҫла — бизнес ташлама баҫтыра алыр.",
                    ),
                    color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp,
                )
            }
            if (pendingCount > 0) {
                item {
                    Surface(color = CanonWarnBg, shape = RoundedCornerShape(14.dp)) {
                        Text(
                            appText("Ждут проверки: $pendingCount", "Тикшереүҙе көтә: $pendingCount"),
                            color = CanonWarn, fontWeight = FontWeight.Bold, fontSize = 14.sp,
                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                        )
                    }
                }
            }
            // Список заявок не обновился, прежние остались: новая заявка партнёра не появилась,
            // а экран об этом промолчал.
            if (error != null && list.isNotEmpty()) {
                item(key = "stale") { AppStaleStrip(onRetry = { reload() }) }
            }
            when {
                loading && list.isEmpty() -> {
                    item { SkeletonCard(lines = 3) }
                    item { SkeletonCard(lines = 3) }
                }
                error != null && list.isEmpty() -> item { ListedError(error ?: "") { reload() } }
                list.isEmpty() -> item {
                    ListedEmpty(
                        appText("Пока нет заявок", "Әлегә заявкалар юҡ"),
                        appText("Здесь появятся заведения, которые хотят стать партнёрами.", "Бында партнёр булырға теләгән урындар күренер."),
                    )
                }
                else -> items(list.size, key = { "ap-" + list[it].id }) { i ->
                    val card = list[i]
                    Box(Modifier.appearIn(i.coerceAtMost(6))) {
                        AdminPartnerCard(
                            p = card,
                            busy = loading || busyId != 0,
                            onApprove = {
                                val version = card.reviewVersion ?: return@AdminPartnerCard
                                if (loading || busyId != 0 || !ApiClient.isCurrentSession(owner)) return@AdminPartnerCard
                                val session = owner
                                busyId = card.id
                                scope.launch {
                                    val result = ApiClient.approvePartner(card.id, version, session)
                                    if (!ApiClient.isCurrentSession(session)) return@launch
                                    result.onSuccess { Toast.makeText(ctx, approvedMsg, Toast.LENGTH_SHORT).show(); reload() }
                                        .onFailure(::showActionError)
                                    busyId = 0
                                }
                            },
                            onReject = { if (!loading && busyId == 0 && ApiClient.isCurrentSession(owner)) rejectTarget = card },
                        )
                    }
                }
            }
        }
        }
    }

    // Диалог отклонения с причиной
    rejectTarget?.let { target ->
        var reason by remember(target.id, target.reviewVersion) { mutableStateOf("") }
        val defaultReason = appText("Не прошло модерацию", "Модерацияны үтмәне")
        AlertDialog(
            onDismissRequest = { rejectTarget = null },
            containerColor = CanonSurface,
            title = { Text(appText("Отклонить бизнес", "Бизнесты кире ҡағыу"), color = CanonText, fontWeight = FontWeight.Bold) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(appText("Напиши причину — заведение увидит её и сможет исправить.", "Сәбәпте яҙ — урын уны күрер һәм төҙәтә алыр."), color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp)
                    OutlinedTextField(
                        value = reason, onValueChange = { reason = it },
                        modifier = Modifier.fillMaxWidth(),
                        label = { Text(appText("Причина отказа", "Кире ҡағыу сәбәбе")) },
                        shape = RoundedCornerShape(14.dp),
                        minLines = 2,
                    )
                }
            },
            confirmButton = {
                TextButton(
                    enabled = target.reviewVersion != null && !loading && busyId == 0,
                    onClick = {
                        val version = target.reviewVersion ?: return@TextButton
                        if (loading || busyId != 0 || !ApiClient.isCurrentSession(owner)) return@TextButton
                        val r = reason.trim().ifBlank { defaultReason }
                        val session = owner
                        busyId = target.id
                        scope.launch {
                            val result = ApiClient.rejectPartner(target.id, r, version, session)
                            if (!ApiClient.isCurrentSession(session)) return@launch
                            result.onSuccess { Toast.makeText(ctx, rejectedMsg, Toast.LENGTH_SHORT).show(); reload() }
                                .onFailure(::showActionError)
                            busyId = 0
                        }
                        rejectTarget = null
                    },
                ) { Text(appText("Отклонить", "Кире ҡағыу"), color = CanonRed, fontWeight = FontWeight.Bold) }
            },
            dismissButton = {
                TextButton(onClick = { rejectTarget = null }) { Text(appText("Отмена", "Баш тартыу"), color = CanonMuted) }
            },
        )
    }
}

@Composable
private fun AdminPartnerCard(p: AdminPartnerDto, busy: Boolean, onApprove: () -> Unit, onReject: () -> Unit) {
    Surface(color = CanonSurface, shape = CanonItemShape, border = BorderStroke(1.dp, CanonBorder)) {
        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Surface(color = CanonMint, shape = RoundedCornerShape(14.dp)) {
                    Icon(couponCategoryIcon(p.category), contentDescription = null, tint = CanonGreen2, modifier = Modifier.padding(8.dp).size(22.dp))
                }
                Spacer(Modifier.width(12.dp))
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(p.name, color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp)
                    Text(couponCategoryLabel(p.category) + (if (p.city.isNotBlank()) "  ·  ${p.city}" else ""), color = CanonMuted, fontSize = 14.sp)
                }
                AdminPartnerStatusChip(p.status)
            }
            if (p.address.isNotBlank()) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Default.Place, contentDescription = null, tint = CanonMuted, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(4.dp))
                    Text(p.address, color = CanonText, fontSize = 14.sp)
                }
            }
            if (p.phone.isNotBlank()) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Default.Phone, contentDescription = null, tint = CanonMuted, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(4.dp))
                    Text(p.phone, color = CanonText, fontSize = 14.sp)
                }
            }
            if (p.description.isNotBlank()) {
                Text(p.description, color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp)
            }
            if (p.status == "rejected" && p.rejectReason.isNotBlank()) {
                Surface(color = CanonDangerBg, shape = RoundedCornerShape(14.dp)) {
                    Text(appText("Отклонён: ", "Кире ҡағылды: ") + p.rejectReason, color = CanonRed, fontSize = 14.sp, modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp))
                }
            }
            // Действия — только для тех, кого ещё можно модерировать
            val canAct = p.status == "pending" || p.status == "rejected"
            if (canAct && p.reviewVersion == null) {
                Text(appText("Заявка изменилась. Обнови список.", "Ғариза үҙгәрҙе. Исемлекте яңырт."), color = CanonMuted)
            }
            if (canAct && p.reviewVersion != null) {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (p.status == "pending") {
                        Button(
                            onClick = onApprove, enabled = !busy,
                            modifier = Modifier.weight(1f).heightIn(min = 46.dp),
                            shape = RoundedCornerShape(14.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = CanonGreen2),
                        ) { Text(appText("Одобрить", "Раҫлау"), fontWeight = FontWeight.Bold, fontSize = 14.sp) }
                    }
                    OutlinedButton(
                        onClick = onReject, enabled = !busy,
                        modifier = Modifier.weight(1f).heightIn(min = 46.dp),
                        shape = RoundedCornerShape(14.dp),
                    ) { Text(appText("Отклонить", "Кире ҡағыу"), color = CanonRed, fontWeight = FontWeight.Bold, fontSize = 14.sp) }
                }
            }
        }
    }
}

@Composable
private fun AdminPartnerStatusChip(status: String) {
    val (bg, fg, ru, ba) = when (status) {
        "active" -> PStatus(CanonMint, CanonGreen2, "Активен", "Актив")
        "rejected" -> PStatus(CanonDangerBg, CanonRed, "Отклонён", "Кире ҡағылған")
        "paused" -> PStatus(CanonWarnBg, CanonWarn, "Пауза", "Пауза")
        "archived" -> PStatus(CanonWarnBg, CanonMuted, "Архив", "Архив")
        else -> PStatus(CanonWarnBg, CanonWarn, "На проверке", "Тикшереүҙә")
    }
    Surface(color = bg, shape = RoundedCornerShape(8.dp)) {
        Text(appText(ru, ba), color = fg, fontWeight = FontWeight.Bold, fontSize = 12.sp, modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp))
    }
}

private data class PStatus(val bg: androidx.compose.ui.graphics.Color, val fg: androidx.compose.ui.graphics.Color, val ru: String, val ba: String)
