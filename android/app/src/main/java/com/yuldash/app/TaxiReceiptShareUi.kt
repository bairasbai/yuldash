package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBackIosNew
import androidx.compose.material.icons.filled.IosShare
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.key
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import com.yuldash.app.data.InstantReceiptDto

internal class TaxiReceiptSharePreview(val receipt: InstantReceiptDto, val text: String)

@Composable
internal fun rememberTaxiReceiptShareText(receipt: InstantReceiptDto?): String? {
    val shareTitle = appText("Юлдаш · Чек за поездку", "Юлдаш · Сәфәр чегы")
    val shareAmount = appText("Сумма", "Сумма")
    val shareDriver = appText("Водитель", "Йөрөтөүсе")
    val sharePayment = receipt?.let { taxiPayMethodLabel(it.paymentMethod) }.orEmpty()
    val shareOrder = receipt?.let { appText("Заказ № ${it.orderId}", "Заказ № ${it.orderId}") }.orEmpty()
    return receipt?.let { r ->
        remember(r, shareTitle, shareAmount, shareDriver, shareOrder, sharePayment) {
            buildString {
                appendLine(shareTitle)
                appendLine(shareOrder)
                appendLine("${r.fromText.ifBlank { "—" }} → ${r.toText.ifBlank { "—" }}")
                appendLine(formatDepart(r.doneAt))
                appendLine("$shareAmount: ${kopToRub(r.amountKop)} · $sharePayment")
                if (r.driverName.isNotBlank()) appendLine("$shareDriver: ${r.driverName}")
            }
        }
    }
}

@Composable
internal fun TaxiReceiptShareDialog(
    preview: TaxiReceiptSharePreview,
    shareError: String?,
    shareChooser: String,
    onClose: () -> Unit,
    confirmShare: (String, (String) -> Unit) -> Unit,
) {
    val context = LocalContext.current
    val sendError = appText("Не удалось открыть меню отправки.", "Ебәреү менюһын асып булманы.")
    val copyError = appText("Не удалось скопировать чек.", "Чекте күсереп булманы.")
    key(preview) {
        AlertDialog(
            onDismissRequest = { onClose() },
            containerColor = CanonSurface,
            shape = CanonCardShape,
            title = { Text(shareChooser, style = CanonHeading, color = CanonText) },
            text = {
                Column(
                    modifier = Modifier.verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
                ) {
                    Text(preview.text, style = CanonBody, color = CanonText)
                    TextButton(onClick = { confirmShare(copyError) { copySensitive(context, it) } }) {
                        Text(appText("Копировать", "Күсереү"), style = CanonBodyStrong, color = CanonGreen2)
                    }
                    shareError?.let { Text(it, style = CanonBody, color = CanonText) }
                }
            },
            dismissButton = {
                TextButton(onClick = { onClose() }) {
                    Text(appText("Закрыть", "Ябыу"), style = CanonBody, color = CanonMuted)
                }
            },
            confirmButton = {
                TextButton(onClick = { confirmShare(sendError) { shareRide(context, it, shareChooser) } }) {
                    Text(appText("Отправить", "Ебәреү"), style = CanonBodyStrong, color = CanonGreen2)
                }
            },
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun TaxiReceiptTopBar(onBack: () -> Unit, onShare: (() -> Unit)?) {
    TopAppBar(
        title = {
            Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                Text(appText("Детали поездки", "Сәфәр ентеклектәре"), style = CanonHeading, color = CanonText)
            }
        },
        navigationIcon = {
            IconButton(onClick = onBack) {
                Icon(Icons.Default.ArrowBackIosNew, contentDescription = appText("Назад", "Артҡа"), tint = CanonText)
            }
        },
        actions = {
            IconButton(onClick = { onShare?.invoke() }, enabled = onShare != null) {
                Icon(
                    Icons.Default.IosShare,
                    contentDescription = appText("Поделиться чеком", "Чек менән бүлешеү"),
                    tint = if (onShare != null) CanonText else CanonMuted,
                )
            }
        },
        colors = TopAppBarDefaults.topAppBarColors(containerColor = CanonBg),
    )
}
