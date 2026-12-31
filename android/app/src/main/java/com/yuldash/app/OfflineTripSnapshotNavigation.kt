package com.yuldash.app

import androidx.compose.runtime.*
import com.yuldash.app.data.*
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.isActive

internal fun YuldashViewModel.openOfflineTrip(saved: OfflineTripSnapshot, revision: Long) {
    if (privateNavigationRevision != revision || !OfflineTripSnapshots.current(saved.owner)) return
    selectedRide.value = bookingLinkStubRide(saved.bookingId)
    activeBookingId.value = saved.bookingId
    activeTrip.value = null; activeDriverBookingId.value = null
    offlineTripSnapshot.value = OfflineTripSnapshotMode(saved, revision)
    screen.value = Screen.ActiveTrip
}

internal suspend fun restoreBookingSnapshotOrStub(
    vm: YuldashViewModel, bookingId: Int?, requested: Screen, session: Long, restoreScope: CoroutineScope,
    onRestored: (TripStateDto?) -> Unit,
) {
    fun isCurrentRestore() = restoreScope.isActive && vm.screen.value == requested &&
        vm.activeBookingId.value == bookingId && vm.selectedRide.value == null && vm.activeTrip.value == null && vm.offlineTripSnapshot.value == null &&
        ApiClient.isCurrentSession(session)
    var restored = false
    if (bookingId != null) restored = restoreBookingSnapshotNavigation(vm, bookingId, requested,
        vm.privateNavigationRevision, session, ::isCurrentRestore, onRestored)
    if (!restored && isCurrentRestore()) {
        if (bookingId != null) vm.selectedRide.value = bookingLinkStubRide(bookingId) else vm.screen.value = Screen.Home
    }
}

internal suspend fun restoreBookingSnapshotNavigation(
    vm: YuldashViewModel, bookingId: Int, requested: Screen, revision: Long, session: Long,
    isCurrent: () -> Boolean, onRestored: (TripStateDto?) -> Unit,
): Boolean {
    val read = readBookingNavigation(bookingId)
    if (!isCurrent()) return false
    var restored = false
    ApiClient.runIfCurrentSession(session) {
        if (!isCurrent() || vm.privateNavigationRevision != revision) return@runIfCurrentSession
        val state = read.live.getOrNull()
        if (state != null && (state.status !in setOf("confirmed", "onboard") || OfflineTripSnapshots.allowsLive(bookingId))) {
            vm.offlineTripSnapshot.value = null
            if (requested == Screen.TripChat && vm.isInboxTripChat(bookingId, revision) &&
                state.status in setOf("done", "cancelled") && state.role in setOf("driver", "passenger")) {
                // Restore the destination only. Its current session must still authorize the history.
                vm.selectedRide.value = bookingLinkStubRide(bookingId)
            } else {
                val target = vm.applyBookingLink(bookingId, state.role, state.status, false, state.cancelledInTransit)
                if (requested.contentScreen() == Screen.ActiveTrip && target == Screen.Booking && state.role == "passenger" &&
                    bookingStatusAllowsActiveTrip(state.status)) vm.screen.value = requested
            }
            onRestored(state); restored = true
        } else read.saved?.let { saved -> vm.openOfflineTrip(saved, revision); restored = true }
    }
    return restored
}

/** One mount boundary for every active/chat entry. Saved screen/ride/TripPass are only candidates. */
@Composable internal fun GuardedActiveTripDestination(
    vm: YuldashViewModel, session: Long, contacts: List<TrustedContact>, terminalHint: ActiveTripTerminalHint?, chatOpen: Boolean?,
    onBack: () -> Unit, onTripEnd: () -> Unit, onSos: () -> Unit, onSupport: () -> Unit,
    onTrustedContacts: () -> Unit, onTripStopped: () -> Unit, onOpenReceipt: (Int) -> Unit, currentReceiptBookingId: () -> Int,
    onOpenDetourIncident: (Int) -> Unit = {},
    onUnverifiedSos: (() -> Unit)? = null,
) {
    val owner by OfflineTripSnapshots.owner.collectAsState()
    val version by OfflineTripSnapshots.version.collectAsState()
    val booking = vm.activeBookingId.value
    val revision by vm.privateNavigationRevisions.collectAsState()
    val fromInbox = chatOpen == true && vm.isInboxTripChat(booking, revision)
    val detourReport = remember(booking, session, revision, owner) {
        booking?.takeIf { it > 0 }?.let { AgreedDetourReportState(it, session) }
    }
    val pending = vm.pendingBookingNavigation.value != null || vm.pendingScreenNavigation.value != null || vm.pendingPublicRideNavigation.value != null
    val ride = vm.selectedRide.value
    val initialTerminalContext = remember(owner, booking, session) { ride to revision }
    var confirmedTerminalContext by remember(owner, booking, session, ride, revision) { mutableStateOf(false) }
    var inboxTerminal by remember(owner, booking, session, ride, revision) { mutableStateOf<SnapshotTerminal?>(null) }
    var inboxCleanupTerminal by remember(owner, booking, session, ride, revision) { mutableStateOf<SnapshotTerminal?>(null) }
    val scope = rememberCoroutineScope()
    val navigation = remember(owner, booking, session, revision) { TripNavigationReadGate() }
    var retry by remember(owner, booking, revision) { mutableIntStateOf(0) }
    var loading by remember(owner, booking, revision) { mutableStateOf(true) }
    var failure by remember(owner, booking, revision) { mutableStateOf<Throwable?>(null) }
    var unavailable by remember(owner, booking, revision) { mutableStateOf(false) }
    var recoveryRole by remember(owner, booking, session, revision) { mutableStateOf(terminalHint?.role.orEmpty()) }
    fun currentIdentity(): Boolean = scope.isActive && !pending && vm.pendingBookingNavigation.value == null &&
        vm.pendingScreenNavigation.value == null && vm.pendingPublicRideNavigation.value == null &&
        vm.activeBookingId.value == booking && vm.selectedRide.value == ride && vm.privateNavigationRevision == revision &&
        ApiClient.isCurrentSession(session) && OfflineTripSnapshots.currentOwner() == owner
    fun currentLive() = currentIdentity() && vm.screen.value.contentScreen() == Screen.ActiveTrip
    val currentCancellationRoute by rememberUpdatedState({ currentLive() && recoveryRole != "driver" })
    // Hiding the passport may unmount its content during an explicitly confirmed command.
    val cancellationWork = remember(owner, booking, session, revision, scope) {
        TripCancellationWork(scope, onJunctionResolved = { loading = true; retry++ }) { currentCancellationRoute() }
    }
    AgreedDetourReportDialog(detourReport, ::currentLive, onOpenDetourIncident)
    fun currentReceipt(id: Int) = id > 0 && id == booking && currentIdentity() &&
        (vm.screen.value.contentScreen() == Screen.ActiveTrip ||
            (vm.screen.value == Screen.TripReceipt && currentReceiptBookingId() in listOf(0, id)))
    LaunchedEffect(owner, booking, ride, revision, pending, retry) {
        val id = booking ?: return@LaunchedEffect
        if (!currentLive() || !navigation.isOpen) return@LaunchedEffect
        loading = true; failure = null; unavailable = false; inboxTerminal = null
        val read = readBookingNavigation(id, navigation)
        if (!currentLive() || !navigation.isOpen) return@LaunchedEffect
        val state = read.live.getOrNull()
        state?.role?.takeIf { it.isNotBlank() }?.let { recoveryRole = it }
        val error = read.live.exceptionOrNull()
        if (state?.status in setOf("done", "cancelled")) confirmedTerminalContext = true
        if (fromInbox && state != null) {
            inboxCleanupTerminal = OfflineTripSnapshots.terminal(id)?.takeIf {
                it.owner == owner && it.role == state.role && it.status == state.status
            }
        }
        if (state != null && state.status == "pending") {
            vm.applyBookingLink(id, state.role, state.status, false); loading = false; return@LaunchedEffect
        }
        if (read.saved != null) {
            vm.openOfflineTrip(read.saved, revision); unavailable = true
        } else if (error == null || error is java.io.IOException || (error is ApiException && error.status in 500..599)) {
            val details = OfflineTripSnapshotHooks.details(id, session, navigation)
            if (!currentLive() || !navigation.isOpen) return@LaunchedEffect
            details.getOrNull()?.role?.takeIf { it.isNotBlank() }?.let { recoveryRole = it }
            failure = details.exceptionOrNull() ?: error
            if (details.getOrNull()?.status in setOf("done", "cancelled")) confirmedTerminalContext = true
            if (fromInbox) {
                inboxTerminal = details.getOrNull()?.let { details ->
                    OfflineTripSnapshots.terminal(id)?.takeIf {
                        it.owner == owner && it.role == details.role && it.status == details.status
                    }
                }
                inboxTerminal?.let { inboxCleanupTerminal = it }
            }
        } else failure = error
        if (read.live.isSuccess) vm.offlineTripSnapshot.value = null
        if (OfflineTripSnapshots.allowsLive(id) && !unavailable) {
            if (fromInbox) vm.forgetInboxTripChat()
            vm.activeTrip.value = vm.selectedRide.value.currentBookingMapRide(id)
            vm.activeDriverBookingId.value = id.takeIf { state?.role == "driver" || OfflineTripSnapshots.projection(id)?.details?.role == "driver" }
        } else if (OfflineTripSnapshots.terminal(id) == null) {
            vm.activeTrip.value = null
            if (failure == null && vm.offlineTripSnapshot.value == null) failure = IllegalStateException("Fresh trip authority unavailable")
        }
        loading = false
    }
    val mode = vm.offlineTripSnapshot.value
    LaunchedEffect(version, ride, booking, mode, loading) {
        if (navigation.isOpen && currentLive() && !loading && mode == null && booking != null && OfflineTripSnapshots.allowsLive(booking)) vm.activeTrip.value = ride.currentBookingMapRide(booking)
    }
    val requestedFallback = booking?.let(OfflineTripSnapshots::warmFallback)
    LaunchedEffect(version, requestedFallback, revision) {
        if (navigation.isOpen && requestedFallback != null && currentLive() && vm.offlineTripSnapshot.value == null) vm.openOfflineTrip(requestedFallback, revision)
    }
    if (mode != null && mode.snapshot.bookingId == booking) {
        OfflineActiveTripSnapshot(mode, { currentLive() && vm.offlineTripSnapshot.value === mode && mode.revision == revision },
            onRetry = { if (navigation.isOpen && currentLive()) { OfflineTripSnapshots.dismissFallback(mode.snapshot.bookingId); vm.offlineTripSnapshot.value = null; retry++ } },
            onBack = { if (currentLive()) vm.navigateLocally(onBack) }, navigation = navigation)
        return
    }
    val observedTerminal = booking?.let(OfflineTripSnapshots::terminal)
    val cleanupTerminal = inboxCleanupTerminal
    if (fromInbox && booking != null && cleanupTerminal != null && currentLive()) {
        InboxTripTerminalCleanup(booking, session, cleanupTerminal) { if (currentLive()) onBack() }
    }
    val terminal = observedTerminal?.takeIf {
        if (fromInbox) !loading && inboxTerminal == it
        else confirmedTerminalContext || initialTerminalContext == (ride to revision)
    }
    // A terminal from another navigation publication needs one fresh read in THIS destination.
    var terminalProbeStarted by remember(observedTerminal, ride, revision) { mutableStateOf(false) }
    LaunchedEffect(observedTerminal, ride, revision, loading) {
        if (!fromInbox && observedTerminal != null && terminal == null && !terminalProbeStarted && currentLive() && !loading) {
            terminalProbeStarted = true
            retry++
        }
    }
    val live = booking == null || version.let { currentLive() && !loading && !unavailable && OfflineTripSnapshots.allowsLive(booking) }
    fun retryUnverifiedTrip() {
        if (navigation.isOpen && currentLive() && !loading && booking != null && !OfflineTripSnapshots.allowsLive(booking)) {
            loading = true
            retry++
        }
    }
    fun canOpenInboxRoadsideHelp(): Boolean {
        val error = failure
        return fromInbox && !loading && cleanupTerminal?.isPassengerRoadsideCancellation() == true &&
            (error is java.io.IOException || error is ApiException && error.status in 500..599) &&
            booking != null && OfflineTripSnapshots.terminal(booking) == cleanupTerminal &&
            currentLive() && vm.screen.value == Screen.TripChat && vm.isInboxTripChat(booking, revision)
    }
    if (!live && terminal == null) {
        ActiveTripUnverifiedScreen(loading, failure ?: IllegalStateException("Fresh trip authority unavailable"),
            onRetry = ::retryUnverifiedTrip, onBack = { if (currentLive()) onBack() },
            onUnverifiedSos = onUnverifiedSos?.let { action -> { if (currentLive()) action() } },
            passengerStatus = if (canOpenInboxRoadsideHelp()) { {
                InboxTripDetailsButton { if (canOpenInboxRoadsideHelp()) vm.showTripChat(false) }
            } } else null,
            cancellationRecovery = {
                booking?.let { id ->
                    ActiveTripCancellationRecovery(session, id, { recoveryRole }, ::currentLive, cancellationWork) {
                        if (navigation.isOpen && currentLive()) {
                            loading = true
                            retry++
                        }
                    }
                    val offlineFailure = failure
                    if (!loading && recoveryRole != "passenger" &&
                        (offlineFailure is java.io.IOException || offlineFailure is ApiException && offlineFailure.status in 500..599)) {
                        OfflineControlCallRecovery(id, session, { navigation.isOpen && currentLive() }, ::retryUnverifiedTrip)
                    }
                }
            })
        return
    }
    val capturedTerminal = terminal
    fun canDraw() = currentLive() && (if (capturedTerminal != null) OfflineTripSnapshots.terminal(requireNotNull(booking)) == capturedTerminal
        else booking == null || OfflineTripSnapshots.allowsLive(booking))
    if (fromInbox && booking != null && capturedTerminal != null) {
        fun currentInbox() = canDraw() && vm.screen.value == Screen.TripChat &&
            vm.isInboxTripChat(booking, revision) && navigation.isOpen
        TripAuthorityContent(::currentInbox) {
            InboxTripHistory(booking, capturedTerminal, ::currentInbox, onBack, onUnverifiedSos) {
                if (currentInbox()) vm.showTripChat(false)
            }
        }
        return
    }
    key("active-trip-private-saveable-v1", owner, booking, session, ride, revision) {
        // Old flat values are not reinterpreted in this versioned private namespace.
        val contentStates = androidx.compose.runtime.saveable.rememberSaveableStateHolder()
        TripAuthorityContent(::canDraw) {
            contentStates.SaveableStateProvider("active-trip") {
                ActiveTripScreen(ride = ride, contacts = contacts, bookingId = booking,
                    isCurrentParent = ::currentLive,
                    isCurrentReceiptParent = { booking?.let(::currentReceipt) == true },
                    terminalHint = terminal?.let { ActiveTripTerminalHint(requireNotNull(booking), it.status, it.role, it.inTransit) } ?: terminalHint,
                    chatOpen = chatOpen, onChatOpenChange = { if (currentLive()) vm.showTripChat(it) },
                    onBack = { if (currentLive()) onBack() }, onTripEnd = { if (currentLive()) onTripEnd() },
                    onDriverFinished = { id -> if (currentLive()) vm.driverFinishedBooking(id) else false },
                    onSos = { if (currentLive()) onSos() }, onSupport = { if (currentLive()) onSupport() },
                    onTrustedContacts = { if (currentLive()) onTrustedContacts() }, onTripStopped = { if (currentLive()) onTripStopped() },
                    onOpenReceipt = { if (currentReceipt(it)) onOpenReceipt(it) }, detourReport = detourReport,
                    onOpenDetourIncident = { if (currentLive()) onOpenDetourIncident(it) },
                    onRefreshUnverifiedTrip = ::retryUnverifiedTrip,
                    cancellationWork = cancellationWork)
            }
        }
    }
}
