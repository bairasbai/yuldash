package com.yuldash.app

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material.icons.filled.Star
import androidx.compose.material3.Icon
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.InstantOrderDto

@Composable
internal fun InstantOfferPassengerTrust(order: InstantOrderDto) {
    val rating = order.passengerRating
    // Рейтинг принадлежит аккаунту заказчика, не человеку, за которого заказали.
    val headline = when {
        order.forOther -> appText("Заказ для другого человека", "Икенсе кеше өсөн заказ")
        rating != null -> {
            val stars = String.format(java.util.Locale.US, "%.1f", rating).replace('.', ',')
            appText("Пассажир ★ $stars", "Пассажир ★ $stars")
        }
        else -> appText("Пассажир · новичок", "Пассажир · яңы юлсы")
    }
    val detail = if (order.passengerTrips > 0) {
        appText("${order.passengerTrips} завершённых поездок", "${order.passengerTrips} тамамланған сәфәр")
    } else appText("Первая поездка в Юлдаш", "Юлдашта тәүге сәфәр")
    Surface(
        color = CanonSurface,
        shape = CanonItemShape,
        border = BorderStroke(1.dp, CanonGold.copy(alpha = 0.45f)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            Modifier.fillMaxWidth().padding(CanonSpace.md),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Surface(shape = CircleShape, color = CanonGold.copy(alpha = 0.14f), modifier = Modifier.size(46.dp)) {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Icon(if (order.forOther) Icons.Default.Person else Icons.Default.Shield, contentDescription = null, tint = CanonGoldInk,
                        modifier = Modifier.size(24.dp))
                }
            }
            Spacer(Modifier.width(CanonSpace.sm))
            Column(Modifier.weight(1f)) {
                Text(headline, style = CanonBody, color = CanonText, fontWeight = FontWeight.Bold)
                if (!order.forOther) Text(detail, style = CanonMicro, color = CanonMutedStrong)
            }
            if (!order.forOther) Icon(Icons.Default.Star, contentDescription = appText("Рейтинг пассажира", "Пассажир рейтингы"),
                tint = CanonGold, modifier = Modifier.size(24.dp))
        }
    }
}
