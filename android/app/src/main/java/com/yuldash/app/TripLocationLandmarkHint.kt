package com.yuldash.app

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier

@Composable
internal fun TripLocationLandmarkHint(isCurrent: () -> Boolean, onChat: () -> Unit) {
    Column(Modifier.tripAuthorityDraw(isCurrent)) {
        Text(
            appText("Геопозиция неточная. Уточни ориентир в чате.", "Геопозиция теүәл түгел. Ориентирҙы чатта аныҡла."),
            style = CanonCaption,
            color = CanonMuted,
        )
        TextButton(onClick = { if (isCurrent()) onChat() }) {
            Text(appText("Открыть чат", "Чатты асырға"))
        }
    }
}
