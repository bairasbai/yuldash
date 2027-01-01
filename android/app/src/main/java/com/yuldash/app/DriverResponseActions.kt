package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Handshake
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import com.yuldash.app.data.ResponseDto

/** Согласие, встречная цена и отказ с доступной областью нажатия. */
@Composable
internal fun DriverResponseActions(
    r: ResponseDto,
    busy: Boolean,
    onAccept: (ResponseDto) -> Unit,
    onCounter: (ResponseDto) -> Unit,
    onDecline: (ResponseDto) -> Unit,
) {
    if (r.status != "offered" && !r.wheelchairVehicleUnconfirmed) return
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
