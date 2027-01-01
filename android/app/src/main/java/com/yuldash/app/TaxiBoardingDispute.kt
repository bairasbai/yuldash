package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.canDisputeBoarding
import com.yuldash.app.data.disputeBoarding
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/** Версии посадки, назначения и досрочной высадки опережают старые снимки onboard. */
internal fun InstantOrderDto.canReplaceTaxiOrder(current: InstantOrderDto?): Boolean =
    current != null && id == current.id && reassigns >= current.reassigns && (boardingRevision > current.boardingRevision ||
        (boardingRevision == current.boardingRevision && boardingDisputeId == current.boardingDisputeId &&
            (reassigns > current.reassigns || (earlyExit?.version ?: 0) >= (current.earlyExit?.version ?: 0)) &&
            (!current.boardingReviewed || boardingReviewed)))

internal class TaxiBoardingReview {
    var sending by mutableStateOf(false)
    var needsRead by mutableStateOf(false)
    var failed by mutableStateOf(false)
    val locked: Boolean get() = sending || needsRead
}

@Composable
internal fun rememberTaxiBoardingReview(order: InstantOrderDto?, generation: Long) =
    remember(order?.id, order?.boardingRevision, order?.boardingDisputeId, order?.boardingReviewed, generation) {
        TaxiBoardingReview()
    }

@Composable
internal fun TaxiBoardingStatus(id: Int) {
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        Text(
            appText("Разбор посадки открыт · №$id", "Ултырыу буйынса бәхәс асылды · №$id"),
            modifier = Modifier.fillMaxWidth(), style = CanonBodyStrong, color = CanonText,
        )
        Text(
            appText(
                "Поддержка проверяет отметку. Пока поездку нельзя завершить.",
                "Ярҙам хеҙмәте билдәне тикшерә. Әлегә сәфәрҙе тамамлап булмай.",
            ),
            modifier = Modifier.fillMaxWidth(), style = CanonCaption, color = CanonMutedStrong,
        )
    }
}

@Composable
internal fun TaxiBoardingAction(
    order: InstantOrderDto,
    generation: Long,
    review: TaxiBoardingReview,
    enabled: Boolean,
    current: () -> Boolean,
    onOrder: (InstantOrderDto) -> Unit,
) {
    if (!order.canDisputeBoarding) return
    val scope = rememberCoroutineScope()
    val latest by rememberUpdatedState(order)
    val isCurrent by rememberUpdatedState(current)
    val update by rememberUpdatedState(onOrder)
    fun ownsOrder() = scope.isActive && ApiClient.isCurrentSession(generation) && isCurrent() &&
        latest.id == order.id && latest.role == order.role && latest.canDisputeBoarding &&
        latest.boardingRevision == order.boardingRevision
    fun matches(reply: InstantOrderDto) = reply.canReplaceTaxiOrder(order) && reply.role == order.role &&
        (if (order.role == "driver") reply.matchesDriverTrip(order.id, ApiClient.myUserId())
        else reply.role == "passenger" && reply.passengerId == order.passengerId && (reply.isActive || reply.isTerminal))

    if (review.sending) {
        Text(appText("Проверяем заказ…", "Заказды тикшерәбеҙ…"), style = CanonCaption, color = CanonMutedStrong)
    } else if (review.failed) {
        Text(
            if (review.needsRead) appText(
                "Пока не удалось проверить, открыт ли разбор.", "Бәхәс асылғанмы икәнен әлегә тикшереп булманы.",
            )
            else appText("Разбор не открыт. Попробуй ещё раз.", "Бәхәс асылманы. Тағы бер тапҡыр һынап ҡара."),
            style = CanonCaption, color = CanonRed,
        )
    }
    AppButton(
        text = when {
            review.needsRead -> appText("Проверить заказ", "Заказды тикшерергә")
            else -> appText("Посадка отмечена ошибочно", "Ултырыу яңылыш билдәләнгән")
        },
        style = AppButtonStyle.Secondary,
        enabled = enabled && !review.sending,
        loading = review.sending,
        onClick = send@{
            if (!enabled || review.sending || !ownsOrder()) return@send
            review.sending = true
            review.failed = false
            scope.launch {
                try {
                    if (!review.needsRead) {
                        // Сворачивание шторки удаляет кнопку из композиции. Проверка живёт у заказа.
                        review.needsRead = true
                        val reply = ApiClient.disputeBoarding(order, generation).getOrNull()
                        if (!isActive || !ownsOrder()) return@launch
                        if (reply != null && matches(reply)) {
                            update(reply)
                            return@launch
                        }
                    }
                    // Ответ мог потеряться уже после записи. Повтор кнопки до сверки делает только GET.
                    val fresh = ApiClient.getInstantOrder(order.id, generation, freshRead = true).getOrNull()
                    if (!isActive || !ownsOrder()) return@launch
                    if (fresh != null && matches(fresh)) {
                        update(fresh)
                        review.needsRead = false
                    }
                    review.failed = review.needsRead || fresh?.canDisputeBoarding == true
                } finally {
                    review.sending = false
                }
            }
        },
    )
}
