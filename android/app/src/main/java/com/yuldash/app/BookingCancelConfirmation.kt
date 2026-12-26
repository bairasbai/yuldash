package com.yuldash.app

import androidx.compose.foundation.layout.heightIn
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

@Composable
internal fun BookingCancelConfirmation(onDismiss: () -> Unit, onCancelBooking: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(appText("Отменить бронь?", "Бронде кире алырғамы?")) },
        text = {
            Text(appText("Место освободится, а водитель получит уведомление.",
                "Урын бушаясаҡ, ә йөрөтөүсе хәбәр аласаҡ."))
        },
        confirmButton = {
            TextButton(
                onClick = {
                    onDismiss()
                    onCancelBooking()
                },
                modifier = Modifier.heightIn(min = 48.dp),
            ) {
                Text(appText("Да, отменить", "Эйе, кире алырға"), color = CanonRed, fontWeight = FontWeight.Bold)
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss, modifier = Modifier.heightIn(min = 48.dp)) {
                Text(appText("Оставить бронь", "Бронде ҡалдырырға"))
            }
        },
    )
}
