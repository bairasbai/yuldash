package com.yuldash.app

import android.content.SharedPreferences
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.produceState
import androidx.compose.runtime.snapshotFlow
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.NetworkMonitor
import com.yuldash.app.data.TaxiOrderAttempt
import com.yuldash.app.data.taxiAssignment
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withTimeoutOrNull

internal data class ColdTaxiDestination(val screen: Screen, val orderId: Int, val discovered: Boolean = false)
internal data class ColdTaxiRead(val destination: ColdTaxiDestination? = null, val retry: Boolean = false)

private fun Result<*>?.temporaryFailure(): Boolean {
    if (this == null) return true
    val error = exceptionOrNull() ?: return false
    return error is java.io.IOException || error is ApiException &&
        (error.status >= 500 || error.status == 408 || error.status == 429 || error.status <= 0)
}

internal fun InstantOrderDto.matchesDriverTrip(requestedId: Int, owner: Int?): Boolean =
    requestedId > 0 && id == requestedId && role == "driver" && owner != null && owner > 0 && driverId == owner &&
        (isActive || status == "done" || status == "cancelled")

/** Активная поездка имеет приоритет над выбранным результатом предзаказа. */
internal suspend fun restorePassengerTaxiOrder(generation: Long, selectedId: Int): Result<TaxiOrderAttempt.Delivery?> =
    ApiClient.restoreTaxiOrder(generation).mapCatching { current ->
        if (current != null || selectedId <= 0) return@mapCatching current
        val owner = checkNotNull(ApiClient.myUserId())
        val order = ApiClient.getInstantOrder(selectedId, generation, freshRead = true).getOrThrow()
        check(ApiClient.isCurrentSession(generation) && ApiClient.myUserId() == owner &&
            order.id == selectedId && order.role == "passenger" && (order.passengerId == null || order.passengerId == owner) &&
            scheduledOrderTime(order.scheduledAt) != null && (order.isSearching || order.isActive || order.isTerminal))
        TaxiOrderAttempt.Delivery(order)
    }

// Номер из старого входа не переносим. И сохранённый, и найденный номер подтверждаем деталями.
private suspend fun driverTrip(
    generation: Long, owner: Int, savedId: Int?, expectedOffer: Int? = null,
): ColdTaxiRead {
    val assignment = if (savedId == null) withTimeoutOrNull(BOOT_BUDGET_MS) {
        ApiClient.taxiAssignment(generation)
    } else null
    // У старого сервера нет /assignment. Только 404 позволяет проверить сохранённый ID напрямую.
    val legacy = (assignment?.exceptionOrNull() as? ApiException)?.status == 404
    if (expectedOffer != null && assignment?.isSuccess != true &&
        !(legacy && ApiClient.recoverableTaxiDriverOrder(generation) == expectedOffer)) return ColdTaxiRead(retry = true)
    // Назначение может ещё не появиться в момент тайм-аута POST.
    val id = savedId ?: assignment?.getOrNull() ?: expectedOffer ?: return ColdTaxiRead(retry = assignment.temporaryFailure())
    if (expectedOffer != null && id != expectedOffer) return ColdTaxiRead(retry = true)
    if (!ApiClient.isCurrentSession(generation)) return ColdTaxiRead()
    val detail = withTimeoutOrNull(BOOT_BUDGET_MS) {
        ApiClient.getInstantOrder(id, expectedGeneration = generation, freshRead = expectedOffer != null)
    }
    if (!ApiClient.isCurrentSession(generation)) return ColdTaxiRead()
    val order = detail?.getOrNull()
    if (order != null && order.matchesDriverTrip(id, owner) && order.isActive) {
        return ColdTaxiRead(ColdTaxiDestination(Screen.InstantDriverTrip, id, discovered = savedId == null))
    }
    val status = (detail?.exceptionOrNull() as? ApiException)?.status
    if (expectedOffer != null) {
        if (assignment?.getOrNull() == null &&
            (status == 403 || status == 404 || (order?.id == id && order.isTerminal))) {
            ApiClient.forgetTaxiDriverOrder(generation, id)
            return ColdTaxiRead()
        }
        return ColdTaxiRead(retry = true)
    }
    if (savedId != null && (status == 403 || status == 404 || order?.isTerminal == true ||
            (order?.isActive == true && order.driverId != null && order.driverId != owner))) {
        ApiClient.forgetTaxiDriverOrder(generation, savedId)
        // Только один переход от старого номера к актуальному назначению.
        return driverTrip(generation, owner, null)
    }
    return ColdTaxiRead(retry = detail.temporaryFailure() || order?.status == "offered")
}

/** Старую поездку сначала проверяем. Один и тот же оффер второй раз не принимаем. */
internal suspend fun reserveTaxiAcceptance(generation: Long, offerId: Int): Boolean {
    val previous = ApiClient.recoverableTaxiDriverOrder(generation)
    if (previous != null) {
        if (previous == offerId) return false
        val owner = ApiClient.myUserId() ?: return false
        val old = driverTrip(generation, owner, previous)
        if (old.destination != null || old.retry) return false
    }
    return ApiClient.rememberTaxiDriverOrder(generation, offerId, onlyIfEmpty = true)
}

/** После обрыва accept нет права открыть чужой оффер или повторить POST. */
internal suspend fun checkTaxiAcceptance(generation: Long, offerId: Int): ColdTaxiRead {
    val owner = ApiClient.myUserId()?.takeIf { it > 0 } ?: return ColdTaxiRead(retry = true)
    return driverTrip(generation, owner, savedId = null, expectedOffer = offerId)
}

internal suspend fun readColdTaxi(generation: Long, owner: Int, embeddedTaxi: Boolean): ColdTaxiRead {
    fun sameOwner() = owner > 0 && ApiClient.isCurrentSession(generation) && ApiClient.myUserId() == owner
    if (!sameOwner()) return ColdTaxiRead()
    val driver = driverTrip(generation, owner, ApiClient.recoverableTaxiDriverOrder(generation))
    if (!sameOwner()) return ColdTaxiRead()
    // Встроенное такси уже читает mine и само показывает повтор при потере связи.
    if (driver.destination != null || embeddedTaxi) return driver
    val orders = withTimeoutOrNull(BOOT_BUDGET_MS) {
        ApiClient.restoreTaxiOrder(generation)
    }
    if (!sameOwner()) return ColdTaxiRead()
    if (orders == null || orders.isFailure) return ColdTaxiRead(retry = driver.retry || orders.temporaryFailure())
    val order = orders.getOrNull()?.order ?: return driver
    if (order.role != "passenger" || order.id <= 0 ||
        (order.passengerId != null && order.passengerId != owner)) return ColdTaxiRead()
    return ColdTaxiRead(ColdTaxiDestination(Screen.InstantOrder, order.id))
}

/** Только в памяти текущей задачи Android. Смену конфигурации переживает, смерть процесса — нет. */
internal class TaxiRecovery : ViewModel() {
    private var coldRequested = false
    var pending by mutableStateOf<TaxiLaunch?>(null)
        private set

    fun requestCold() { coldRequested = true }

    fun sessionReady(prefs: SharedPreferences) {
        if (!coldRequested) return
        coldRequested = false
        pending = TaxiLaunch(ApiClient.queueSessionGeneration(), Screen.Home, HomeTab.Map, 0L, prefs)
    }

    fun afterLogin(vm: YuldashViewModel, generation: Long, prefs: SharedPreferences) {
        coldRequested = false
        val screen = vm.screen.value
        pending = if (screen == Screen.Home || screen == Screen.DriverCabinet) {
            TaxiLaunch(generation, screen, vm.startHomeTab.value, vm.privateNavigationRevision, prefs)
        } else null
    }

    fun cancel() {
        coldRequested = false
        pending = null
    }

    fun finish(launch: TaxiLaunch) {
        if (pending === launch) pending = null
    }
}

internal class TaxiLaunch(
    val generation: Long, val screen: Screen, val tab: HomeTab, val revision: Long,
    prefs: SharedPreferences,
) {
    val owner = ApiClient.myUserId() ?: 0
    val mode = prefs.getString("mode_last", null)
}

internal fun YuldashViewModel.canRestoreTaxi(launch: TaxiLaunch, recovery: TaxiRecovery): Boolean =
    recovery.pending === launch && launch.owner > 0 && ApiClient.isCurrentSession(launch.generation) &&
        ApiClient.myUserId() == launch.owner && screen.value == launch.screen && startHomeTab.value == launch.tab &&
        privateNavigationRevision == launch.revision && activeBookingId.value == null &&
        pendingScreenNavigation.value == null && pendingBookingNavigation.value == null &&
        pendingPublicRideNavigation.value == null

@Composable
internal fun rememberTaxiLaunchPending(
    vm: YuldashViewModel,
    prefs: SharedPreferences,
    recovery: TaxiRecovery,
    onDriverOrder: (Int) -> Unit,
): Boolean {
    val launch = recovery.pending ?: return false
    return key(launch) {
        val lifecycle = LocalLifecycleOwner.current.lifecycle
        produceState(initialValue = true) {
            val generation = launch.generation
            val owner = launch.owner
            val mode = launch.mode
            val network = Channel<Unit>(Channel.CONFLATED)
            val listener = NetworkMonitor.Listener { network.trySend(Unit) }
            try {
                snapshotFlow { vm.screen.value }.first { it != Screen.Splash }
                fun current() = isActive && vm.canRestoreTaxi(launch, recovery) &&
                    prefs.getString("mode_last", null) == mode
                if (!current()) return@produceState
                NetworkMonitor.subscribe(listener)
                var retried = false
                while (current()) {
                    lifecycle.currentStateFlow.first { it.isAtLeast(Lifecycle.State.RESUMED) }
                    if (!current()) break
                    val result = readColdTaxi(generation, owner, launch.screen == Screen.Home && mode == "taxi")
                    if (!current()) break
                    if (!lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) continue
                    val target = result.destination
                    if (target != null) {
                        if (target.discovered) {
                            ApiClient.rememberTaxiDriverOrder(generation, target.orderId, onlyIfEmpty = true)
                        }
                        ApiClient.runIfCurrentSession(generation) {
                            if (!current()) return@runIfCurrentSession
                            if (!lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) return@runIfCurrentSession
                            if (target.screen == Screen.InstantDriverTrip) {
                                val saved = ApiClient.recoverableTaxiDriverOrder(generation)
                                if (saved != target.orderId && (saved != null || !target.discovered)) return@runIfCurrentSession
                                onDriverOrder(target.orderId)
                            }
                            vm.screen.value = target.screen
                        }
                    }
                    if (!result.retry) break
                    // Сервер может вернуться без смены сети. После быстрого повтора отпускаем диалог.
                    if (retried) value = false
                    withTimeoutOrNull(if (retried) 30_000L else 3_000L) { network.receive() }
                    retried = true
                }
            } finally {
                // При пересоздании окна coroutine отменена, новая композиция продолжит эту же попытку.
                if (isActive) recovery.finish(launch)
                value = false
                NetworkMonitor.unsubscribe(listener)
                network.close()
            }
        }.value
    }
}
