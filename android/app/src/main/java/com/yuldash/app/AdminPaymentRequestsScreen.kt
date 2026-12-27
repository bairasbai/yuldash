package com.yuldash.app

import android.widget.Toast
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowRight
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
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.yuldash.app.data.AdminDebtDto
import com.yuldash.app.data.AdminDebtForgivenessPreview
import com.yuldash.app.data.AdminPaymentCommands
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancel
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

private sealed interface AdminPaymentRead<out T> {
    data object Loading : AdminPaymentRead<Nothing>
    data class Ready<T>(val value: T) : AdminPaymentRead<T>
    class Failed : AdminPaymentRead<Nothing>
}

private suspend fun <T> adminPaymentResult(request: suspend () -> Result<T>): Result<T> {
    val result = try {
        request()
    } catch (error: CancellationException) {
        throw error
    } catch (error: Exception) {
        Result.failure(error)
    }
    val failure = result.exceptionOrNull()
    if (failure is CancellationException) throw failure
    return result
}

private class AdminPaymentSection<T>(
    private val scope: CoroutineScope,
    private val generation: Long,
    private val read: suspend () -> Result<T>,
) {
    var state by mutableStateOf<AdminPaymentRead<T>>(AdminPaymentRead.Loading)
        private set
    private var ticket = 0L
    private var job: Job? = null

    fun owns(snapshot: AdminPaymentRead.Ready<T>): Boolean = state === snapshot

    fun retry(snapshot: AdminPaymentRead.Failed, onForbidden: () -> Unit) {
        if (state === snapshot) reload(onForbidden)
    }

    fun revoke() {
        ticket++
        job?.cancel()
        state = AdminPaymentRead.Failed()
    }

    fun reload(onForbidden: () -> Unit) {
        ApiClient.runIfCurrentSession(generation) {
            if (!scope.isActive) return@runIfCurrentSession
            val current = ++ticket
            job?.cancel()
            state = AdminPaymentRead.Loading
            job = scope.launch(start = CoroutineStart.UNDISPATCHED) {
                ensureActive()
                val response = adminPaymentResult(read)
                ensureActive()
                ApiClient.runIfCurrentSession(generation) {
                    if (ticket == current) {
                        response.fold(
                            onSuccess = { state = AdminPaymentRead.Ready(it) },
                            onFailure = { error ->
                                val status = (error as? ApiException)?.status
                                if (status == 403) onForbidden()
                                else state = AdminPaymentRead.Failed()
                            },
                        )
                    }
                }
            }
        }
    }
}

private class AdminForgivenessSelection(
    val snapshot: AdminPaymentRead.Ready<List<AdminDebtDto>>,
    val debt: AdminDebtDto,
) {
    var preview by mutableStateOf<AdminPaymentRead<AdminDebtForgivenessPreview>>(AdminPaymentRead.Loading)
    var reason by mutableStateOf("")
    var attempt by mutableIntStateOf(0)
}

private enum class AdminDebtReview { Unconfirmed, GroupChanged }

private fun AdminDebtDto.matches(preview: AdminDebtForgivenessPreview): Boolean =
    debtId == preview.debtId && amountKop == preview.amountKop &&
        weeks.toSet() == preview.debts.map { it.week }.filter { it.isNotEmpty() }.toSet()

private fun Throwable.isDebtGroupChanged(): Boolean =
    this is ApiException && status == 409 && detailCode == "debt_group_changed"

private fun needsPaymentReadback(error: Throwable): Boolean =
    error !is ApiException || error.status !in 400..499 || error.status in setOf(401, 404, 408, 409, 429)

/** Админ: заявки на оплату (буст/донат) на подтверждение + счётчик подтверждённых донатов. */
@Composable
internal fun AdminPaymentRequestsScreen(onBack: () -> Unit) {
    val generation by ApiClient.sessionChanges.collectAsState()
    key(generation) { AdminPaymentRequestsForSession(generation, onBack) }
}

@Composable
private fun AdminPaymentRequestsForSession(generation: Long, onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    val pending = remember { AdminPaymentSection(scope, generation) { ApiClient.getPendingPayments() } }
    val debts = remember { AdminPaymentSection(scope, generation) { ApiClient.getAdminDebts() } }
    val summary = remember { AdminPaymentSection(scope, generation) { ApiClient.getPaymentsSummary() } }
    val busy = remember { mutableStateListOf<String>() }
    var forgiveness by remember { mutableStateOf<AdminForgivenessSelection?>(null) }
    var accessDenied by remember { mutableStateOf(false) }
    var reviewDebts by remember { mutableStateOf<AdminDebtReview?>(null) }
    var reviewPayments by remember { mutableStateOf(false) }
    val debtNotice = rememberAdminDebtNotice()
    val confirmedMsg = appText("Оплата подтверждена", "Түләү раҫланды")
    val rejectedMsg = appText("Отклонено", "Кире ҡағылды")
    val forgivenMsg = appText("Группа долгов списана", "Бурыстар төркөмө һүндерелде")
    val actionErrMsg = appText("Не получилось выполнить команду.", "Команданы үтәп булманы.")

    fun revokeAccess() {
        accessDenied = true
        scope.cancel()
        forgiveness = null
        debtNotice.dismiss()
        pending.revoke()
        debts.revoke()
        summary.revoke()
    }

    fun reload() {
        forgiveness = null
        summary.reload(::revokeAccess)
        debts.reload(::revokeAccess)
        pending.reload(::revokeAccess)
    }

    fun recheckDebts(review: AdminDebtReview = AdminDebtReview.Unconfirmed) {
        forgiveness = null
        reviewDebts = review
        debts.reload(::revokeAccess)
    }

    fun ownsForgiveness(selection: AdminForgivenessSelection): Boolean =
        !accessDenied && forgiveness === selection && debts.owns(selection.snapshot)

    fun recheckPayments(confirm: Boolean) {
        reviewPayments = true
        pending.reload(::revokeAccess)
        if (confirm) summary.reload(::revokeAccess)
    }

    fun <T> act(
        row: String,
        ready: () -> Boolean,
        beforeStart: () -> Unit = {},
        request: suspend () -> Result<T>,
        recheck: (Throwable) -> Unit,
        success: (T) -> Unit,
    ) {
        ApiClient.runIfCurrentSession(generation) {
            if (!scope.isActive || accessDenied || row in busy || !ready()) return@runIfCurrentSession
            busy.add(row)
            beforeStart()
            scope.launch(start = CoroutineStart.UNDISPATCHED) {
                try {
                    ensureActive()
                    val result = adminPaymentResult(request)
                    ensureActive()
                    ApiClient.runIfCurrentSession(generation) {
                        if (!isActive || accessDenied) return@runIfCurrentSession
                        result.onSuccess {
                            success(it)
                            reload()
                        }.onFailure { error ->
                            when {
                                error is ApiException && error.status == 403 -> revokeAccess()
                                needsPaymentReadback(error) -> recheck(error)
                                else -> Toast.makeText(ctx, serverSaid(error, actionErrMsg), Toast.LENGTH_LONG).show()
                            }
                        }
                    }
                } finally {
                    busy.remove(row)
                }
            }
        }
    }

    val debtRead = debts.state
    LaunchedEffect(Unit) { reload() }
    Scaffold(containerColor = CanonBg, topBar = { ScreenTopBar(appText("Заявки на оплату", "Түләү заявкалары"), onBack) }) { padding ->
        LazyColumn(Modifier.padding(padding).padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(12.dp), contentPadding = PaddingValues(vertical = 16.dp)) {
            if (accessDenied) {
                item {
                    Text(
                        appText("Доступ к заявкам на оплату закрыт.", "Түләү заявкаларына инеү ябылған."),
                        color = CanonText, style = CanonBody,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    )
                }
                return@LazyColumn
            }
            reviewDebts?.let { review ->
                item {
                    Text(
                        when (review) {
                            AdminDebtReview.Unconfirmed -> appText(
                                "Результат не подтверждён. Сверь свежий список долгов.",
                                "Һөҙөмтә раҫланманы. Бурыстарҙың яңы исемлеген тикшер.",
                            )
                            AdminDebtReview.GroupChanged -> appText(
                                "Состав или сумма долгов изменились. Сверь свежий список и открой списание снова.",
                                "Бурыстарҙың составы йәки суммаһы үҙгәрҙе. Яңы исемлекте тикшер ҙә һүндереүҙе яңынан ас.",
                            )
                        },
                        color = CanonText, style = CanonBody,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    )
                }
            }
            if (reviewPayments) {
                item {
                    Text(
                        appText("Результат не подтверждён. Сверь свежий список заявок.", "Һөҙөмтә раҫланманы. Заявкаларҙың яңы исемлеген тикшер."),
                        color = CanonText, style = CanonBody,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    )
                }
            }
            item { Text(appText("Сверь свою карту по сумме и имени, потом подтверди — буст запустится. Донаты просто засчитываются.", "Картаңды сумма һәм исем буйынса тикшер, аҙаҡ раҫла — буст эшләй. Донаттар иҫәпләнә."), color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp) }
            // Оплата от партнёров: QR раскрывается по нажатию (не висит всегда над списком заявок).
            item {
                var showPartnerPay by remember { mutableStateOf(false) }
                Surface(color = CanonSurface, shape = CanonItemShape, border = BorderStroke(1.dp, CanonBorder)) {
                    Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Row(
                            Modifier.fillMaxWidth().clickable { showPartnerPay = !showPartnerPay },
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                Text(appText("Оплата от партнёра", "Партнёр түләүе"), color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp)
                                Text(appText("QR/номер для оплаты рекламы — показать партнёру", "Реклама түләүе өсөн QR/номер — партнёрға күрһәт"), color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp)
                            }
                            Icon(
                                if (showPartnerPay) Icons.Default.KeyboardArrowDown else Icons.Default.KeyboardArrowRight,
                                contentDescription = if (showPartnerPay) appText("Свернуть", "Йый") else appText("Показать", "Күрһәт"),
                                tint = CanonMuted
                            )
                        }
                        AnimatedVisibility(showPartnerPay) {
                            SberPayBlock(SBP_PHONE_DIGITS)
                        }
                    }
                }
            }
            when (val snapshot = summary.state) {
                AdminPaymentRead.Loading -> item {
                    Text(appText("Загружаем сводку донатов…", "Раҫланған донаттар йөкләнә…"), color = CanonMuted, style = CanonCaption)
                }
                is AdminPaymentRead.Failed -> item {
                    ListedError(appText("Не удалось загрузить сводку донатов.", "Раҫланған донаттарҙы йөкләп булманы.")) {
                        summary.retry(snapshot, ::revokeAccess)
                    }
                }
                is AdminPaymentRead.Ready -> {
                    val s = snapshot.value
                    item {
                        Surface(color = CanonSurface, shape = CanonItemShape, border = BorderStroke(1.dp, CanonBorder)) {
                            Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                Text(appText("Донаты подтверждённые", "Раҫланған донаттар"), color = CanonMuted, fontSize = 14.sp)
                                Text("${s.donateCount} " + appText("чел.", "кеше") + " · ${s.donateSum} ₽", color = CanonGreen2, fontWeight = FontWeight.Bold, fontSize = 19.sp)
                            }
                        }
                    }
                }
            }
            // Долги водителей по комиссии за такси — на подтверждение.
            when (val snapshot = debtRead) {
                AdminPaymentRead.Loading -> item {
                    Text(appText("Загружаем долги за такси…", "Такси бурыстары йөкләнә…"), color = CanonMuted, style = CanonCaption)
                }
                is AdminPaymentRead.Failed -> item {
                    ListedError(appText("Не удалось загрузить долги за такси.", "Такси бурыстарын йөкләп булманы.")) {
                        debts.retry(snapshot, ::revokeAccess)
                    }
                }
                is AdminPaymentRead.Ready -> {
                    val rows = snapshot.value
                    if (rows.isNotEmpty()) {
                        item {
                            Text(appText("Долги за такси", "Такси бурыстары"), color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp)
                        }
                        item {
                            Text(appText("Водитель перевёл комиссию по СБП и нажал «Я оплатил». Сверь по имени и сумме — подтверди, и такси у него разблокируется.", "Йөрөтөүсе комиссияны СБП аша күсереп «Мин түләнем» баҫҡан. Исем һәм сумма буйынса тикшер — раҫла, такси блокан асыла."), color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp)
                        }
                        items(rows.size, key = { "debt-row-" + rows[it].driverId }) { i ->
                            val g = rows[i]
                            val rowKey = "debt-" + g.driverId
                            val noName = appText("Без имени", "Исемһеҙ")
                            Surface(color = CanonSurface, shape = CanonItemShape, border = BorderStroke(1.dp, CanonBorder)) {
                                Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                                        Text(appText("Долг за такси", "Такси бурысы"), color = CanonWarn, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                                        // С копейками: админ сверяет эту сумму с переводом от водителя,
                                        // а у того в приложении стоит точная — расходиться они не должны.
                                        Text(kopToRub(g.amountKop), color = CanonText, fontWeight = FontWeight.Bold, fontSize = 19.sp)
                                    }
                                    Text((g.driverName.ifBlank { noName }) + (if (g.driverPhone.isNotBlank()) " · ${g.driverPhone}" else ""), color = CanonMuted, fontSize = 14.sp)
                                    if (g.weeks.isNotEmpty()) Text(appText("Недели: ", "Аҙналар: ") + g.weeks.joinToString(", "), color = CanonMuted, fontSize = 12.sp)
                                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                        Button(
                                            onClick = {
                                                act(
                                                    rowKey,
                                                    { debts.owns(snapshot) },
                                                    request = { AdminPaymentCommands.decideDebt(generation, g.debtId, g.amountKop, confirm = true) },
                                                    recheck = { recheckDebts() },
                                                ) { debtNotice.after(ctx, it, debtNotice.msgs.alreadyConfirm, confirmedMsg) }
                                            },
                                            enabled = rowKey !in busy,
                                            modifier = Modifier.weight(1f),
                                            shape = RoundedCornerShape(14.dp),
                                            colors = ButtonDefaults.buttonColors(containerColor = CanonGreen2),
                                        ) { Text(appText("Подтвердить", "Раҫлау"), fontWeight = FontWeight.Bold) }
                                        OutlinedButton(
                                            onClick = {
                                                act(
                                                    rowKey,
                                                    { debts.owns(snapshot) },
                                                    request = { AdminPaymentCommands.decideDebt(generation, g.debtId, g.amountKop, confirm = false) },
                                                    recheck = { recheckDebts() },
                                                ) { debtNotice.after(ctx, it, debtNotice.msgs.alreadyReject, rejectedMsg) }
                                            },
                                            enabled = rowKey !in busy,
                                            modifier = Modifier.weight(1f),
                                            shape = RoundedCornerShape(14.dp),
                                        ) { Text(appText("Отклонить", "Кире ҡағыу"), color = CanonRed, fontWeight = FontWeight.Bold) }
                                    }
                                    // Бывает, что долга по-человечески быть не должно: пассажир не заплатил,
                                    // поездка сорвалась не по вине водителя. Раньше это делалось запросом
                                    // к API мимо приложения — то есть на практике не делалось никем.
                                    TextButton(
                                        onClick = {
                                            ApiClient.runIfCurrentSession(generation) {
                                                if (scope.isActive && !accessDenied && debts.owns(snapshot) && rowKey !in busy) {
                                                    forgiveness = AdminForgivenessSelection(snapshot, g)
                                                }
                                            }
                                        },
                                        enabled = rowKey !in busy,
                                        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                                    ) {
                                        Text(appText("Списать долг", "Бурысты һүндереү"), color = CanonMuted, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                                    }
                                }
                            }
                        }
                    }
                }
            }
            when (val snapshot = pending.state) {
                AdminPaymentRead.Loading -> item {
                    Text(appText("Загружаем заявки на оплату…", "Түләү заявкалары йөкләнә…"), color = CanonMuted, style = CanonCaption)
                }
                is AdminPaymentRead.Failed -> item {
                    ListedError(appText("Не удалось загрузить заявки на оплату.", "Түләү заявкаларын йөкләп булманы.")) {
                        pending.retry(snapshot, ::revokeAccess)
                    }
                }
                is AdminPaymentRead.Ready -> {
                    val rows = snapshot.value
                    if (rows.isEmpty() && debtSnapshot?.value?.isEmpty() == true) {
                        item { ListedEmpty(appText("Нет заявок на оплату", "Түләү заявкалары юҡ"), appText("Здесь появятся оплаты буста, донаты и долги за такси на подтверждение.", "Бында буст түләүҙәре, донаттар һәм такси бурыстары раҫлауға күренер")) }
                    }
                    items(rows.size, key = { "payment-row-" + rows[it].paymentId }) { i ->
                        val p = rows[i]
                        val rowKey = "payment-" + p.paymentId
                        val label = when (p.purpose) {
                            "donate" -> appText("Донат", "Донат")
                            "boost" -> appText("Буст поездки", "Сәфәр бусты")
                            "ad" -> appText("Реклама", "Реклама")
                            else -> p.purpose
                        }
                        val noName = appText("Без имени", "Исемһеҙ")
                        Surface(color = CanonSurface, shape = CanonItemShape, border = BorderStroke(1.dp, CanonBorder)) {
                            Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                                    Text(label, color = CanonGreen2, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                                    Text("${p.amount} ₽", color = CanonText, fontWeight = FontWeight.Bold, fontSize = 19.sp)
                                }
                                Text((p.payerName.ifBlank { noName }) + (if (p.payerPhone.isNotBlank()) " · ${p.payerPhone}" else ""), color = CanonMuted, fontSize = 14.sp)
                                if (p.note.isNotBlank()) Text(p.note, color = CanonText, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                                if (p.createdAt.length >= 10) Text(p.createdAt.take(10), color = CanonMuted, fontSize = 12.sp)
                                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Button(
                                        onClick = {
                                            act(
                                                rowKey,
                                                { pending.owns(snapshot) },
                                                request = { AdminPaymentCommands.decidePayment(generation, p.paymentId, confirm = true) },
                                                recheck = { recheckPayments(confirm = true) },
                                            ) { Toast.makeText(ctx, confirmedMsg, Toast.LENGTH_SHORT).show() }
                                        },
                                        enabled = rowKey !in busy,
                                        modifier = Modifier.weight(1f),
                                        shape = RoundedCornerShape(14.dp),
                                        colors = ButtonDefaults.buttonColors(containerColor = CanonGreen2),
                                    ) { Text(appText("Подтвердить", "Раҫлау"), fontWeight = FontWeight.Bold) }
                                    OutlinedButton(
                                        onClick = {
                                            act(
                                                rowKey,
                                                { pending.owns(snapshot) },
                                                request = { AdminPaymentCommands.decidePayment(generation, p.paymentId, confirm = false) },
                                                recheck = { recheckPayments(confirm = false) },
                                            ) { Toast.makeText(ctx, rejectedMsg, Toast.LENGTH_SHORT).show() }
                                        },
                                        enabled = rowKey !in busy,
                                        modifier = Modifier.weight(1f),
                                        shape = RoundedCornerShape(14.dp),
                                    ) { Text(appText("Отклонить", "Кире ҡағыу"), color = CanonRed, fontWeight = FontWeight.Bold) }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    forgiveness?.takeIf(::ownsForgiveness)?.let { selection ->
        LaunchedEffect(selection, selection.attempt) {
            if (!ownsForgiveness(selection)) return@LaunchedEffect
            val result = adminPaymentResult {
                AdminPaymentCommands.previewForgiveness(generation, selection.debt.debtId)
            }
            ensureActive()
            ApiClient.runIfCurrentSession(generation) {
                if (!ownsForgiveness(selection)) return@runIfCurrentSession
                result.fold(
                    onSuccess = { preview ->
                        if (selection.debt.matches(preview)) selection.preview = AdminPaymentRead.Ready(preview)
                        else recheckDebts(AdminDebtReview.GroupChanged)
                    },
                    onFailure = { error ->
                        val status = (error as? ApiException)?.status
                        when {
                            status == 403 -> revokeAccess()
                            error.isDebtGroupChanged() -> recheckDebts(AdminDebtReview.GroupChanged)
                            else -> selection.preview = AdminPaymentRead.Failed()
                        }
                    },
                )
            }
        }

        val rowKey = "debt-" + selection.debt.driverId
        AdminForgiveGroupDialog(
            selection = selection,
            busy = rowKey in busy,
            onDismiss = { if (forgiveness === selection) forgiveness = null },
            onRetry = {
                if (ownsForgiveness(selection) && selection.preview is AdminPaymentRead.Failed) {
                    selection.preview = AdminPaymentRead.Loading
                    selection.attempt++
                }
            },
            onConfirm = { preview ->
                val reason = selection.reason.trim()
                act(
                    rowKey,
                    {
                        ownsForgiveness(selection) && reason.isNotBlank() &&
                            (selection.preview as? AdminPaymentRead.Ready)?.value === preview
                    },
                    beforeStart = { forgiveness = null },
                    request = { AdminPaymentCommands.forgiveDebt(generation, preview, reason) },
                    recheck = { error ->
                        recheckDebts(if (error.isDebtGroupChanged()) AdminDebtReview.GroupChanged else AdminDebtReview.Unconfirmed)
                    },
                ) {
                    if (reviewDebts == AdminDebtReview.GroupChanged) reviewDebts = null
                    Toast.makeText(ctx, forgivenMsg, Toast.LENGTH_SHORT).show()
                }
            },
        )
    }
    AdminDebtAlreadyDialog(debtNotice)
}

@Composable
private fun AdminForgiveGroupDialog(
    selection: AdminForgivenessSelection,
    busy: Boolean,
    onDismiss: () -> Unit,
    onRetry: () -> Unit,
    onConfirm: (AdminDebtForgivenessPreview) -> Unit,
) {
    val state = selection.preview
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(appText("Списать группу долгов?", "Бурыстар төркөмөн һүндерергәме?"), style = CanonTitle) },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
            ) {
                when (state) {
                    AdminPaymentRead.Loading -> Text(
                        appText("Загружаем состав долгов…", "Бурыстарҙың составы йөкләнә…"),
                        color = CanonText,
                        style = CanonBody,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    )
                    is AdminPaymentRead.Failed -> ListedError(
                        appText("Не удалось загрузить состав долгов.", "Бурыстарҙың составын йөкләп булманы."),
                        onRetry,
                    )
                    is AdminPaymentRead.Ready -> {
                        val preview = state.value
                        Text(
                            selection.debt.driverName.ifBlank { appText("Водитель", "Йөрөтөүсе") },
                            color = CanonText, style = CanonBody,
                        )
                        Text(
                            appText("Итого к списанию", "Бөтәһе һүндерелә") + " · " + kopToRub(preview.amountKop),
                            color = CanonText, style = CanonBody, fontWeight = FontWeight.Bold,
                        )
                        preview.debts.forEach { debt ->
                            val label = appText("Долг №${debt.debtId}", "Бурыс №${debt.debtId}")
                            val week = debt.week.takeIf { it.isNotEmpty() }?.let { " · $it" }.orEmpty()
                            Text("$label$week · ${kopToRub(debt.amountKop)}", color = CanonText, style = CanonBody)
                        }
                        Text(
                            appText(
                                "Списываются все долги из списка. Отменить списание нельзя.",
                                "Исемлектәге бөтә бурыстар һүндерелә. Һүндереүҙе кире ҡайтарып булмай.",
                            ),
                            color = CanonMuted, style = CanonBody,
                        )
                        OutlinedTextField(
                            value = selection.reason,
                            onValueChange = { selection.reason = it.take(300) },
                            label = { Text(appText("Причина (останется в журнале)", "Сәбәп (журналда ҡала)")) },
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                }
            }
        },
        confirmButton = {
            TextButton(
                enabled = state is AdminPaymentRead.Ready && selection.reason.isNotBlank() && !busy,
                onClick = { if (state is AdminPaymentRead.Ready) onConfirm(state.value) },
                colors = ButtonDefaults.textButtonColors(contentColor = CanonRed),
            ) { Text(appText("Списать группу", "Төркөмдө һүндереү"), fontWeight = FontWeight.Bold) }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text(appText("Отмена", "Кире ҡағыу")) }
        },
    )
}
