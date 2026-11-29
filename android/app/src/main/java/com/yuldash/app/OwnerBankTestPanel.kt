package com.yuldash.app

import android.content.Context
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.OwnerBankCheckout
import com.yuldash.app.data.OwnerBankCommand
import com.yuldash.app.data.OwnerBankOperation
import com.yuldash.app.data.OwnerBankPage
import com.yuldash.app.data.OwnerBankPendingStore
import com.yuldash.app.data.OwnerBankSettlementKind
import com.yuldash.app.data.changeOwnerBankPayout
import com.yuldash.app.data.ownerBankPage
import com.yuldash.app.data.ownerBankReceipt
import com.yuldash.app.data.parseOwnerSettlementKop
import com.yuldash.app.data.sendOwnerBankCommand
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private enum class OwnerBankAction { Refund, Payout, Reauthorize, Cancel }
private data class OwnerBankSelection(val checkout: OwnerBankCheckout, val action: OwnerBankAction, val amount: Long?)

@Composable
internal fun OwnerBankTestPanel(generation: Long, onSupport: () -> Unit) {
    val context = LocalContext.current.applicationContext
    val store = remember(context) { context.getSharedPreferences("owner_bank_test_pending", Context.MODE_PRIVATE) }
    val scope = rememberCoroutineScope()
    val retryError = appText("Не удалось проверить состояние. Повтори чтение.", "Торошто тикшереп булманы. Ҡабатлап ҡара.")
    val scopeError = appText("Тестовый магазин изменился. Обнови список.", "Һынау магазины үҙгәргән. Исемлекте яңырт.")
    val termsError = appText("Условия изменились. Проверь новую сумму и подтверди заново.",
        "Шарттар үҙгәргән. Яңы сумманы тикшер һәм ҡабат раҫла.")
    var page by remember { mutableStateOf<OwnerBankPage?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var pending by remember { mutableStateOf<OwnerBankCommand?>(null) }
    var outcome by remember { mutableStateOf<OwnerBankOperation?>(null) }
    var selection by remember { mutableStateOf<OwnerBankSelection?>(null) }
    var refundInput by remember { mutableStateOf("") }
    var editing by remember { mutableStateOf<Long?>(null) }
    var loading by remember { mutableStateOf(false) }

    fun active() = ApiClient.isCurrentSession(generation)

    fun run(work: suspend () -> Unit) {
        if (loading || !active()) return
        loading = true
        error = null
        scope.launch {
            try {
                work()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: Exception) {
                if (active()) {
                    if ((failure as? ApiException)?.detailCode == "bank_test_scope_changed") {
                        page = null
                        pending = null
                        selection = null
                        outcome = null
                        error = scopeError
                    } else error = retryError
                }
            } finally {
                if (active()) loading = false
            }
        }
    }

    suspend fun recover(scope: String, changedTerms: Boolean = false) {
        val authority = OwnerBankPendingStore(store, generation, scope)
        val command = withContext(Dispatchers.IO) { authority.read() }
        if (!authority.active()) return
        pending = command
        if (command == null) return
        val result = ApiClient.ownerBankReceipt(generation, scope, command)
        val failure = result.exceptionOrNull()
        if (failure is CancellationException) throw failure
        if (failure != null && (failure as? ApiException)?.status != 404) throw failure
        if (!authority.active() || (failure != null && !changedTerms)) return
        val current = ApiClient.ownerBankPage(generation, scope).getOrThrow()
        if (!authority.active()) return
        withContext(Dispatchers.IO) { authority.clear(command) }
        if (!authority.active()) return
        page = current
        pending = null
        outcome = result.getOrNull()
        if (failure != null) error = termsError
    }

    fun refresh() {
        selection = null
        run {
            val current = ApiClient.ownerBankPage(generation).getOrThrow()
            if (!active()) return@run
            if (page?.scope != current.scope) {
                pending = null
                outcome = null
                editing = null
                refundInput = ""
            }
            page = current
            recover(current.scope)
        }
    }

    LaunchedEffect(generation) { refresh() }

    suspend fun execute(scope: String, command: OwnerBankCommand) {
        val authority = OwnerBankPendingStore(store, generation, scope)
        if (!authority.active()) return
        try {
            val accepted = ApiClient.sendOwnerBankCommand(generation, scope, command).getOrThrow()
            val current = ApiClient.ownerBankPage(generation, scope).getOrThrow()
            if (!authority.active()) return
            withContext(Dispatchers.IO) { authority.clear(command) }
            if (!authority.active()) return
            page = current
            pending = null
            outcome = accepted
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (failure: Exception) {
            val code = (failure as? ApiException)?.detailCode
            if (code == "bank_test_scope_changed") throw failure
            if (authority.active()) recover(scope, changedTerms = code == "bank_switch_revision_conflict")
        }
    }

    fun confirm() {
        val current = page ?: return
        val chosen = selection ?: return
        if (pending != null || loading) return
        selection = null
        outcome = null
        run {
            val (row, action, amount) = chosen
            if (action == OwnerBankAction.Refund || action == OwnerBankAction.Payout) {
                val kind = if (action == OwnerBankAction.Refund) OwnerBankSettlementKind.Refund else OwnerBankSettlementKind.Payout
                val revisions = if (kind == OwnerBankSettlementKind.Payout) current.revisions ?: return@run else null
                val command = OwnerBankCommand(UUID.randomUUID().toString(), row.id, kind, amount ?: return@run, revisions)
                val authority = OwnerBankPendingStore(store, generation, current.scope)
                val kept = withContext(Dispatchers.IO) { authority.keep(command) }
                if (!authority.active()) return@run
                if (!kept) {
                    recover(current.scope)
                    return@run
                }
                pending = command
                editing = null
                refundInput = ""
                execute(current.scope, command)
            } else {
                val operation = row.active ?: return@run
                val revisions = if (action == OwnerBankAction.Reauthorize) current.revisions ?: return@run else null
                ApiClient.changeOwnerBankPayout(generation, current.scope, row.id, operation.id, revisions).getOrThrow()
                val next = ApiClient.ownerBankPage(generation, current.scope).getOrThrow()
                if (active()) page = next
            }
        }
    }

    fun retry() {
        val current = page ?: return
        val command = pending ?: return
        run {
            val failure = ApiClient.ownerBankReceipt(generation, current.scope, command).exceptionOrNull()
            if (!active()) return@run
            if (failure is ApiException && failure.status == 404) execute(current.scope, command)
            else if (failure != null) throw failure
            else recover(current.scope)
        }
    }

    AppCard {
        Column(Modifier.padding(CanonSpace.md), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Text(appText("Тестовые возвраты и выплаты", "Һынау кире ҡайтарыуҙары һәм түләүҙәре"),
                style = CanonHeading, color = CanonText)
            if (loading) Text(appText("Проверяем сделки…", "Килешеүҙәрҙе тикшерәбеҙ…"), style = CanonCaption, color = CanonMuted)
            error?.let { Text(it, style = CanonCaption, color = CanonRed) }
            AppButton(appText("Обновить сделки", "Килешеүҙәрҙе яңыртырға"), ::refresh,
                enabled = !loading, style = AppButtonStyle.Secondary)
            val current = page
            if (current != null && current.revisions == null) Text(
                appText("Новые выплаты на паузе. Возвраты доступны.", "Яңы түләүҙәр туҡтатылған. Кире ҡайтарыу мөмкин."),
                style = CanonCaption, color = CanonMuted,
            )
            pending?.let { command ->
                Text(appText("Исход команды пока неизвестен.", "Команда һөҙөмтәһе әлегә билдәһеҙ.") +
                    " " + kopToRub(command.amountKop), style = CanonBody, color = CanonText)
                AppButton(appText("Повторить ту же команду", "Шул уҡ команданы ҡабатларға"), ::retry,
                    enabled = !loading, style = AppButtonStyle.Secondary)
            }
            outcome?.let { Text(ownerBankOperationLabel(it.state), style = CanonCaption, color = CanonMuted) }
            if (current?.items?.isEmpty() == true)
                Text(appText("Тестовых сделок пока нет.", "Һынау килешеүҙәре әлегә юҡ."), style = CanonCaption, color = CanonMuted)
            val busy = loading || pending != null || selection != null
            current?.items?.forEach { row ->
                OwnerBankCheckoutActions(row, current.revisions != null, busy, editing == row.id, refundInput,
                    onEdit = { editing = row.id; refundInput = "" }, onAmount = { refundInput = it },
                    onChoose = { selection = it }, onSupport = onSupport)
            }
            current?.before?.let { cursor ->
                AppButton(appText("Показать ещё сделки", "Тағы килешеүҙәр күрһәтергә"), {
                    run {
                        val next = ApiClient.ownerBankPage(generation, current.scope, cursor).getOrThrow()
                        if (active()) page = next.copy(items = (current.items + next.items).distinctBy { it.id })
                    }
                }, enabled = !loading, style = AppButtonStyle.Secondary)
            }
        }
    }
    selection?.let { chosen ->
        AlertDialog(
            onDismissRequest = { selection = null }, containerColor = CanonSurface, shape = CanonCardShape,
            title = { Text(appText("Подтвердить команду", "Команданы раҫларға"), style = CanonTitle, color = CanonText) },
            text = {
                val label = when (chosen.action) {
                    OwnerBankAction.Refund -> appText("Тестовый возврат", "Һынау ҡайтарыуы")
                    OwnerBankAction.Cancel -> appText("Отмена тестовой выплаты", "Һынау түләүен кире алыу")
                    else -> appText("Тестовая выплата", "Һынау түләүе")
                }
                Text(listOfNotNull(label, chosen.amount?.let(::kopToRub)).joinToString(" · "),
                    style = CanonBody, color = CanonText)
            },
            confirmButton = { TextButton(onClick = ::confirm, enabled = !loading) {
                Text(appText("Подтвердить", "Раҫларға"), color = CanonGreen2)
            } },
            dismissButton = { TextButton(onClick = { selection = null }) { Text(appText("Назад", "Артҡа"), color = CanonText) } },
        )
    }
}

@Composable
private fun OwnerBankCheckoutActions(row: OwnerBankCheckout, payoutOn: Boolean, busy: Boolean, editing: Boolean,
                                     amount: String, onEdit: () -> Unit, onAmount: (String) -> Unit,
                                     onChoose: (OwnerBankSelection) -> Unit, onSupport: () -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
        Text(appText("Сделка", "Килешеү") + " №" + row.id, style = CanonBodyStrong, color = CanonText)
        if (row.detached) Text(appText("Связь с бронью удалена.", "Бронь менән бәйләнеш бөтөрөлгән."),
            style = CanonCaption, color = CanonMuted)
        if (row.blockedReason == "bank_deal_support_required")
            AppButton(appText("Открыть поддержку", "Ярҙәм бүлеген асырға"), onSupport, style = AppButtonStyle.Secondary)
        if (row.blockedReason == "bank_deal_status_unknown")
            Text(appText("Нужно сверить срок сделки.", "Килешеү ваҡытын тикшерергә кәрәк."), style = CanonCaption, color = CanonMuted)
        row.active?.let { Text(ownerBankOperationLabel(it.state), style = CanonCaption, color = CanonMuted) }
        if (row.refundableKop > 0) {
            Text(appText("Доступно к возврату", "Кире ҡайтарырға мөмкин") + " · " + kopToRub(row.refundableKop),
                style = CanonCaption, color = CanonMuted)
            AppButton(appText("Вернуть всю сумму", "Бөтә сумманы ҡайтарырға"),
                { onChoose(OwnerBankSelection(row, OwnerBankAction.Refund, row.refundableKop)) },
                enabled = !busy, style = AppButtonStyle.Secondary)
            if (editing) {
                val parsed = parseOwnerSettlementKop(amount, row.refundableKop)
                OutlinedTextField(amount, onAmount, label = { Text(appText("Сумма в рублях", "Һумдарҙа сумма")) },
                    modifier = Modifier.fillMaxWidth(), singleLine = true, enabled = !busy,
                    shape = CanonFieldShape, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal))
                AppButton(appText("Проверить сумму", "Сумманы тикшерергә"),
                    { if (parsed != null) onChoose(OwnerBankSelection(row, OwnerBankAction.Refund, parsed)) },
                    enabled = !busy && parsed != null, style = AppButtonStyle.Secondary)
            } else AppButton(appText("Вернуть часть", "Бер өлөшөн ҡайтарырға"), onEdit,
                enabled = !busy, style = AppButtonStyle.Secondary)
        }
        if (row.payableKop > 0 && payoutOn) AppButton(
            appText("Выплатить остаток", "Ҡалдыҡты түләргә") + " · " + kopToRub(row.payableKop),
            { onChoose(OwnerBankSelection(row, OwnerBankAction.Payout, row.payableKop)) },
            enabled = !busy, style = AppButtonStyle.Secondary,
        )
        if (row.canReauthorize) AppButton(appText("Подтвердить выплату заново", "Түләүҙе ҡабат раҫларға"),
            { onChoose(OwnerBankSelection(row, OwnerBankAction.Reauthorize, row.active?.amountKop)) },
            enabled = !busy, style = AppButtonStyle.Secondary)
        if (row.canCancelUnsent) AppButton(appText("Отменить неотправленную выплату", "Ебәрелмәгән түләүҙе кире алырға"),
            { onChoose(OwnerBankSelection(row, OwnerBankAction.Cancel, row.active?.amountKop)) },
            enabled = !busy, style = AppButtonStyle.Secondary)
    }
}

@Composable
private fun ownerBankOperationLabel(state: String): String = when (state) {
    "queued" -> appText("В очереди", "Сиратта")
    "pending" -> appText("Ждём подтверждения банка", "Банк раҫлауын көтәбеҙ")
    "succeeded" -> appText("Подтверждено банком", "Банк раҫланы")
    "canceled", "rejected" -> appText("Операция отменена", "Операция кире алынды")
    else -> appText("Проверяем исход", "Һөҙөмтәне тикшерәбеҙ")
}
