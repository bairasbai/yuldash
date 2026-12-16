package com.yuldash.app

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Person
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.Icon
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.material.icons.filled.Close
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * Тихая подсказка, когда салон опустел: попутчики вышли, человек остался один на один
 * с водителем.
 *
 * Откуда взялось: история на 849 голосов (r/india) — приставания начались ровно после высадки
 * второй пассажирки. Женщина доплатила сверху и промолчала, лишь бы доехать без конфликта.
 * SOS в такой момент не жмут: он ощущается как «поднять шум из-за слов».
 *
 * Поэтому здесь НЕТ тревоги: спокойный факт и одно действие. Ни пуша, ни звука, ни красного
 * цвета — иначе подсказка сама становится источником страха. Водителю она не видна и
 * обвинением не является: поделиться поездкой — обычная вещь, а не сигнал недоверия.
 */
@Composable
internal fun AlonePassengerHint(
    onShare: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Surface(modifier = modifier.fillMaxWidth(), color = CanonMint, shape = CanonCardShape) {
        Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
            Icon(Icons.Default.Person, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(24.dp))
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(
                    appText("Попутчики вышли — пассажир остался с водителем",
                        "Юлдаштар төштө — юлсы йөрөтөүсе менән ҡалды"),
                    color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp,
                )
                Text(
                    appText("Можно отправить близкому ссылку на поездку.",
                        "Яҡыныңа сәфәр һылтанмаһын ебәрергә була."),
                    color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp,
                )
            }
            Spacer(Modifier.width(8.dp))
            FilledTonalButton(onClick = onShare, shape = RoundedCornerShape(14.dp)) {
                Text(appText("Отправить", "Ебәрергә"), fontWeight = FontWeight.Bold)
            }
        }
    }
}

/** Строка «Поделиться поездкой с близким» — открывает шит выбора контакта. */
@Composable
internal fun ShareTripRow(
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Card(colors = CardDefaults.cardColors(containerColor = CanonSurface), shape = CanonItemShape, elevation = CardDefaults.cardElevation(defaultElevation = CanonDepth.card)) {
        Row(
            modifier.fillMaxWidth().clickable { onClick() }.padding(16.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Surface(color = CanonMint, shape = CircleShape) {
                Icon(Icons.Default.Person, contentDescription = null, tint = CanonGreen2, modifier = Modifier.padding(8.dp).size(22.dp))
            }
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f)) {
                Text(appText("Поделиться поездкой с близким", "Сәфәрҙе яҡының менән уртаҡлашыу"), fontWeight = FontWeight.Bold)
                Text(appText("Близкий будет видеть статус поездки", "Яҡының сәфәр хәлен күреп торор"), color = CanonMuted, fontSize = 14.sp)
            }
            Icon(Icons.Default.KeyboardArrowRight, contentDescription = null, tint = CanonMuted)
        }
    }
}

/** Список активных live-ссылок поездки с кнопкой «Отозвать» (приватность B7c). */
@Composable
internal fun ActiveSharesList(
    shares: List<Pair<com.yuldash.app.data.TripShareDto, String>>,
    enabled: Boolean = true,
    onRevoke: (com.yuldash.app.data.TripShareDto) -> Unit,
) {
    if (shares.isEmpty()) return
    Spacer(Modifier.height(12.dp))
    Text(
        appText("Активные ссылки", "Әүҙем һылтанмалар"),
        color = CanonMuted, fontSize = 14.sp, fontWeight = FontWeight.Bold,
    )
    Spacer(Modifier.height(4.dp))
    shares.forEach { (share, name) ->
        Row(
            Modifier.fillMaxWidth().padding(vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(Icons.Default.Person, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(18.dp))
            Spacer(Modifier.width(8.dp))
            Text(name, color = CanonText, fontSize = 14.sp, fontWeight = FontWeight.Medium, modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
            TextButton(
                onClick = { onRevoke(share) },
                enabled = enabled,
                modifier = Modifier.heightIn(min = 48.dp),
            ) {
                Icon(Icons.Default.Close, contentDescription = appText("Отозвать ссылку", "Һылтанманы кире алыу"), tint = CanonRed, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(4.dp))
                Text(appText("Отозвать", "Кире алыу"), color = CanonRed, fontWeight = FontWeight.Bold, fontSize = 14.sp)
            }
        }
    }
}
