package com.yuldash.app

import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.LocationOn
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.Map
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext

@Composable
internal fun BookingMeetingCard(
    contactUnlocked: Boolean,
    bookingExists: Boolean,
    exactPickup: String,
    pickupLat: Double?,
    pickupLng: Double?,
    isCurrent: () -> Boolean,
) {
    val context = LocalContext.current
    AppCard {
        Column(Modifier.padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
            TripInfoRow(
                if (contactUnlocked) Icons.Default.LocationOn else Icons.Default.Lock,
                appText("Место встречи", "Осрашыу урыны"),
                when {
                    contactUnlocked && exactPickup.isNotBlank() -> exactPickup
                    contactUnlocked -> appText("Уточни точку в чате", "Нөктәне чатта асыҡла")
                    bookingExists -> appText("Откроется после подтверждения водителем", "Йөрөтөүсе раҫлағас асыла")
                    else -> appText("Откроется после подтверждения поездки", "Сәфәр раҫланғас асыла")
                },
            )
            if (!contactUnlocked) {
                Text(
                    appText(
                        "Номер и точная геолокация скрыты до взаимного согласия.",
                        "Номер һәм теүәл геолокация ике яҡ ризалығына тиклем йәшерелгән.",
                    ),
                    color = CanonMuted,
                    fontSize = CanonMicro.fontSize,
                    lineHeight = CanonMicro.lineHeight,
                )
            }
            if (pickupLat != null && pickupLng != null) {
                val meet = appText("Место встречи", "Осрашыу урыны")
                AppButton(
                    text = appText("Открыть точку на карте", "Нөктәне картала асыу"),
                    onClick = {
                        if (!isCurrent()) return@AppButton
                        val uri = Uri.parse("geo:$pickupLat,$pickupLng?q=$pickupLat,$pickupLng(" + Uri.encode(meet) + ")")
                        runCatching { context.startActivity(Intent(Intent.ACTION_VIEW, uri)) }
                    },
                    style = AppButtonStyle.Secondary,
                    icon = Icons.Default.Map,
                )
            }
        }
    }
}
