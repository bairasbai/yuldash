package com.yuldash.app

import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.BorderStroke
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
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AccessTime
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.InstantOrderDto

internal val InstantOrderDto.awaitingPickupCheck: Boolean
    get() = status == "arriving" && waitingStartedAt?.let(::isoUtcToEpochMs) == null

@Composable
internal fun taxiArrivalTitle(order: InstantOrderDto): String =
    if (order.awaitingPickupCheck) appText("Водитель отметил прибытие", "Йөрөтөүсе килеп етеүен билдәләне")
    else appText("Машина на месте", "Машина урынында")

@Composable
internal fun InstantRecordedWaiting(order: InstantOrderDto) {
    if (order.waitingFeeKop <= 0) return
    Text(
        "${appText("Ожидание", "Көтөү")} · ${formatTaxiKop(order.waitingFeeKop)}",
        style = CanonBody, color = CanonText,
    )
}

/** До конца бесплатного окна — таймер, затем ставка. Общий потолок знает только сервер. */
@Composable
internal fun InstantWaitingRow(order: InstantOrderDto, showRecordedWaiting: Boolean = true) {
    if (showRecordedWaiting) InstantRecordedWaiting(order)
    if (order.awaitingPickupCheck) {
        if (order.waitingFeeKop <= 0) {
            Text(appText("Ожидание пока бесплатно", "Көтөү әлегә бушлай"), style = CanonBody, color = CanonText)
        }
        return
    }
    val startMs = order.waitingStartedAt?.let { isoUtcToEpochMs(it) } ?: return
    val now by rememberNowMs()
    val elapsedSec = ((now - startMs) / 1000).coerceAtLeast(0)
    val freeSec = order.waitFreeMin * 60L
    val isFree = elapsedSec < freeSec
    val showRate = order.waitFeeRubPerMin > 0
    val accent by animateColorAsState(
        if (isFree) CanonGreen2 else if (showRate) CanonRed else CanonMuted,
        tween(CanonMotion.SLOW), label = "waitAccent",
    )
    // Доля бесплатного окна, что ещё осталась. Тикает раз в секунду — тянем плавно, чтобы
    // полоска ползла, а не дёргалась. Стартовое значение = реальный остаток (это обратный
    // отсчёт, а не «рост»: анимировать его с нуля было бы враньём).
    val freeLeftFraction = if (freeSec > 0) ((freeSec - elapsedSec).toFloat() / freeSec).coerceIn(0f, 1f) else 0f
    val freeProgress by animateFloatAsState(freeLeftFraction, tween(CanonMotion.TICK, easing = LinearEasing), label = "waitFree")
    Surface(shape = CanonItemShape, color = accent.copy(alpha = 0.08f), border = BorderStroke(1.dp, accent.copy(alpha = 0.4f))) {
        Column(
            Modifier.fillMaxWidth().padding(horizontal = CanonSpace.md, vertical = CanonSpace.sm),
            verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
        ) {
            Row(Modifier.fillMaxWidth().heightIn(min = 24.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(Icons.Default.AccessTime, contentDescription = null, tint = accent, modifier = Modifier.size(18.dp))
                Spacer(Modifier.width(CanonSpace.sm))
                if (isFree) {
                    val left = freeSec - elapsedSec
                    // Locale явно: без него в локалях с восточно-арабскими цифрами таймер
                    // рисуется чужими знаками. В остальных местах такси Locale уже указан.
                    val leftMmSs = String.format(java.util.Locale.US, "%d:%02d", left / 60, left % 60)
                    Text(
                        appText("Бесплатное ожидание $leftMmSs", "Бушлай көтөү $leftMmSs"),
                        color = CanonText, style = CanonBody, fontWeight = FontWeight.Bold,
                    )
                } else {
                    Text(
                        if (showRate) appText(
                            "Платное ожидание · +${order.waitFeeRubPerMin} ₽/мин",
                            "Түләүле көтөү · +${order.waitFeeRubPerMin} ₽/мин",
                        ) else appText("Ожидание", "Көтөү"),
                        color = CanonText, style = CanonBody, fontWeight = FontWeight.Bold,
                    )
                }
            }
            // Пока окно бесплатное — видно, СКОЛЬКО его осталось, без чтения цифр.
            if (isFree) {
                LinearProgressIndicator(
                    progress = { freeProgress },
                    modifier = Modifier.fillMaxWidth().height(4.dp).clip(CircleShape),
                    color = accent, trackColor = CanonBorder,
                )
            }
        }
    }
}
