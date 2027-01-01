package com.yuldash.app

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.InstantOrderDto
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive

internal enum class TaxiQueueAction { Wait, Stop, Reorder }

/** Один владелец для кнопок и опроса. До подтверждения повтор разрешает только GET. */
internal class TaxiPassengerQueue(private val generation: Long) {
    var busy by mutableStateOf(false)
        private set
    var revision by mutableIntStateOf(0)
        private set
    var pending by mutableStateOf<TaxiQueueAction?>(null)
        private set
    var waitAck by mutableStateOf<String?>(null)
        private set
    var failure by mutableStateOf<TaxiQueueAction?>(null)
        private set

    private fun valid(fresh: InstantOrderDto, id: Int) =
        fresh.id == id && fresh.validQueueResult && fresh.role == "passenger" &&
            (fresh.passengerId == null || fresh.passengerId == ApiClient.myUserId())

    fun receive(fresh: InstantOrderDto, id: Int, publish: (InstantOrderDto?) -> Unit): Boolean {
        if (!valid(fresh, id)) return false
        val action = pending
        pending = null
        if (action != null) {
            failure = when {
                action == TaxiQueueAction.Wait && fresh.status == "expired" && !fresh.isWaitingQueue -> action
                action != TaxiQueueAction.Wait && fresh.isWaitingQueue -> action
                else -> null
            }
        }
        val reopen = action == TaxiQueueAction.Reorder && fresh.status == "cancelled" &&
            fresh.cancelBy == "passenger" && fresh.cancelFeeKop == 0 && !fresh.noShow
        publish(if (reopen) null else fresh)
        return true
    }

    suspend fun change(
        request: TaxiQueueAction,
        order: InstantOrderDto,
        current: () -> Boolean,
        publish: (InstantOrderDto?) -> Unit,
    ) {
        if (busy || !current() || !ApiClient.isCurrentSession(generation)) return
        val previous = pending
        val action = previous ?: request
        busy = true
        revision++
        pending = action
        failure = null
        waitAck = null
        try {
            val immediate = when {
                previous != null -> null
                action == TaxiQueueAction.Wait -> {
                    val reply = ApiClient.waitForDriver(order.id, generation).getOrNull()
                    val deadline = reply?.waitUntil?.let(::parseIsoUtcMillis)
                    if (reply != null && deadline != null && deadline > System.currentTimeMillis()) {
                        // Старый сервер возвращал только срок. Вложенный заказ проверяем целиком.
                        val snapshot = reply.order ?: order.copy(waitUntil = reply.waitUntil, validQueueResult = true)
                        snapshot.takeIf { valid(it, order.id) && it.status == "expired" &&
                            it.waitUntil?.let(::parseIsoUtcMillis) == deadline }
                    } else null
                }
                else -> ApiClient.instantCancel(
                    order.id, "changed_mind", generation, maxCancelFeeKop = 0, singleAttempt = true,
                    boardingRevision = order.boardingRevision,
                ).getOrNull()?.takeIf { it.status == "cancelled" && valid(it, order.id) }
            }
            currentCoroutineContext().ensureActive()
            if (!current() || !ApiClient.isCurrentSession(generation)) return
            val fresh = immediate ?: ApiClient.getInstantOrder(order.id, generation, freshRead = true).getOrNull()
            currentCoroutineContext().ensureActive()
            ApiClient.runIfCurrentSession(generation) {
                if (!current()) return@runIfCurrentSession
                if (fresh == null || !receive(fresh, order.id, publish)) failure = action
                else if (action == TaxiQueueAction.Wait && fresh.isWaitingQueue) waitAck = fresh.waitUntil
            }
        } finally {
            busy = false
            revision++
        }
    }
}
