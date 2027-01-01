package com.yuldash.app

import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.text.font.FontWeight
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.taxiAssignment

/** Повторяем только чтение. Отсутствие назначения само по себе не исключает итог неявки. */
internal sealed interface DriverCancelCheck {
    data object Unknown : DriverCancelCheck
    data object Released : DriverCancelCheck
    data class Owned(val order: InstantOrderDto) : DriverCancelCheck
}

internal suspend fun checkDriverCancellation(orderId: Int, generation: Long): DriverCancelCheck {
    val assigned = ApiClient.taxiAssignment(generation).getOrElse { return DriverCancelCheck.Unknown }
    if (assigned != null && assigned != orderId) return DriverCancelCheck.Released
    val detail = ApiClient.getInstantOrder(orderId, generation, freshRead = true).getOrElse {
        return if (assigned == null && it is ApiException && it.status in setOf(403, 404)) {
            DriverCancelCheck.Released
        } else DriverCancelCheck.Unknown
    }
    if (!detail.matchesDriverTrip(orderId, ApiClient.myUserId())) return DriverCancelCheck.Unknown
    if (detail.isActive && assigned != orderId) return DriverCancelCheck.Unknown
    return DriverCancelCheck.Owned(detail)
}

@Composable
internal fun TaxiDriverCancellationDialog(
    noShow: Boolean,
    onboard: Boolean,
    enabled: Boolean,
    onDismiss: () -> Unit,
    onConfirm: () -> Unit,
    forOther: Boolean = false,
) {
    val title = if (noShow) appText("Пассажир не вышел?", "Пассажир сыҡманымы?")
        else appText("Отменить поездку?", "Сәфәрҙе кире алаһыңмы?")
    val explanation = when {
        noShow && forOther -> appText(
            "Заказ закроется. Заказчику зафиксируется плата за подачу. Уточни, успевает ли пассажир.",
            "Заказ ябыла. Заказсыға килеү хаҡы яҙыла. Пассажир өлгөрәме — шуны асыҡла.",
        )
        noShow -> appText(
            "Заказ закроется, пассажиру зафиксируется плата за подачу. Позвони ему перед этим — вдруг уже бежит.",
            "Заказ ябыла, пассажирға килеү хаҡы яҙыла. Тәүҙә шылтыратып ҡара — бәлки, йүгереп килә лә.",
        )
        onboard -> appText(
            "Пассажир уже в машине. Отменяй только если продолжать небезопасно; после этого открой спор или поддержку.",
            "Пассажир машинала инде. Дауам итеү хәүефле булһа ғына кире ал; һуңынан бәхәс йәки ярҙам ас.",
        )
        forOther -> appText(
            "Заказ закроется у тебя. Заказчик увидит отмену или продолжение поиска. " +
                "Если отменять принятые заказы часто, новые предложения могут на время приостановиться.",
            "Заказ һиндә ябыла. Заказсы заказдың кире алыныуын йәки машина эҙләүҙең дауам итеүен күрер. " +
                "Ҡабул ителгән заказҙарҙы йыш кире алһаң, яңы тәҡдимдәр бер аҙға килмәй торорға мөмкин.",
        )
        else -> appText(
            "Заказ закроется у тебя. Пассажир увидит отмену или продолжение поиска. " +
                "Если отменять принятые заказы часто, новые предложения могут на время приостановиться.",
            "Заказ һиндә ябыла. Пассажир заказдың кире алыныуын йәки машина эҙләүҙең дауам итеүен күрер. " +
                "Ҡабул ителгән заказҙарҙы йыш кире алһаң, яңы тәҡдимдәр бер аҙға килмәй торорға мөмкин.",
        )
    }
    val confirm = if (noShow) appText("Да, не вышел", "Эйе, сыҡманы")
        else appText("Отменить поездку", "Сәфәрҙе кире алыу")
    val dismiss = if (noShow) appText("Ещё подожду", "Тағы көтәм")
        else appText("Продолжить поездку", "Сәфәрҙе дауам итеү")
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = CanonSurface,
        title = { Text(title, color = CanonText, fontWeight = FontWeight.Bold) },
        text = { Text(explanation, color = CanonMuted, style = CanonCaption) },
        confirmButton = {
            TextButton(enabled = enabled, onClick = onConfirm) {
                Text(confirm, color = CanonRed, fontWeight = FontWeight.Bold)
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text(dismiss, color = CanonGreen2, fontWeight = FontWeight.Bold)
            }
        },
    )
}
