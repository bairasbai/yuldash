package com.yuldash.app

import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import com.yuldash.app.data.InstantOrderDto

@Composable
internal fun ScheduledDeadline(order: InstantOrderDto, color: Color) {
    val deadline = order.scheduledPickupDeadline ?: return
    if (scheduledOrderTime(deadline) == null) return
    val time = formatDepart(deadline)
    val label = if (order.priceConsent != null) {
        appText("Новую цену можно принять до $time", "Яңы хаҡты $time ваҡытына тиклем ҡабул итеп була")
    } else appText("Поиск машины до $time", "Машина эҙләү $time ваҡытына тиклем")
    Text(label, style = CanonBody, color = color)
}
