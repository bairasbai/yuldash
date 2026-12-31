package com.yuldash.app

import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import com.yuldash.app.data.InstantOrderDto

@Composable
internal fun taxiCancelFeeDetails(order: InstantOrderDto, amountKop: Int): String {
    val parts = order.cancelFeeParts?.takeIf { it.matches(amountKop) } ?: return ""
    val lines = mutableListOf<String>()
    if (parts.baseKop > 0) lines += appText("Подача", "Килеү") + " · " + formatTaxiKop(parts.baseKop)
    if (parts.pickupKop > 0) lines += appText("Дальняя подача", "Алыҫтан килеү") + " · " + formatTaxiKop(parts.pickupKop)
    if (parts.waitingKop > 0) lines += appText("Ожидание", "Көтөү") + " · " + formatTaxiKop(parts.waitingKop)
    return lines.joinToString("\n")
}

@Composable
internal fun taxiCancelWarning(order: InstantOrderDto, short: Boolean = false): String {
    val amount = formatTaxiKop(order.cancelFeeNowKop)
    val summary = appText(
        "Плата за отмену — $amount. Переведи водителю напрямую.",
        "Кире алыу өсөн түләү — $amount. Йөрөтөүсегә туранан күсер.",
    )
    val details = taxiCancelFeeDetails(order, order.cancelFeeNowKop)
    val warning = if (short) "" else appText(
        "Водитель уже приехал и ждёт. Частые платные отмены ставят такси на паузу.",
        "Йөрөтөүсе килде инде һәм көтә. Йыш түләүле кире алыуҙар таксиҙы паузаға ҡуя.",
    )
    return listOf(summary, details, warning).filter { it.isNotEmpty() }.joinToString("\n")
}

internal val InstantOrderDto.closedWithoutBoarding: Boolean
    get() = status == "cancelled" && cancelBy == "support" &&
        cancelReason == "boarding_dispute_no_trip" && cancelFeeKop == 0 && !noShow

@Composable
internal fun taxiCancelReceipt(order: InstantOrderDto): String {
    if (order.closedWithoutBoarding) return appText(
        "Поездка не состоялась. За отмену не начислено.",
        "Сәфәр булманы. Кире алған өсөн түләү иҫәпләнмәне.",
    )
    val lines = mutableListOf<String>()
    if (order.noShow) lines += appText(
        "Водитель ждал ${order.waitFreeMin}+ минут, но не дождался.",
        "Йөрөтөүсе ${order.waitFreeMin}+ минут көттө, тик көтөп еткермәне.",
    )
    val amount = order.cancelFeeKop
    if (amount > 0) {
        val fee = formatTaxiKop(amount)
        lines += appText("Переведи водителю $fee за отмену.", "Кире алыу өсөн йөрөтөүсегә $fee күсер.")
        lines += taxiCancelFeeDetails(order, amount)
    } else if (order.noShow) {
        lines += appText("Платы за отмену нет.", "Кире алыу бушлай.")
    } else if (order.cancelBy == "driver") {
        lines += appText("Водитель отменил. Попробуй заказать снова.", "Йөрөтөүсе баш тартты. Ҡабат заказ ит.")
    } else if (order.cancelBy == "passenger") {
        lines += appText("Ты отменил заказ — бесплатно.", "Һин заказды кире алдың — бушлай.")
    } else if (order.cancelBy == "system") {
        lines += appText("Заказ закрыт автоматически.", "Заказ автоматик ябылды.")
    } else {
        lines += appText("Не удалось уточнить, кто отменил заказ.", "Заказды кем кире алғанын асыҡлап булманы.")
    }
    if (order.noShow || amount > 0) lines += appText(
        "Частые такие отмены ставят такси на паузу.",
        "Йыш улай булһа — такси паузаға китә.",
    )
    return lines.filter { it.isNotEmpty() }.joinToString("\n")
}

@Composable
internal fun TripPaidCancelDialog(
    order: InstantOrderDto,
    onDismiss: () -> Unit,
    onConfirm: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = CanonSurface,
        title = {
            Text(appText("Отмена сейчас платная", "Хәҙер кире алыу түләүле"), style = CanonHeading, color = CanonText)
        },
        text = {
            Text(
                taxiCancelWarning(order),
                style = CanonCaption,
                color = CanonMuted,
            )
        },
        confirmButton = {
            TextButton(onClick = onConfirm) {
                Text(appText("Всё равно отменить", "Барыбер кире алыу"), style = CanonButton, color = CanonRed)
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text(appText("Я выхожу", "Мин сығам"), style = CanonButton, color = CanonGreen2)
            }
        },
    )
}
