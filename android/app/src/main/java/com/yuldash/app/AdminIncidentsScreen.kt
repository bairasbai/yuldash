package com.yuldash.app

import android.content.Intent
import android.net.Uri
import androidx.compose.animation.AnimatedContent
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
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
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Call
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Handshake
import androidx.compose.material.icons.filled.Image
import androidx.compose.material.icons.filled.Report
import androidx.compose.material.icons.filled.Schedule
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material3.Icon
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.DetourDutyQueue
import com.yuldash.app.data.DetourDutyUpdate
import com.yuldash.app.data.IncidentDto
import kotlinx.coroutines.isActive

private val adminIncidentTabs = listOf("under_review", "awaiting_response", "appealed", "resolved")
private data class DutyTarget(val update: DetourDutyUpdate, val action: DetourDutyAction)

@Composable
private fun adminTabLabel(key: String): String = when (key) {
    "under_review" -> appText("На разборе", "Ҡарала")
    "awaiting_response" -> appText("Ждут ответа", "Яуап көтә")
    "appealed" -> appText("Апелляции", "Ялыуҙар")
    else -> appText("Решённые", "Хәл ителгән")
}

private fun adminTabIcon(key: String): ImageVector = when (key) {
    "under_review" -> Icons.Default.Shield
    "awaiting_response" -> Icons.Default.Schedule
    "appealed" -> Icons.Default.Report
    else -> Icons.Default.CheckCircle
}

@Composable
private fun adminTabHint(key: String): String = when (key) {
    "under_review" -> appText("Обе версии есть — решение за тобой.", "Ике версия ла бар — ҡарар һиндә.")
    "awaiting_response" -> appText("Ждём объяснения второй стороны.", "Икенсе яҡтың аңлатмаһын көтәбеҙ.")
    "appealed" -> appText("Человек не согласен с решением — перечитай.", "Кеше ҡарар менән килешмәй — ҡабат уҡы.")
    else -> appText("Архив: решения, которые уже приняты.", "Архив: ҡабул ителгән ҡарарҙар.")
}

@Composable
internal fun AdminIncidentsScreen(onBack: () -> Unit) {
    val ctx = LocalContext.current
    val session by ApiClient.sessionChanges.collectAsState()
    var tab by remember(session) { mutableStateOf("under_review") }
    var queue by remember(session) { mutableStateOf<DetourDutyQueue?>(null) }
    var list by remember(session) { mutableStateOf<List<IncidentDto>>(emptyList()) }
    var loading by remember(session) { mutableStateOf(true) }
    var error by remember(session) { mutableStateOf(false) }
    var reload by remember(session) { mutableIntStateOf(0) }
    var resolveTarget by remember(session) { mutableStateOf<IncidentDto?>(null) }
    var dutyTarget by remember(session) { mutableStateOf<DutyTarget?>(null) }

    LaunchedEffect(tab, queue, reload, session) {
        loading = true; error = false
        val generation = session
        val activeQueue = queue
        val result = ApiClient.adminIncidents(tab, activeQueue, expectedGeneration = generation)
        if (!isActive || !ApiClient.isCurrentSession(generation)) return@LaunchedEffect
        result
            .onSuccess { rows ->
                list = if (activeQueue == null) rows else rows.filter {
                    it.type == AGREED_DETOUR_INCIDENT_TYPE && it.detourDutyFollowup != null && it.detourDutyAdmin != null
                }
            }
            .onFailure { error = true }
        loading = false
    }

    fun changeFilter(nextTab: String, nextQueue: DetourDutyQueue?) {
        if (tab == nextTab && queue == nextQueue) return
        loading = true
        list = emptyList()
        tab = nextTab
        queue = nextQueue
    }

    fun readDuty(update: DetourDutyUpdate) {
        list = list.map { row ->
            if (row.id == update.id && update.revision >= (row.detourRevision ?: 0)) row.copy(
                status = update.status, detourRevision = update.revision,
                detourDutyFollowup = update.followup, detourDutyAdmin = update.admin,
            ) else row
        }
    }

    fun dial(phone: String) {
        val clean = phone.filter { it.isDigit() || it == '+' }
        if (clean.isBlank()) return
        runCatching {
            ctx.startActivity(Intent(Intent.ACTION_DIAL, Uri.parse("tel:$clean")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
    }

    Scaffold(
        containerColor = CanonBg,
        topBar = { ScreenTopBar(appText("Разбор споров", "Бәхәстәрҙе ҡарау"), onBack) },
    ) { padding ->
        AppPullRefresh(
            refreshing = loading && list.isNotEmpty(),
            onRefresh = { reload++ },
            modifier = Modifier.padding(padding),
        ) {
        LazyColumn(
            modifier = Modifier.padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
            contentPadding = PaddingValues(top = 12.dp, bottom = 32.dp),
        ) {
            item(key = "inc-tabs") {
                Row(
                    modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    adminIncidentTabs.forEach { k ->
                        NearbyFilterChip(
                            adminTabIcon(k), adminTabLabel(k), tab == k && queue == null,
                            modifier = Modifier.heightIn(min = 48.dp),
                        ) { changeFilter(k, null) }
                    }
                }
            }
            item(key = "detour-queues") { DetourDutyQueuePicker(queue) { changeFilter(tab, it) } }
            if (queue == null) item(key = "inc-hint") {
                AnimatedContent(targetState = tab, label = "incTabHint") { k ->
                    Row(
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(adminTabIcon(k), contentDescription = null, tint = CanonMuted, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(8.dp))
                        Text(adminTabHint(k), color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp)
                    }
                }
            }
            if (error && list.isNotEmpty()) {
                item(key = "stale") { AppStaleStrip(onRetry = { reload++ }) }
            }
            when {
                loading && list.isEmpty() ->
                    item { Column(verticalArrangement = Arrangement.spacedBy(12.dp)) { repeat(3) { SkeletonCard(lines = 4) } } }
                error && list.isEmpty() -> item { AppErrorState(onRetry = { reload++ }) }
                list.isEmpty() -> item {
                    AppEmptyState(
                        title = appText("Здесь пусто", "Бында буш"),
                        text = if (queue == null)
                            appText("Споров в этом состоянии сейчас нет.", "Был хәлдәге бәхәстәр әлегә юҡ.")
                        else appText("В этой очереди пока нет разборов.", "Был сиратта әлегә тикшереүҙәр юҡ."),
                        icon = Icons.Default.Handshake,
                    )
                }
                else -> itemsIndexed(list, key = { _, inc -> inc.id }) { i, inc ->
                    Box(Modifier.animateItem().appearIn(i.coerceAtMost(6))) {
                        AdminIncidentCard(
                            inc = inc,
                            onCallReporter = { dial(inc.reporterPhone) },
                            onCallRespondent = { dial(inc.respondentPhone) },
                            onResolve = { resolveTarget = inc },
                            actionsEnabled = !loading && !error,
                            onDuty = { action ->
                                val revision = inc.detourRevision
                                val followup = inc.detourDutyFollowup
                                val admin = inc.detourDutyAdmin
                                if (revision != null && followup != null && admin != null)
                                    dutyTarget = DutyTarget(DetourDutyUpdate(inc.id, inc.status, revision, followup, admin), action)
                            },
                        )
                    }
                }
            }
        }
        }
    }

    resolveTarget?.let { target ->
        ResolveIncidentDialog(
            inc = target,
            session = session,
            onDismiss = { resolveTarget = null },
            onReload = {
                if (target.isDriverDisruption || target.isTaxiBoarding || target.type in setOf(AGREED_DETOUR_INCIDENT_TYPE, CONTROL_CALL_REVIEW_TYPE)) {
                    loading = true
                    list = emptyList()
                }
                resolveTarget = null
                reload++
            },
        )
    }
    dutyTarget?.let { target ->
        key(target.update.id, target.action, session) {
            AdminDetourDutyDialog(
                initial = target.update, action = target.action, session = session,
                onDismiss = { dutyTarget = null; loading = true; reload++ },
                onRead = ::readDuty,
                onSaved = {
                    readDuty(it)
                    dutyTarget = null
                    loading = true
                    reload++
                },
            )
        }
    }
}

private data class IncidentTone(val bg: Color, val fg: Color, val icon: ImageVector, val word: String)

@Composable
private fun incidentTone(inc: IncidentDto): IncidentTone = when {
    inc.status == "appealed" || inc.appealStatus == "requested" ->
        IncidentTone(CanonDangerBg, CanonRed, Icons.Default.Report, appText("Апелляция", "Ялыу"))
    inc.status == "resolved" || inc.status == "closed" ->
        IncidentTone(CanonMint, CanonGreen2, Icons.Default.CheckCircle, "")
    inc.severe ->
        IncidentTone(CanonDangerBg, CanonRed, Icons.Default.Report, appText("Срочно", "Ашығыс"))
    else ->
        IncidentTone(CanonWarnBg, CanonWarn, Icons.Default.Shield, "")
}

@Composable
private fun appealStatusSuffix(status: String): String = when (status) {
    "accepted", "overturned" -> appText(" · принята", " · ҡабул ителгән")
    "rejected", "upheld" -> appText(" · отклонена", " · кире ҡағылған")
    else -> ""
}

@Composable
private fun AdminIncidentCard(
    inc: IncidentDto,
    onCallReporter: () -> Unit,
    onCallRespondent: () -> Unit,
    onResolve: () -> Unit,
    actionsEnabled: Boolean,
    onDuty: (DetourDutyAction) -> Unit,
) {
    val tone = incidentTone(inc)
    val detour = inc.type == AGREED_DETOUR_INCIDENT_TYPE
    val controlCallReview = inc.type == CONTROL_CALL_REVIEW_TYPE
    val detourOpen = inc.status == "under_review" || inc.status == "appealed"
    AppCard {
        Column {
            Row(
                modifier = Modifier.fillMaxWidth().background(tone.bg).padding(horizontal = 16.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(tone.icon, contentDescription = null, tint = tone.fg, modifier = Modifier.size(20.dp))
                Spacer(Modifier.width(12.dp))
                Text(
                    if (controlCallReview) controlCallReviewLabel() else incidentTypeLabel(inc.type),
                    color = tone.fg, fontSize = 16.sp, fontWeight = FontWeight.Bold, lineHeight = 23.sp,
                    modifier = Modifier.weight(1f), maxLines = 2, overflow = TextOverflow.Ellipsis,
                )
                if (tone.word.isNotEmpty()) {
                    Spacer(Modifier.width(12.dp))
                    Text(tone.word, color = tone.fg, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                }
            }

            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(
                    "#${inc.id} · " + (inc.route ?: appText("Без маршрута", "Маршрутһыҙ")) +
                        " · " + formatDepart(inc.createdAt),
                    color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp,
                    maxLines = 2, overflow = TextOverflow.Ellipsis,
                )

                inc.detourOwnerAnswer?.let { DetourCaseOwnerAnswerText(it) }
                if (detour && detourOpen) inc.detourDutyFollowup?.let { followup ->
                    AdminDetourDutyBlock(followup, inc.detourDutyAdmin, actionsEnabled && inc.detourRevision != null, onDuty)
                }
                inc.disruptionAt?.let {
                    Text(appText("Отмена", "Кире алыу") + " · " + formatDepart(it), color = CanonMuted, style = CanonCaption)
                }
                inc.disruptionPickupAt?.let {
                    Text(
                        appText("Плановая посадка", "План буйынса ултырыу") + " · " + formatDepart(it),
                        color = CanonMuted, style = CanonCaption,
                    )
                }
                AdminSideBlock(
                    who = if (inc.isSystemIncident) incidentSystemSourceLabel()
                        else appText("Заявитель: ", "Ялыусы: ") + inc.reporterName,
                    phone = if (inc.isSystemIncident) "" else inc.reporterPhone,
                    text = inc.description.takeUnless { inc.isSystemIncident && it.isBlank() },
                    photos = inc.evidenceUrls.size,
                    onCall = onCallReporter,
                )
                AdminSideBlock(
                    who = (if (inc.isDriverDisruption) appText("Водитель: ", "Йөрөтөүсе: ")
                        else appText("Вторая сторона: ", "Икенсе яҡ: ")) + inc.respondentName,
                    phone = inc.respondentPhone,
                    text = inc.respondentStatement,
                    photos = if (inc.isDriverDisruption) 0 else inc.respondentEvidenceUrls.size,
                    onCall = onCallRespondent,
                )
                if (inc.isDriverDisruption && inc.respondentEvidenceUrls.isNotEmpty()) AdminDisruptionEvidence(inc.respondentEvidenceUrls)
                if (inc.appealText.isNotBlank()) {
                    val liveAppeal = inc.status == "appealed" || inc.appealStatus == "requested"
                    Surface(
                        color = if (liveAppeal) CanonDangerBg else CanonBg,
                        shape = CanonItemShape,
                        border = BorderStroke(1.dp, if (liveAppeal) CanonDangerBorder else CanonBorder),
                    ) {
                        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Text(
                                appText("Апелляция", "Ялыу") + appealStatusSuffix(inc.appealStatus),
                                color = if (liveAppeal) CanonRed else CanonMuted,
                                fontWeight = FontWeight.Bold, fontSize = 12.sp,
                            )
                            Text(inc.appealText, color = CanonText, fontSize = 16.sp, lineHeight = 23.sp)
                        }
                    }
                }

                if (inc.resolution.isNotBlank()) {
                    val punished = inc.resolution in listOf("warning", "strike", "suspend", "ban", DRIVER_DISRUPTION_CONFIRMED)
                    Surface(color = if (punished) CanonWarnBg else CanonMint, shape = CanonItemShape) {
                        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Icon(
                                    if (punished) Icons.Default.Warning else Icons.Default.CheckCircle,
                                    contentDescription = null,
                                    tint = if (punished) CanonWarn else CanonGreen2,
                                    modifier = Modifier.size(16.dp),
                                )
                                Spacer(Modifier.width(8.dp))
                                Text(
                                    when {
                                        inc.isDriverDisruption -> driverDisruptionResolutionLabel(inc.resolution)
                                        detour -> detourCaseResolutionLabel(inc.resolution)
                                        controlCallReview -> controlCallOutcomeLabel(inc.resolution)
                                        else -> incidentResolutionLabel(inc.resolution)
                                    },
                                    color = if (punished) CanonWarn else CanonGreen2,
                                    fontSize = 12.sp, fontWeight = FontWeight.Bold,
                                )
                            }
                            if (inc.resolutionNote.isNotBlank()) {
                                Text(inc.resolutionNote, color = CanonText, fontSize = 16.sp, lineHeight = 23.sp)
                            }
                        }
                    }
                }

                val canResolve = when {
                    controlCallReview || inc.isTaxiBoarding -> inc.status == "under_review"
                    detour -> detourOpen
                    else -> inc.status != "closed" && !(inc.isDriverDisruption && inc.status == "resolved")
                }
                if (canResolve) {
                    AppButton(
                        text = if (inc.status == "resolved") appText("Пересмотреть решение", "Ҡарарҙы ҡабат ҡарау")
                        else appText("Принять решение", "Ҡарар ҡабул итеү"),
                        onClick = onResolve,
                        style = if (inc.status == "resolved") AppButtonStyle.Secondary else AppButtonStyle.Primary,
                        icon = Icons.Default.CheckCircle,
                        enabled = when {
                            controlCallReview || inc.isTaxiBoarding -> actionsEnabled
                            detour -> actionsEnabled && inc.detourRevision != null
                            else -> true
                        },
                    )
                }
            }
        }
    }
}

@Composable
private fun AdminSideBlock(who: String, phone: String, text: String?, photos: Int, onCall: () -> Unit) {
    Surface(color = CanonBg, shape = CanonItemShape, border = BorderStroke(1.dp, CanonBorder)) {
        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    who, color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp, lineHeight = 23.sp,
                    modifier = Modifier.weight(1f), maxLines = 2, overflow = TextOverflow.Ellipsis,
                )
                if (phone.isNotBlank()) {
                    Spacer(Modifier.width(12.dp))
                    Surface(
                        onClick = onCall,
                        color = CanonMint,
                        shape = CircleShape,
                        modifier = Modifier.size(48.dp),
                    ) {
                        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                            Icon(
                                Icons.Default.Call,
                                contentDescription = appText("Позвонить — ", "Шылтыратыу — ") + who,
                                tint = CanonGreen2, modifier = Modifier.size(20.dp),
                            )
                        }
                    }
                }
            }
            if (text != null && text.isBlank()) {
                Surface(color = CanonWarnBg, shape = CircleShape) {
                    Row(
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(Icons.Default.Schedule, contentDescription = null, tint = CanonWarn, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(8.dp))
                        Text(
                            appText("Пока без объяснения", "Әлегә аңлатмаһыҙ"),
                            color = CanonWarn, fontSize = 14.sp, fontWeight = FontWeight.Bold, lineHeight = 20.sp,
                        )
                    }
                }
            } else if (text != null) {
                Text(text, color = CanonText, fontSize = 16.sp, lineHeight = 23.sp)
            }
            if (photos > 0) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Default.Image, contentDescription = null, tint = CanonMuted, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(8.dp))
                    Text(
                        appText("Фото: $photos", "Фотолар: $photos"),
                        color = CanonMuted, fontSize = 14.sp, fontWeight = FontWeight.Bold,
                    )
                }
            }
        }
    }
}
