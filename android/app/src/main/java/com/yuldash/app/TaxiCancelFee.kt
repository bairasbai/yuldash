package com.yuldash.app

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
