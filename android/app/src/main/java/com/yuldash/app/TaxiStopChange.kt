package com.yuldash.app

import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.TaxiStop
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

private class StopProposal(val stops: List<TaxiStop>, val previous: Int, val total: Int)

@Composable
internal fun rememberStopChange(
    order: InstantOrderDto,
    generation: Long,
    isCurrent: () -> Boolean,
    onBusy: (Boolean) -> Unit,
): (List<TaxiStop>, List<TaxiStop>) -> Unit {
    val scope = rememberCoroutineScope()
    val latest by rememberUpdatedState(order)
    val parent by rememberUpdatedState(isCurrent)
    var busy by remember { mutableStateOf(false) }
    var pending by remember(order.id, order.stops, order.passengerPayKop, order.boardingRevision) { mutableStateOf<StopProposal?>(null) }
    var failure by remember(order.id) { mutableStateOf<String?>(null) }
    val failed = appText("Проверь маршрут и повтори, если остановки не изменились.",
        "Маршрутты тикшер. Туҡталыштар үҙгәрмәһә, ҡабатла.")
    val changed = appText("Цена изменилась. Выбери остановку ещё раз для нового расчёта.",
        "Хаҡ үҙгәрҙе. Яңынан иҫәпләү өсөн туҡталышты тағы һайла.")
    fun current() = scope.isActive && parent() && ApiClient.isCurrentSession(generation) &&
        latest.boardingRevision == order.boardingRevision && latest.boardingDisputeId == null &&
        latest.id == order.id && latest.role == "passenger" && latest.stops == order.stops &&
        latest.passengerPayKop == order.passengerPayKop &&
        latest.status in setOf("accepted", "arriving", "onboard")

    fun submit(stops: List<TaxiStop>, approved: StopProposal? = null) {
        if (busy || !current() || pending !== approved) return
        pending = null
        busy = true
        onBusy(true)
        scope.launch {
            try {
                if (!current()) return@launch
                val limit = if (approved == null) {
                    val quote = ApiClient.setWaypoints(order.id, stops, generation)
                    if (!current()) return@launch
                    val total = quote.getOrNull()?.totalKop
                    if (total == null) {
                        failure = failed
                        return@launch
                    }
                    if (total > order.passengerPayKop) {
                        pending = StopProposal(stops, order.passengerPayKop, total)
                        return@launch
                    }
                    total
                } else approved.total
                ApiClient.setWaypoints(order.id, stops, generation, limit, order.boardingRevision).onFailure {
                    if (current()) failure = if (it is ApiException && it.status == 409 &&
                        it.detailCode == "price_changed") changed else failed
                }
            } finally {
                busy = false
                onBusy(false)
            }
        }
    }
    pending?.let { proposal ->
        val previous = formatTaxiKop(proposal.previous)
        val total = formatTaxiKop(proposal.total)
        AlertDialog(
            containerColor = CanonSurface,
            onDismissRequest = { pending = null },
            title = { Text(appText("Изменить остановки?", "Туҡталыштарҙы үҙгәртергәме?"), color = CanonText) },
            text = { Text(appText("Было $previous → станет $total. Ожидание оплачивается отдельно.",
                "$previous ине → $total була. Көтөү өсөн айырым түләнә."), color = CanonText) },
            confirmButton = {
                TextButton(onClick = { submit(proposal.stops, proposal) }) {
                    Text(appText("Согласиться на $total", "$total хаҡына ризалашырға"), color = CanonGreen2)
                }
            },
            dismissButton = {
                TextButton(onClick = { pending = null }) {
                    Text(appText("Отмена", "Кире алыу"), color = CanonText)
                }
            },
        )
    }
    failure?.let { message ->
        AlertDialog(
            containerColor = CanonSurface,
            onDismissRequest = { failure = null },
            text = { Text(message, color = CanonText) },
            confirmButton = {
                TextButton(onClick = { failure = null }) {
                    Text(appText("Понятно", "Аңлашылды"), color = CanonText)
                }
            },
        )
    }
    return { stops, expected -> if (expected == latest.stops) submit(stops) }
}
