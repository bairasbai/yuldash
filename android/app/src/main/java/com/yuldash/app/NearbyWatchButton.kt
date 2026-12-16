package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.listSaver
import androidx.compose.runtime.setValue
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.RouteWatchDto
import com.yuldash.app.data.createRouteWatch
import com.yuldash.app.data.deleteRouteWatch
import com.yuldash.app.data.getRouteWatches
import com.yuldash.app.data.matchesRequestedNotifyMode
import com.yuldash.app.data.routeWatchLocalDay
import com.yuldash.app.data.routeWatchOutcomeUnknown
import com.yuldash.app.data.routeWatchPlaceKey
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch

internal data class NearbyWatchRoute(val from: String?, val to: String?, val day: String?) {
    val hasPlaces: Boolean get() = !from.isNullOrBlank() && !to.isNullOrBlank()
}

internal class RouteWatchNavigation {
    private var pending: Pair<Long, NearbyWatchRoute>? = null
    private var current: Pair<Long, NearbyWatchRoute>? = null

    fun prepare(generation: Long, signedIn: Boolean, route: NearbyWatchRoute) {
        pending = if (signedIn) null else generation to route
        current = if (signedIn) generation to route else null
    }

    fun signedIn(generation: Long, resumeWatch: Boolean) {
        current = pending?.takeIf { resumeWatch && it.first + 1 == generation }?.let { generation to it.second }
        pending = null
    }

    fun prefill(generation: Long): NearbyWatchRoute? = current?.takeIf { it.first == generation }?.second
    fun clear() { current = null; pending = null }

    companion object {
        private val processScope = java.util.UUID.randomUUID().toString()
        val Saver = listSaver<RouteWatchNavigation, Any>(
            save = { state ->
                val (generation, route) = state.pending ?: state.current ?: return@listSaver emptyList()
                listOf(processScope, state.pending != null, generation, route.from.orEmpty(), route.to.orEmpty(), route.day.orEmpty())
            },
            restore = { saved -> RouteWatchNavigation().apply {
                if (saved.size == 6) {
                    val sameProcess = saved[0] == processScope
                    val pendingGuest = saved[1] == true
                    val restoreGuest = pendingGuest && !ApiClient.isLoggedIn()
                    if (!sameProcess && !restoreGuest) return@apply
                    val generation = if (sameProcess) saved[2] as Long else ApiClient.queueSessionGeneration()
                    val value = generation to NearbyWatchRoute(
                        (saved[3] as String).ifBlank { null }, (saved[4] as String).ifBlank { null }, (saved[5] as String).ifBlank { null },
                    )
                    if (pendingGuest) pending = value else current = value
                }
            } },
        )
    }
}

internal fun nearbyWatchRoute(
    from: Set<String>, to: Set<String>, focusFrom: String?, focusTo: String?, day: String?,
): NearbyWatchRoute = NearbyWatchRoute(
    if (from.isEmpty()) focusFrom else from.singleOrNull(),
    if (to.isEmpty()) focusTo else to.singleOrNull(),
    day,
)

internal fun matchingNearbyWatch(watches: List<RouteWatchDto>, route: NearbyWatchRoute, direction: String = "forward", confirmedId: Int? = null): RouteWatchDto? {
    if (!route.hasPlaces) return null
    val from = routeWatchPlaceKey(route.from.orEmpty())
    val to = routeWatchPlaceKey(route.to.orEmpty())
    return watches.filter {
        (confirmedId == null || it.id == confirmedId) && it.watchKind == "rides" && it.direction == direction &&
            routeWatchPlaceKey(it.fromCity) == from && routeWatchPlaceKey(it.toCity) == to &&
            (if (it.watchDate == null) route.day == null else routeWatchLocalDay(it.watchDate)?.let { day -> day == route.day } == true)
    }.minByOrNull { it.id }
}

internal sealed interface RouteWatchChange {
    data class Create(
        val route: NearbyWatchRoute,
        val direction: String,
        val confirmedId: Int? = null,
        val notifyOnce: Boolean? = null,
    ) : RouteWatchChange
    data class Remove(val id: Int) : RouteWatchChange
}

internal fun RouteWatchChange.confirmedIn(rows: List<RouteWatchDto>): Boolean = when (this) {
    is RouteWatchChange.Create ->
        matchingNearbyWatch(rows.filter { it.matchesRequestedNotifyMode(notifyOnce) }, route, direction, confirmedId) != null
    is RouteWatchChange.Remove -> rows.none { it.id == id }
}

@Composable
internal fun NearbyWatchButton(route: NearbyWatchRoute, owner: Long, accepts: () -> Boolean, onOpen: () -> Unit) {
    val follow = appText("Следить за маршрутом", "Маршрутты күҙәтергә")
    val canFollow = route.hasPlaces && validRouteWatchPlace(route.from.orEmpty().trim()) && validRouteWatchPlace(route.to.orEmpty().trim())
    if (!ApiClient.isLoggedIn() || !canFollow) {
        AppButton(follow, { if (accepts()) ApiClient.runIfUnchangedSession(owner, onOpen) },
            style = AppButtonStyle.Secondary, fillWidth = false)
        return
    }
    val scope = rememberCoroutineScope()
    var watch by remember(route, owner) { mutableStateOf<RouteWatchDto?>(null) }
    var busy by remember(route, owner) { mutableStateOf(false) }
    var status by remember(route, owner) { mutableStateOf("loading") }
    var error by remember(route, owner) { mutableStateOf<String?>(null) }
    var pending by remember(route, owner) { mutableStateOf<RouteWatchChange?>(null) }
    var refresh by remember(route, owner) { mutableIntStateOf(0) }
    val notConfirmed = appText("Изменение подписки не подтвердилось. Попробуй ещё раз.",
        "Яҙылыуҙың үҙгәреүе раҫланманы. Тағы бер тапҡыр ҡара.")
    val failedChange = appText("Не получилось изменить подписку. Попробуй ещё раз.",
        "Яҙылыуҙы үҙгәртеп булманы. Тағы бер тапҡыр ҡара.")

    LaunchedEffect(route, owner, refresh) {
        status = "loading"
        val result = ApiClient.getRouteWatches(expectedGeneration = owner)
        ensureActive()
        if (ApiClient.isCurrentSession(owner) && accepts()) {
            result.onSuccess { rows ->
                watch = matchingNearbyWatch(rows, route)
                val confirmed = pending?.confirmedIn(rows) != false
                error = notConfirmed.takeUnless { confirmed }
                pending = null
                status = "ready"
            }.onFailure { status = "error" }
        }
    }
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        val savedWatch = watch
        if (savedWatch != null && status == "ready") {
            val places = "${savedWatch.fromCity} → ${savedWatch.toCity}"
            val summary = if (savedWatch.notifiedOnce) {
                appText("Уже сообщили · $places", "Хәбәр ебәрелде · $places")
            } else {
                appText("Следим · $places", "Күҙәтәбеҙ · $places")
            }
            Text(summary, color = CanonMuted, style = CanonCaption)
        }
        if (status == "error") Text(
            appText("Не получилось проверить подписку.", "Яҙылыуҙы тикшереп булманы."),
            color = CanonRed, style = CanonCaption,
        )
        if (status == "ready") error?.let { Text(it, color = CanonRed, style = CanonCaption) }
        AppButton(
            text = when {
                status == "loading" -> appText("Проверяем подписку…", "Яҙылыуҙы тикшерәбеҙ…")
                status == "error" -> appText("Повторить", "Ҡабатлау")
                busy -> appText("Сохраняем…", "Һаҡлайбыҙ…")
                savedWatch?.notifiedOnce == true -> appText("Удалить подписку", "Яҙылыуҙы юйыу")
                watch != null -> appText("Не следить", "Күҙәтмәҫкә")
                else -> follow
            },
            onClick = click@{
                if (busy || status == "loading" || !accepts() || !ApiClient.isCurrentSession(owner)) return@click
                if (status == "error") { status = "loading"; refresh++; return@click }
                busy = true
                error = null
                scope.launch {
                    try {
                        if (!accepts() || !ApiClient.isCurrentSession(owner)) return@launch
                        val current = watch
                        val change: RouteWatchChange
                        val failure: Throwable?
                        if (current == null) {
                            val created = ApiClient.createRouteWatch(route.from.orEmpty().trim(), route.to.orEmpty().trim(),
                                watchDate = route.day?.let { "${it}T00:00:00" }, expectedGeneration = owner)
                            change = RouteWatchChange.Create(route, "forward", created.getOrNull())
                            failure = created.exceptionOrNull()
                        } else {
                            change = RouteWatchChange.Remove(current.id)
                            failure = ApiClient.deleteRouteWatch(current.id, expectedGeneration = owner).exceptionOrNull()
                        }
                        ensureActive()
                        if (!ApiClient.isCurrentSession(owner) || !accepts()) return@launch
                        if (failure == null || routeWatchOutcomeUnknown(failure) ||
                            (current != null && (failure as? ApiException)?.status == 404)) {
                            pending = change
                            status = "loading"
                            refresh++
                        } else {
                            error = serverText(failure) ?: failedChange
                        }
                    } finally {
                        busy = false
                    }
                }
            },
            style = AppButtonStyle.Secondary,
            loading = busy || status == "loading",
            fillWidth = false,
        )
        if (route.day != null && status == "ready" && savedWatch == null) {
            AppButton(
                text = appText("Настроить уведомления", "Хәбәрҙәрҙе көйләү"),
                onClick = { if (!busy && accepts()) ApiClient.runIfUnchangedSession(owner, onOpen) },
                enabled = !busy,
                style = AppButtonStyle.Secondary,
                fillWidth = false,
            )
        }
    }
}
