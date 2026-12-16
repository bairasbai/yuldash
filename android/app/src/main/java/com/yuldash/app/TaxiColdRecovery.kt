package com.yuldash.app

import android.content.Context
import android.content.SharedPreferences
import androidx.compose.runtime.Composable
import androidx.compose.runtime.key
import androidx.compose.runtime.produceState
import androidx.compose.runtime.snapshotFlow
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.NetworkMonitor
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

// Номер из старого входа не переносим. И сохранённый, и найденный номер подтверждаем деталями.
private suspend fun driverTrip(generation: Long, owner: Int, savedId: Int?): ColdTaxiRead {
    val assignment = if (savedId == null) withTimeoutOrNull(BOOT_BUDGET_MS) {
        ApiClient.taxiAssignment(generation)
    } else null
    val id = savedId ?: assignment?.getOrNull() ?: return ColdTaxiRead(retry = assignment.temporaryFailure())
    if (!ApiClient.isCurrentSession(generation)) return ColdTaxiRead()
    val detail = withTimeoutOrNull(BOOT_BUDGET_MS) {
        ApiClient.getInstantOrder(id, expectedGeneration = generation)
    }
    if (!ApiClient.isCurrentSession(generation)) return ColdTaxiRead()
    val order = detail?.getOrNull()
    if (order != null && order.id == id && order.role == "driver" && order.driverId == owner && order.isActive) {
        return ColdTaxiRead(ColdTaxiDestination(Screen.InstantDriverTrip, id, discovered = savedId == null))
    }
    val status = (detail?.exceptionOrNull() as? ApiException)?.status
    if (savedId != null && (status == 403 || status == 404 || order?.isTerminal == true ||
            (order?.isActive == true && order.driverId != null && order.driverId != owner))) {
        ApiClient.forgetTaxiDriverOrder(generation, savedId)
        // Только один переход от старого номера к актуальному назначению.
        return driverTrip(generation, owner, null)
    }
    return ColdTaxiRead(retry = detail.temporaryFailure() || order?.status == "offered")
}

internal suspend fun readColdTaxi(generation: Long, owner: Int, embeddedTaxi: Boolean): ColdTaxiRead {
    fun sameOwner() = owner > 0 && ApiClient.isCurrentSession(generation) && ApiClient.myUserId() == owner
    if (!sameOwner()) return ColdTaxiRead()
    val driver = driverTrip(generation, owner, ApiClient.recoverableTaxiDriverOrder(generation))
    if (!sameOwner()) return ColdTaxiRead()
    // Встроенное такси уже читает mine и само показывает повтор при потере связи.
    if (driver.destination != null || embeddedTaxi) return driver
    val orders = withTimeoutOrNull(BOOT_BUDGET_MS) {
        ApiClient.getMyInstantOrders(expectedGeneration = generation, activeFirst = true)
    }
    if (!sameOwner()) return ColdTaxiRead()
    val list = orders?.getOrNull() ?: return ColdTaxiRead(retry = driver.retry || orders.temporaryFailure())
    val order = list.firstOrNull { it.isActive || it.isSearching || (it.isTerminal && it.isWaitingQueue) }
        ?: return driver
    if (order.role != "passenger" || order.id <= 0 ||
        (order.passengerId != null && order.passengerId != owner)) return ColdTaxiRead()
    return ColdTaxiRead(ColdTaxiDestination(Screen.InstantOrder, order.id))
}

/** Живёт только в этом окне. После входа отсчитываем касания и навигацию заново. */
internal class TaxiLaunch private constructor(
    val generation: Long, val screen: Screen, val tab: HomeTab, val revision: Long,
    val untouched: () -> Boolean,
) {
    companion object {
        fun cold(untouched: () -> Boolean) =
            TaxiLaunch(ApiClient.queueSessionGeneration(), Screen.Home, HomeTab.Map, 0L, untouched)

        fun afterLogin(vm: YuldashViewModel, generation: Long, context: Context): TaxiLaunch? {
            val screen = vm.screen.value
            if (screen != Screen.Home && screen != Screen.DriverCabinet) return null
            val activity = context.findActivity() as? MainActivity
            val input = activity?.navigationInput
            return TaxiLaunch(generation, screen, vm.startHomeTab.value, vm.privateNavigationRevision) {
                activity?.navigationInput == input
            }
        }
    }
}

internal fun YuldashViewModel.canRestoreTaxi(launch: TaxiLaunch, owner: Int): Boolean =
    owner > 0 && ApiClient.isCurrentSession(launch.generation) && ApiClient.myUserId() == owner &&
        launch.untouched() && screen.value == launch.screen && startHomeTab.value == launch.tab &&
        privateNavigationRevision == launch.revision && activeBookingId.value == null &&
        pendingScreenNavigation.value == null && pendingBookingNavigation.value == null &&
        pendingPublicRideNavigation.value == null

@Composable
internal fun rememberTaxiLaunchPending(
    vm: YuldashViewModel,
    prefs: SharedPreferences,
    launch: TaxiLaunch,
    onDriverOrder: (Int) -> Unit,
): Boolean = key(launch) {
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    produceState(initialValue = true) {
        val generation = launch.generation
        val owner = ApiClient.myUserId() ?: 0
        val mode = prefs.getString("mode_last", null)
        val network = Channel<Unit>(Channel.CONFLATED)
        val listener = NetworkMonitor.Listener { network.trySend(Unit) }
        try {
            snapshotFlow { vm.screen.value }.first { it != Screen.Splash }
            fun current() = isActive && vm.canRestoreTaxi(launch, owner) &&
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
            value = false
            NetworkMonitor.unsubscribe(listener)
            network.close()
        }
    }.value
}
