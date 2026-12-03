package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ReplacementRideCandidate
import com.yuldash.app.data.ReplacementRideState
import com.yuldash.app.data.ReplacementRides
import com.yuldash.app.data.getReplacementRides
import java.time.ZoneId
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

internal data class ReplacementRideActions(
    val openBooking: (Ride, RestoredGuestBooking, Long) -> Unit,
    val manualSearch: () -> Unit,
    val support: () -> Unit,
)

internal val LocalReplacementRideActions = compositionLocalOf<ReplacementRideActions?> { null }
private val replacementPickupZone = ZoneId.of("Asia/Yekaterinburg")

@Composable
internal fun rememberReplacementRideSearch(
    bookingId: Int?, generation: Long, isCurrent: () -> Boolean,
): ReplacementRideSearch? {
    if (bookingId == null) return null
    val actions = LocalReplacementRideActions.current ?: return null
    val session by ApiClient.sessionChanges.collectAsState()
    if (generation != session || !ApiClient.isCurrentSession(generation)) return null
    val parentCurrent by rememberUpdatedState(isCurrent)
    val latestActions by rememberUpdatedState(actions)
    val scope = rememberCoroutineScope()
    val search = remember(bookingId, generation) {
        ReplacementRideSearch(bookingId, generation, scope, { scope.isActive && parentCurrent() }, { latestActions })
    }
    LaunchedEffect(search, search.request) { search.load() }
    return search
}

internal class ReplacementRideSearch(
    private val bookingId: Int,
    private val generation: Long,
    private val scope: CoroutineScope,
    private val parentCurrent: () -> Boolean,
    private val actions: () -> ReplacementRideActions,
) {
    var result by mutableStateOf<Result<ReplacementRides>?>(null)
        private set
    var request by mutableIntStateOf(0)
        private set
    var opening by mutableStateOf<Int?>(null)
        private set
    var openFailed by mutableStateOf(false)
        private set
    val keepCancelledScreen get() = result?.getOrNull()?.state != ReplacementRideState.Unavailable

    private fun isCurrent() = ApiClient.isCurrentSession(generation) && parentCurrent()

    suspend fun load() {
        if (!isCurrent()) return
        val response = getReplacementRides(bookingId, generation)
        if (isCurrent()) result = response
    }

    fun retry() {
        if (!isCurrent() || opening != null) return
        openFailed = false
        result = null
        request++
    }

    fun open(candidate: ReplacementRideCandidate, seats: Int) {
        if (!isCurrent() || opening != null) return
        opening = candidate.rideId
        openFailed = false
        scope.launch {
            try {
                val ride = ApiClient.getRide(candidate.rideId, expectedGeneration = generation).getOrNull()?.toUiRide()
                if (!isCurrent()) return@launch
                val pickup = candidate.pickupStop.ifEmpty { ride?.from.orEmpty() }
                val dropoff = candidate.dropoffStop.ifEmpty { ride?.to.orEmpty() }
                if (ride == null || ride.id.toIntOrNull() != candidate.rideId ||
                    pickup != candidate.fromCity || dropoff != candidate.toCity ||
                    !segmentReady(ride, pickup, dropoff) || ride.boardingClosed ||
                    bookableSeats(ride, pickup, dropoff) < seats) {
                    openFailed = true
                    return@launch
                }
                val choices = RestoredGuestBooking(pickup, dropoff, seats, front = false, minor = false, review = null)
                ApiClient.runIfCurrentSession(generation) {
                    if (isCurrent()) actions().openBooking(ride, choices, generation)
                }
            } finally {
                if (isCurrent()) opening = null
            }
        }
    }

    fun manualSearch() { if (isCurrent()) actions().manualSearch() }
    fun support() { if (isCurrent()) actions().support() }
}

@Composable
internal fun ReplacementRidePanel(search: ReplacementRideSearch?) {
    if (search == null) return
    val result = search.result
    val replacement = result?.getOrNull()
    AnimatedVisibility(search.keepCancelledScreen) {
        AppCard(modifier = Modifier.padding(bottom = CanonSpace.sm).testTag("replacement-rides")) {
            Column(
                Modifier.fillMaxWidth().padding(CanonSpace.md).semantics { liveRegion = LiveRegionMode.Polite },
                verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
            ) {
                Text(appText("Другая поездка", "Башҡа сәфәр"), style = CanonBodyStrong, color = CanonText)
                when {
                    result == null -> {
                        Text(appText("Ищем подходящие поездки…", "Тап килгән сәфәрҙәрҙе эҙләйбеҙ…"), style = CanonBody, color = CanonMuted)
                        LinearProgressIndicator(modifier = Modifier.fillMaxWidth(), color = CanonGreen2)
                    }
                    result.isFailure -> {
                        Text(appText("Не удалось найти поездки. Попробуй ещё раз.", "Сәфәрҙәрҙе эҙләп булманы. Ҡабатлап ҡара."),
                            style = CanonBody, color = CanonText)
                        AppButton(appText("Повторить", "Ҡабатларға"), search::retry, style = AppButtonStyle.Secondary)
                    }
                    replacement?.state == ReplacementRideState.UnknownPickup ->
                        Text(appText("Не удалось уточнить участок или время посадки. Поищи поездку вручную.",
                            "Маршрут участкаһын йәки ултырыу ваҡытын асыҡлап булманы. Сәфәрҙе үҙең эҙләп ҡара."),
                            style = CanonBody, color = CanonText)
                    replacement?.state == ReplacementRideState.Ready ->
                        ReplacementRideOptions(search, replacement)
                }
                if (result != null && search.keepCancelledScreen) {
                    AppButton(appText("Искать вручную", "Үҙең эҙләү"), search::manualSearch, style = AppButtonStyle.Secondary)
                    AppButton(appText("Поддержка", "Ярҙам"), search::support, style = AppButtonStyle.Secondary)
                }
            }
        }
    }
}

@Composable
private fun ReplacementRideOptions(search: ReplacementRideSearch, replacement: ReplacementRides) {
    if (replacement.items.isEmpty()) {
        Text(appText("Подходящих машин сейчас нет", "Әле тап килгән машиналар юҡ"),
            style = CanonBody, color = CanonText)
        return
    }
    if (search.openFailed) {
        Text(appText("Не удалось открыть поездку. Обнови список и выбери снова.",
            "Сәфәрҙе асып булманы. Исемлекте яңырт та яңынан һайла."), style = CanonBody, color = CanonText)
        AppButton(appText("Обновить список", "Исемлекте яңыртырға"), search::retry, style = AppButtonStyle.Secondary)
    }
    replacement.items.forEach { candidate ->
        val pickup = candidate.pickupAt.atZone(replacementPickupZone)
        val time = formatRideDeparture(pickup.toLocalDate(), pickup.toLocalTime())
        AppButton(
            text = "${candidate.fromCity} → ${candidate.toCity}\n" + appText("Посадка в $time по Уфе", "Өфө буйынса ултырыу ваҡыты $time"),
            onClick = { search.open(candidate, replacement.seats) },
            modifier = Modifier.testTag("replacement-ride-${candidate.rideId}"),
            style = AppButtonStyle.Secondary,
            enabled = search.opening == null,
            loading = search.opening == candidate.rideId,
        )
    }
}

@Composable
internal fun CancelledPassengerOptions(
    bookingId: Int, generation: Long, isCurrent: () -> Boolean, replacement: ReplacementRideSearch?,
) {
    ReplacementRidePanel(replacement)
    CancelledPassengerStatusRecoveryCard(bookingId, generation, isCurrent)
}

internal fun replacementRideActions(
    vm: YuldashViewModel, search: () -> Unit, navigate: (Screen) -> Unit, resetBookingStatus: () -> Unit,
) = LocalReplacementRideActions provides ReplacementRideActions(
    openBooking = { ride, choices, generation -> vm.openReplacementBooking(ride, choices, generation, resetBookingStatus) },
    manualSearch = { vm.navigateLocally(search) },
    support = { vm.navigateLocally { navigate(Screen.SupportTickets) } },
)

internal fun YuldashViewModel.openReplacementBooking(
    ride: Ride, choices: RestoredGuestBooking, generation: Long, resetBookingStatus: () -> Unit,
) {
    val rideId = ride.id.toIntOrNull() ?: return
    navigateLocally {
        selectedRide.value = ride
        resetBookingStatus()
        activeBookingId.value = null
        activeDriverBookingId.value = null
        activeTrip.value = null
        openGuestBooking.value = OpenGuestBooking(rideId, generation, privateNavigationRevision, choices)
        navHistory.removeAll { it == Screen.Booking || it.contentScreen() == Screen.ActiveTrip }
        navPopping.value = true
        screen.value = Screen.Booking
    }
}
