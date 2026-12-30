package com.yuldash.app

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp

@Composable
internal fun IncidentPeaceDialog(
    isChildRestraint: Boolean,
    busy: Boolean,
    minimumTouchSize: Dp,
    onDismiss: () -> Unit,
    onConfirm: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = CanonSurface,
        shape = CanonCardShape,
        title = {
            Text(
                if (isChildRestraint) appText("Мы решили миром", "Тыныслыҡ менән хәл иттек")
                else appText("Закрыть спор миром?", "Бәхәсте тыныслыҡ менән ябырғамы?"),
                color = CanonText,
                fontWeight = FontWeight.Bold,
            )
        },
        text = {
            // Скролл на случай крупного системного шрифта: Material-диалог сам не прокручивает
            // и просто обрезал бы текст предупреждения.
            Column(Modifier.verticalScroll(rememberScrollState())) {
                Text(
                    if (isChildRestraint) childRestraintPeaceNotice() else appText(
                        "Спор закроется без последствий для второй стороны. Открыть его заново по этой же поездке будет нельзя.",
                        "Бәхәс икенсе яҡ өсөн эҙемтәһеҙ ябыла. Ошо сәфәр буйынса уны ҡабат асып булмаясаҡ.",
                    ),
                    color = CanonMuted,
                    fontSize = FairBody,
                    lineHeight = FairBodyLine,
                )
            }
        },
        confirmButton = {
            TextButton(
                enabled = !busy,
                modifier = Modifier.heightIn(min = minimumTouchSize),
                onClick = onConfirm,
            ) {
                Text(
                    appText("Да, решили миром", "Эйе, килештек"),
                    color = CanonGreen2,
                    fontWeight = FontWeight.Bold,
                    fontSize = FairBody,
                )
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss, modifier = Modifier.heightIn(min = minimumTouchSize)) {
                Text(appText("Отмена", "Кире алыу"), color = CanonMuted, fontSize = FairBody)
            }
        },
    )
}
