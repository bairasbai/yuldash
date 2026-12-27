package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import com.yuldash.app.data.AdminDebtDto
import com.yuldash.app.data.AdminDebtForgivenessPreview

internal class AdminForgivenessSelection(
    val snapshot: AdminPaymentRead.Ready<List<AdminDebtDto>>,
    val debt: AdminDebtDto,
) {
    var preview by mutableStateOf<AdminPaymentRead<AdminDebtForgivenessPreview>>(AdminPaymentRead.Loading)
    var reason by mutableStateOf("")
    var attempt by mutableIntStateOf(0)
}

@Composable
internal fun AdminForgiveGroupDialog(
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
