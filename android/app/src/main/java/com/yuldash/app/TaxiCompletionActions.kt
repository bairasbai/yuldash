package com.yuldash.app

import androidx.compose.runtime.Composable
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.key
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.InstantOrderDto
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

// Во время AnimatedContent уходящий экран виден, но уже не владеет командами.
internal val LocalTaxiCompletionActive = compositionLocalOf<(Int) -> Boolean> { { true } }

internal class TaxiCompletionActions(
    private val scope: CoroutineScope,
    private val generation: Long,
    private val ownsOrder: () -> Boolean,
) {
    private var navigationRevision = 0L

    private fun active() = scope.isActive &&
        ApiClient.queueSessionGeneration() == generation && ownsOrder()

    fun leave(navigate: () -> Unit) {
        if (!active()) return
        navigationRevision++
        navigate()
    }

    fun request(
        send: suspend () -> Result<Unit>,
        onFinished: () -> Unit,
        publish: (Result<Unit>) -> Unit,
    ) {
        val revision = navigationRevision
        scope.launch {
            try {
                if (!active() || revision != navigationRevision) return@launch
                val result = send()
                if (active() && revision == navigationRevision) publish(result)
            } finally {
                onFinished()
            }
        }
    }
}

@Composable
internal fun TaxiCompletionContent(
    order: InstantOrderDto,
    generation: Long,
    ownsOrder: () -> Boolean,
    content: @Composable (TaxiCompletionActions) -> Unit,
) {
    key(generation, order.id, order.myStars, order.canRate) {
        val current = rememberUpdatedState(ownsOrder)
        val currentScreen = rememberUpdatedState(LocalTaxiCompletionActive.current)
        val homeTab = rememberUpdatedState(LocalHomeTabActionGate.current)
        val scope = rememberCoroutineScope()
        content(remember {
            TaxiCompletionActions(scope, generation) {
                current.value() && currentScreen.value(order.id) && homeTab.value.isCurrent()
            }
        })
    }
}
