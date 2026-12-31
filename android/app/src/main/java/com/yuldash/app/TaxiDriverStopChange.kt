package com.yuldash.app

import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.InstantOrderDto

internal suspend fun submitDriverTaxiStop(
    shown: InstantOrderDto,
    driverSession: Long,
    isCurrent: () -> Boolean,
    onOrder: (InstantOrderDto) -> Unit,
    invalidateRevision: () -> Unit,
    onError: (String?) -> Unit,
    fallbackError: String,
) {
    if (!isCurrent()) return
    val result = shown.stopRevision?.let {
        ApiClient.setInstantStop(shown.id, !shown.standing, it, driverSession, shown.boardingRevision)
    }
    if (!isCurrent()) return

    val failure = result?.exceptionOrNull()
    if (result == null || (failure as? ApiException)?.status == 409) {
        // Не повторяем команду с отклонённой версией, если обновление тоже не удалось.
        invalidateRevision()
        onError(failure?.message ?: fallbackError)
        ApiClient.getInstantOrder(shown.id, driverSession, freshRead = true).onSuccess { refreshed ->
            if (isCurrent() && refreshed.canReplaceTaxiOrder(shown)) {
                onOrder(refreshed)
                if (failure == null && refreshed.stopRevision != null) onError(null)
            }
        }
    } else {
        result.onSuccess {
            if (it.canReplaceTaxiOrder(shown)) { onOrder(it); onError(null) } else onError(fallbackError)
        }
            .onFailure { onError((it as? ApiException)?.message ?: fallbackError) }
    }
}
