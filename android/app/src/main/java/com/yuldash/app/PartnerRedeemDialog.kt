package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.yuldash.app.data.ApiClient

@Composable
internal fun RedeemDialog(onDismiss: () -> Unit, owner: BenefitOwner? = null) {
    val scope = rememberCoroutineScope()
    var code by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var result by remember { mutableStateOf<com.yuldash.app.data.RedeemResultDto?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    val errDefault = appText("Не получилось. Проверь код.", "Булманы. Кодты тикшер.")

    androidx.compose.material3.AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = CanonSurface,
        title = { Text(if (result == null) appText("Погасить код клиента", "Клиент кодын һүндереү") else appText("Скидка подтверждена", "Ташлама раҫланды"), color = CanonText, fontWeight = FontWeight.Bold) },
        text = {
            if (result != null) {
                val r = result!!
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Icon(Icons.Default.CheckCircle, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(28.dp))
                        Spacer(Modifier.width(8.dp))
                        Text(r.discountText, color = CanonGreen2, fontWeight = FontWeight.Bold, fontSize = 24.sp)
                    }
                    Text(r.couponTitle, color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp)
                    Text(appText("Клиент: ${r.customerName}", "Клиент: ${r.customerName}"), color = CanonMuted, fontSize = 14.sp)
                    Text(appText("Дай скидку клиенту.", "Клиентҡа ташлама бир."), color = CanonMuted, fontSize = 14.sp)
                }
            } else {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(appText("Введи код, который показал клиент.", "Клиент күрһәткән кодты индер."), color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp)
                    OutlinedTextField(
                        value = code, onValueChange = { code = it.uppercase() },
                        label = { Text(appText("Код купона", "Купон коды")) },
                        singleLine = true, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(14.dp),
                    )
                    if (err != null) Text(err ?: "", color = CanonRed, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                }
            }
        },
        confirmButton = {
            if (result != null) {
                TextButton(onClick = onDismiss) { Text(appText("Готово", "Әҙер"), color = CanonGreen2, fontWeight = FontWeight.Bold) }
            } else {
                TextButton(
                    onClick = {
                        if (busy || code.isBlank() || owner?.isCurrent() == false) return@TextButton
                        busy = true; err = null
                        launchBenefitOperation(scope, owner, { ApiClient.redeemCoupon(code.trim()) }) { reply ->
                            reply
                                .onSuccess { result = it }
                                .onFailure { err = (it as? com.yuldash.app.data.ApiException)?.message ?: errDefault }
                            busy = false
                        }
                    },
                    enabled = !busy && code.isNotBlank(),
                ) { Text(appText("Погасить", "Һүндереү"), color = CanonGreen2, fontWeight = FontWeight.Bold) }
            }
        },
        dismissButton = {
            if (result == null) TextButton(onClick = onDismiss) { Text(appText("Отмена", "Баш тартыу"), color = CanonMuted) }
        },
    )
}
