package com.yuldash.app

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.SwapHoriz
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp

// ------------------------------ смена адреса: экран водителя ------------------------------
// Почему карточку нельзя пролистать. До сих пор водитель не получал по заказу НИ ОДНОГО
// уведомления: все пуши шли пассажиру, а он узнавал новости, переспрашивая сервер раз в пять
// секунд — и только пока держал экран открытым. За рулём он его не держит.
//
// А главное — маршрут он ведёт во ВНЕШНЕМ навигаторе. Мы запускаем его один раз, передав
// координаты, и связь на этом кончается: поменяется точка Б — навигатор об этом не узнает
// никогда. Поэтому «Понял» здесь не вежливость, а единственный момент, когда мы точно знаем,
// что человек видел новый адрес. И сразу за ним открываем навигатор заново — водитель за
// рулём, лишний тап это лишний взгляд в телефон вместо дороги.

/** Причины, по которым водитель может сойти с маршрута. Список закрытый: свободный текст
 *  никто не читает, а выбор из четырёх — это данные о том, что чинить. */
private data class DeclineReason(val code: String, val ru: String, val ba: String)

private val DECLINE_REASONS = listOf(
    DeclineReason("shift_end", "Заканчивается смена", "Сменам бөтә"),
    DeclineReason("out_of_zone", "Далеко от моей зоны", "Минең зонанан алыҫ"),
    DeclineReason("no_fuel", "Не хватит топлива", "Яғыулыҡ етмәй"),
    DeclineReason("other", "Другая причина", "Башҡа сәбәп"),
)

@Composable
internal fun DriverDestinationCard(
    order: com.yuldash.app.data.InstantOrderDto,
    onAck: () -> Unit,
    onAccept: () -> Unit,
    onDecline: (String) -> Unit,
) {
    val pending = order.hasPendingDestination
    val changed = order.destinationChanges > 0 && !order.destinationAck
    if (!pending && !changed) return

    // Сменился запрос или вместо отказа теперь доступно завершение — нужен новый тап.
    var askReason by remember(order.id, pending, order.pendingAskedAt, order.destinationChanges) {
        mutableStateOf(false)
    }

    Surface(color = CanonWarnBg, shape = CanonCardShape, modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(CanonSpace.md), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Row(verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                Icon(Icons.Default.SwapHoriz, contentDescription = null, tint = CanonWarn)
                Text(
                    if (pending) appText("Пассажир просит изменить маршрут",
                                         "Юлсы маршрутты үҙгәртеүҙе һорай")
                    else appText("Адрес изменился", "Адрес үҙгәрҙе"),
                    style = CanonBodyStrong, color = CanonText,
                )
            }

            val where = if (pending) order.pendingToText else order.toText
            if (where.isNotBlank()) Text(where, style = CanonBody, color = CanonText)

            val price = if (pending) order.pendingPrice else order.priceEstimate
            if (price > 0) {
                Text(
                    if (pending) appText("Станет $price ₽", "$price һум була")
                    else appText("Цена — $price ₽", "Хаҡ — $price һум"),
                    style = CanonBodyStrong, color = CanonText,
                )
            }

            // Крупная смена: объясняем, почему вообще спрашиваем. Пять часов за руль и
            // ночёвка в чужом городе — это не «поменял адрес», это другая работа.
            if (pending) {
                Text(
                    when (order.pendingReason) {
                        "zone" -> appText("Поездка станет междугородной — это другая работа, поэтому спрашиваем тебя.",
                                          "Сәфәр ҡалалар-ара була — был башҡа эш, шуға һинән һорайбыҙ.")
                        else -> appText("Цена вырастет втрое — решать тебе.",
                                        "Хаҡ өс тапҡырға арта — үҙең хәл ит.")
                    },
                    style = CanonMicro, color = CanonMuted,
                )
            }

            if (askReason) {
                Text(appText("Почему не сможешь?", "Ниңә бара алмайһың?"),
                     style = CanonCaption, color = CanonMuted)
                DECLINE_REASONS.forEach { r ->
                    Surface(
                        color = CanonSurface, shape = CanonItemShape,
                        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)
                            .clickable { askReason = false; onDecline(r.code) },
                    ) {
                        Box(Modifier.padding(horizontal = CanonSpace.md), contentAlignment = Alignment.CenterStart) {
                            Text(appText(r.ru, r.ba), style = CanonBody, color = CanonText)
                        }
                    }
                }
                TextButton(onClick = { askReason = false }) {
                    Text(appText("Назад", "Артҡа"), color = CanonMuted)
                }
            } else {
                Row(horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                    Button(
                        enabled = !pending || !order.pendingAskedAt.isNullOrBlank(),
                        onClick = { if (pending) onAccept() else onAck() },
                        colors = ButtonDefaults.buttonColors(containerColor = CanonGreen2),
                        modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                    ) {
                        Text(if (pending) appText("Согласен", "Риза") else appText("Понял", "Аңланым"),
                             style = CanonButton, color = CanonOnAccent)
                    }
                    OutlinedButton(
                        enabled = order.destinationDeclineAskedAt() != null,
                        onClick = { askReason = true },
                        modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                    ) {
                        Text(appText("Не смогу", "Бара алмайым"), style = CanonButton, color = CanonRed)
                    }
                }
                if (pending && order.pendingAskedAt.isNullOrBlank()) {
                    Text(appText("Ждём обновления маршрута", "Маршруттың яңырыуын көтәбеҙ"),
                        style = CanonCaption, color = CanonText)
                }
                // Отказ от НОВОГО маршрута не рвёт тот, на который человек соглашался.
                Text(
                    if (pending) appText("Откажешься — поедете по прежнему адресу за прежнюю цену.",
                                         "Баш тартһаң, элекке адрес буйынса элекке хаҡҡа барабыҙ.")
                    else appText("Не сможешь — поездка завершится здесь, деньги за проеденное твои.",
                                 "Бара алмаһаң, сәфәр ошонда тамамлана, үтелгән юл аҡсаһы һинеке."),
                    style = CanonMicro, color = CanonMuted,
                )
            }
        }
    }
}
