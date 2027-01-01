package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag

@Composable
internal fun RideLinkFailureDialog(
    tagPrefix: String,
    unavailable: Boolean,
    onClose: () -> Unit,
    onRetry: () -> Unit,
    recovery: @Composable ColumnScope.() -> Unit,
) {
    AlertDialog(
        modifier = Modifier.testTag("${tagPrefix}Failure"),
        onDismissRequest = onClose,
        shape = CanonCardShape,
        containerColor = CanonSurface,
        titleContentColor = CanonText,
        textContentColor = CanonMuted,
        title = {
            Text(if (unavailable) appText("Поездка недоступна", "Сәфәрҙе асып булмай")
                else appText("Не получилось открыть поездку", "Сәфәрҙе асып булманы"))
        },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
                Text(if (unavailable) appText("Поездка удалена или доступ к ней закрыт.", "Сәфәр юйылған йәки уға инеү рөхсәте юҡ.")
                    else appText("Проверь сеть и попробуй снова.", "Селтәрҙе тикшереп ҡабатла."))
                recovery()
            }
        },
        confirmButton = {
            if (unavailable) {
                TextButton(modifier = Modifier.testTag("${tagPrefix}Close"), onClick = onClose) {
                    Text(appText("Закрыть", "Ябыу"), color = CanonGreen2)
                }
            } else {
                TextButton(modifier = Modifier.testTag("${tagPrefix}Retry"), onClick = onRetry) {
                    Text(appText("Повторить", "Ҡабатлау"), color = CanonGreen2)
                }
            }
        },
        dismissButton = {
            if (!unavailable) {
                TextButton(modifier = Modifier.testTag("${tagPrefix}Close"), onClick = onClose) {
                    Text(appText("Закрыть", "Ябыу"), color = CanonMuted)
                }
            }
        },
    )
}
