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
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.ReplacementRideCandidate
import com.yuldash.app.data.ReplacementRideState
import com.yuldash.app.data.ReplacementRides
import com.yuldash.app.data.createReplacementSupport
import com.yuldash.app.data.getReplacementRides
import java.time.ZoneId
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

internal data class ReplacementRideActions(
    val openBooking: (Ride, RestoredGuestBooking, Long) -> Unit,
    val manualSearch: () -> Unit,
    val support: (Int?) -> Unit,
)

internal val LocalReplacementRideActions = compositionLocalOf<ReplacementRideActions?> { null }
private val replacementPickupZone = ZoneId.of("Asia/Yekaterinburg")
internal enum class ReplacementSupportRequest { Idle, Sending, Failed }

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
    var supportRequest by mutableStateOf(ReplacementSupportRequest.Idle)
        private set
    val keepCancelledScreen: Boolean
        get() {
            val replacement = result?.getOrNull() ?: return true
            return replacement.state != ReplacementRideState.Unavailable || replacement.supportTicketId != null
        }

    private fun isCurrent() = ApiClient.isCurrentSession(generation) && parentCurrent()

    suspend fun load() {
        if (!isCurrent()) return
        val response = getReplacementRides(bookingId, generation)
        ApiClient.runIfCurrentSession(generation) {
            if (parentCurrent()) result = response
        }
    }

    fun retry() {
        if (!isCurrent() || opening != null || supportRequest == ReplacementSupportRequest.Sending) return
        openFailed = false
        supportRequest = ReplacementSupportRequest.Idle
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

    fun support() {
        ApiClient.runIfCurrentSession(generation) {
            if (parentCurrent()) actions().support(result?.getOrNull()?.supportTicketId)
        }
    }

    fun createSupport() {
        if (!isCurrent() || supportRequest == ReplacementSupportRequest.Sending) return
        val replacement = result?.getOrNull()?.takeIf { it.canCreateSupportTicket } ?: return
        supportRequest = ReplacementSupportRequest.Sending
        scope.launch {
            val response = createReplacementSupport(bookingId, generation)
            ApiClient.runIfCurrentSession(generation) {
                if (!parentCurrent()) return@runIfCurrentSession
                supportRequest = ReplacementSupportRequest.Idle
                response.onSuccess { ticketId ->
                    result = Result.success(replacement.copy(supportTicketId = ticketId, canCreateSupportTicket = false))
                }.onFailure { error ->
                    if (error is ApiException && error.status == 409 && error.detailCode == "replacement_support_unavailable") retry()
                    else supportRequest = ReplacementSupportRequest.Failed
                }
            }
        }
    }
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
                    ReplacementSupportAction(search, replacement)
                }
            }
        }
    }
}

@Composable
private fun ReplacementSupportAction(search: ReplacementRideSearch, replacement: ReplacementRides?) {
    val ticketId = replacement?.supportTicketId
    val sending = search.supportRequest == ReplacementSupportRequest.Sending
    if (sending) {
        Text(appText("Создаём обращение…", "Мөрәжәғәт булдырабыҙ…"), style = CanonBody, color = CanonMuted)
    }
    val text = when {
        ticketId != null -> appText("Открыть обращение №$ticketId", "№$ticketId мөрәжәғәтте асыу")
        replacement?.canCreateSupportTicket != true -> appText("Поддержка", "Ярҙам")
        search.supportRequest == ReplacementSupportRequest.Failed -> {
            Text(appText("Не удалось создать обращение. Попробуй ещё раз.",
                "Мөрәжәғәт булдырып булманы. Тағы бер тапҡыр ҡара."), style = CanonBody, color = CanonText)
            appText("Повторить отправку", "Ебәреүҙе ҡабатларға")
        }
        else -> appText("Создать обращение", "Мөрәжәғәт булдырыу")
    }
    val action = if (replacement?.canCreateSupportTicket == true) search::createSupport else search::support
    AppButton(text, action, style = AppButtonStyle.Secondary, loading = sending)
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
    support = { ticketId ->
        vm.navigateLocally {
            if (ticketId == null) navigate(Screen.SupportTickets) else {
                vm.supportTicketId.value = ticketId
                navigate(Screen.SupportTicket)
            }
        }
    },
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
