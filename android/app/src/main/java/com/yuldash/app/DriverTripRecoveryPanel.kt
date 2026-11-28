package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import com.yuldash.app.data.DriverCurrentOrder
import com.yuldash.app.data.InstantOrderDto

@Composable
internal fun DriverTripRecoveryPanel(
    result: DriverCurrentOrder<InstantOrderDto>?,
    onCheck: (Int?) -> Unit,
) {
    if (result == DriverCurrentOrder.None) return
    val message = when (result) {
        is DriverCurrentOrder.Active -> appText("Активная поездка", "Әүҙем сәфәр")
        DriverCurrentOrder.Conflict ->
            appText("Найдено несколько активных поездок", "Бер нисә әүҙем сәфәр табылды")
        null -> appText("Проверяем активную поездку", "Әүҙем сәфәрҙе тикшерәбеҙ")
        else -> appText("Не удалось проверить активную поездку", "Әүҙем сәфәрҙе тикшереп булманы")
    }
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
        Text(message, color = CanonText)
        if (result is DriverCurrentOrder.Active) {
            AppButton(
                text = appText("Вернуться в поездку", "Сәфәргә ҡайтыу"),
                onClick = { onCheck(result.order.id) },
            )
        } else if (result != null) {
            AppButton(text = appText("Повторить", "Ҡабатлау"), onClick = { onCheck(null) })
        }
    }
}
