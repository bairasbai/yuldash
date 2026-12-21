package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.BookingDecisionApi
import com.yuldash.app.data.BookingDetailsDto
import com.yuldash.app.data.DetourCapMode
import com.yuldash.app.data.DetourCapScope
import com.yuldash.app.data.JointCapActor
import com.yuldash.app.data.JointDetourCapScope
import com.yuldash.app.data.DetourState
import com.yuldash.app.data.FallbackActor
import com.yuldash.app.data.MeetingPointApi
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.PassengerDeparturePreparation
import com.yuldash.app.data.RideDeparturePreparationApi
import com.yuldash.app.data.ShortfallJunctionTerms
import com.yuldash.app.data.detourKinds
import java.util.UUID
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

internal class PassengerDetourUi(
    val jointScope: JointDetourCapScope? = null,
    val card: @Composable () -> Unit,
)

internal data class DetourEditorScope(
    val rideId: Int, val status: String, val version: Int, val proposalId: String?, val proposalFallback: String?,
    val proposalKind: String?,
    val fromCity: String, val toCity: String, val pickupStop: String?, val dropoffStop: String?,
    val departAt: String, val onboardAt: String?, val contactUnlocked: Boolean, val authorityEpoch: Long,
    val proposalPaused: Boolean = false,
    val pausedPoints: Set<String> = emptySet(),
)

internal fun BookingDetailsDto.detourEditorScope(authorityEpoch: Long): DetourEditorScope? =
    if (role == "passenger" && routeDetour && status in CONTACT_STATUSES)
        DetourEditorScope(rideId, status, meetingVersion, meetingProposal?.proposalId, meetingProposal?.detourFallback,
            meetingProposal?.kind, fromCity, toCity, pickupStop, dropoffStop, departAt, boardingUndo.onboardAt,
            contactUnlocked, authorityEpoch, meetingProposal?.branchPaused == true, pausedMeetingPoints)
    else null

/** Owns the editor and pending command for the screen, independently of the lazy card. */
@Composable
internal fun rememberPassengerDetourUi(
    bookingId: Int?,
    owner: Long,
    currentDetails: () -> BookingDetailsDto?,
    isCurrentParent: () -> Boolean,
    onOpenIncident: ((Int) -> Unit)? = null,
    onShortfallCancel: (() -> Unit)? = null,
    onShortfallJunction: ((ShortfallJunctionTerms) -> Unit)? = null,
    showFixedContributions: Boolean = true,
    onChanged: () -> Unit,
): PassengerDetourUi? {
    if (bookingId == null) return null
    val session by ApiClient.sessionChanges.collectAsState()
    val version by OfflineTripSnapshots.version.collectAsState()
    val latestDetails by rememberUpdatedState(currentDetails)
    val latestParent by rememberUpdatedState(isCurrentParent)
    val latestChanged by rememberUpdatedState(onChanged)
    val pointRefreshScope = rememberCoroutineScope()
    fun freshProjection() = OfflineTripSnapshots.projection(bookingId)?.takeIf { it.details === latestDetails() }
    val snapshotOwner = OfflineTripSnapshots.currentOwner()
    val ownerResponse = remember(bookingId, owner, snapshotOwner) { DetourOwnerResponseState() }
    var retained by remember(bookingId, owner, snapshotOwner) { mutableStateOf<DetourEditorScope?>(null) }
    fun screenCurrent() = ApiClient.isCurrentSession(owner) && latestParent() &&
        OfflineTripSnapshots.currentOwner() == snapshotOwner &&
        OfflineTripSnapshots.terminal(bookingId) == null && OfflineTripSnapshots.allowsLive(bookingId)
    fun reloadChangedPoint() {
        if (snapshotOwner != null && screenCurrent()) {
            // The invalidation hides the card. Finish reloading in the screen's scope.
            pointRefreshScope.launch(start = CoroutineStart.UNDISPATCHED) {
                try {
                    OfflineTripSnapshots.privateChanged(snapshotOwner, bookingId)
                } finally {
                    if (screenCurrent()) latestChanged()
                }
            }
        }
    }
    val projection = version.let { if (session == owner && screenCurrent()) freshProjection() else null }
    val fresh = projection?.let { it.details.detourEditorScope(it.proof.request.epoch) }
    val fallbackScope = projection?.details?.takeIf {
        it.role == "passenger" && it.routeDetour && it.status == "confirmed" && it.boardingUndo.onboardAt == null
    }?.let { details ->
        ApiClient.myUserId()?.let { userId ->
            FallbackCardScope(bookingId, details.rideId, userId, owner, details.meetingVersion, FallbackActor.Passenger)
        }
    }
    var lastFallbackScope by remember(bookingId, owner, snapshotOwner) { mutableStateOf<FallbackCardScope?>(null) }
    SideEffect {
        if (!screenCurrent() || projection != null) lastFallbackScope = fallbackScope
    }
    val activeFallbackScope = fallbackScope ?: lastFallbackScope.takeIf { projection == null && screenCurrent() }
    val fallback = activeFallbackScope?.let { fallbackKey ->
        key(fallbackKey, snapshotOwner) {
            val card = remember { FallbackCardState(fallbackKey) }
            rememberFallbackCard(card, fallbackScope == fallbackKey, isCurrent = {
                screenCurrent() && freshProjection()?.details?.let {
                    it.bookingId == fallbackKey.bookingId && it.rideId == fallbackKey.rideId && it.role == "passenger" &&
                        it.status == "confirmed" && it.boardingUndo.onboardAt == null && it.meetingVersion == fallbackKey.meetingVersion
                } == true
            }, onAccepted = { reloadChangedPoint() })
        }
    }
    if (session != owner || !screenCurrent() || (projection != null && fresh == null)) {
        SideEffect { retained = null }
        return null
    }
    // A short gap awaiting authority may suspend the editor. It never authorizes an action.
    SideEffect { if (fresh != null) retained = fresh }
    val target = fresh ?: retained
    val detour = if (target == null) null else key(bookingId, owner, snapshotOwner, target) {
        passengerDetourContent(bookingId, target, owner, fresh != null, ownerResponse, onOpenIncident, isCurrent = {
            screenCurrent() && freshProjection()?.let { it.details.detourEditorScope(it.proof.request.epoch) } == target
        }, onChanged = { if (screenCurrent()) latestChanged() }, onCapRecorded = ::reloadChangedPoint,
            onShortfallCancel = onShortfallCancel, onShortfallJunction = onShortfallJunction,
            showFixedContributions = showFixedContributions)
    }
    val jointCap = rememberJointDetourCapCard(
        bookingId, owner, JointCapActor.Passenger, authorized = fresh != null, revision = fresh?.version,
        sourceScope = detour?.jointScope,
        isCurrent = { screenCurrent() && freshProjection()?.let { it.details.detourEditorScope(it.proof.request.epoch) } != null },
    )
    if (target == null && fallback == null) return null
    return PassengerDetourUi {
        fallback?.invoke()
        detour?.card?.invoke()
        jointCap()
    }
}

private data class DetourDraft(val kind: String, val fallback: String, val version: Int)
private data class DetourProposalIntent(val kind: String, val version: Int, val proposalId: String)

private class DetourCommand(
    val send: suspend () -> Result<*>,
    val canSend: (DetourState) -> Boolean,
    val proposal: DetourProposalIntent? = null,
    val observed: (DetourState) -> Boolean = { false },
)

@Composable
private fun passengerDetourContent(
    bookingId: Int,
    target: DetourEditorScope,
    owner: Long,
    authorized: Boolean,
    ownerResponse: DetourOwnerResponseState,
    onOpenIncident: ((Int) -> Unit)?,
    isCurrent: () -> Boolean,
    onChanged: () -> Unit,
    onCapRecorded: () -> Unit,
    onShortfallCancel: (() -> Unit)?,
    onShortfallJunction: ((ShortfallJunctionTerms) -> Unit)?,
    showFixedContributions: Boolean,
): PassengerDetourUi? {
    val scope = rememberCoroutineScope()
    val latestCurrent by rememberUpdatedState(isCurrent)
    val latestChanged by rememberUpdatedState(onChanged)
    fun current() = scope.isActive && ApiClient.isCurrentSession(owner) && latestCurrent()
    var state by remember(bookingId, owner) { mutableStateOf<DetourState?>(null) }
    var junctions by remember(bookingId, owner) { mutableStateOf(emptyList<ShortfallJunctionTerms>()) }
    val latestJunctionAction by rememberUpdatedState(onShortfallJunction)
    var available by remember(bookingId, owner) { mutableStateOf(true) }
    var draft by remember(bookingId, owner) { mutableStateOf<DetourDraft?>(null) }
    var busy by remember(bookingId, owner) { mutableStateOf(false) }
    var loading by remember(bookingId, owner) { mutableStateOf(true) }
    var loadFailed by remember(bookingId, owner) { mutableStateOf(false) }
    var error by remember(bookingId, owner) { mutableStateOf<String?>(null) }
    var retry by remember(bookingId, owner) { mutableStateOf<DetourCommand?>(null) }
    var ambiguous by remember(bookingId, owner) { mutableStateOf<DetourCommand?>(null) }
    val confirmedBeforeBoarding = target.status == "confirmed" && target.onboardAt == null
    var preparation by remember(bookingId, owner) { mutableStateOf<PassengerDeparturePreparation?>(null) }
    var preparationUnavailable by remember(bookingId, owner) { mutableStateOf(false) }
    var preparationReading by remember(bookingId, owner) { mutableStateOf(false) }
    var preparationReadFailed by remember(bookingId, owner) { mutableStateOf(false) }
    val failed = appText("Не получилось отправить. Повтори попытку.", "Ебәреп булманы. Ҡабатлап ҡара.")
    val outdated = appText("Место только что изменилось — посмотри ещё раз", "Урын хәҙер генә үҙгәрҙе — тағы ҡара")
    suspend fun refreshPreparation(): Boolean {
        if (!confirmedBeforeBoarding || preparationUnavailable || preparationReading || !current()) return false
        preparationReading = true
        val before = preparation
        try {
            RideDeparturePreparationApi.passengerState(bookingId, owner)
                .onSuccess {
                    if (current()) {
                        preparation = it
                        preparationUnavailable = it == null
                        preparationReadFailed = false
                    }
                }
                .onFailure { failure ->
                    if (current()) {
                        val api = failure as? ApiException
                        if (api?.status == 409 && api.detailCode == "detour_departure_preparation_unavailable") {
                            preparation = null
                            preparationUnavailable = true
                            preparationReadFailed = false
                        } else {
                            preparationReadFailed = true
                        }
                    }
                }
            return current() && before != preparation
        } finally {
            preparationReading = false
        }
    }
    suspend fun refresh(includePreparation: Boolean = true): DetourState? {
        if (!current()) return null
        loading = true
        loadFailed = false
        try {
            if (includePreparation && state?.agreements?.isNotEmpty() == true) refreshPreparation()
            if (!current()) return null
            val result = MeetingPointApi.detour(bookingId, owner)
            if (!current()) return null
            val summary = result.getOrNull()
            val sides: List<String?> = when {
                latestJunctionAction == null -> emptyList()
                summary?.shortfallJunctionSides != null -> summary.shortfallJunctionSides
                summary?.shortfallJunctionPreviewEnabled == true -> listOf(null)
                else -> emptyList()
            }
            junctions = sides.mapNotNull { side ->
                val preview = BookingDecisionApi.previewShortfallJunction(owner, bookingId, side)
                if (!current()) return null
                if (preview.isFailure) loadFailed = true
                preview.getOrNull()?.takeIf { it.meetingVersion == target.version }
            }
            result.onSuccess {
                state = it
                available = true
            }.onFailure {
                state = null
                available = (it as? ApiException)?.status != 404
                loadFailed = available
            }
            return state
        } finally {
            loading = false
        }
    }
    suspend fun reconcile(command: DetourCommand) {
        if (!current()) return
        val proposal = command.proposal
        val readback = if (proposal != null) MeetingPointApi.readDetourProposal(bookingId, owner).getOrNull() else null
        if (!current()) return
        val recorded = proposal != null && readback?.proposalId == proposal.proposalId
        val stale = readback != null && proposal != null &&
            (readback.meetingVersion != proposal.version ||
                readback.status !in CONTACT_STATUSES ||
                (proposal.kind == "pickup" && readback.status != "confirmed"))
        val observed = recorded || state?.let(command.observed) == true
        val changed = stale || state?.let { !command.canSend(it) } == true
        retry = command.takeUnless { observed || changed }
        error = when {
            observed -> null
            changed -> outdated
            else -> error
        }
        ambiguous = null
        if (observed || changed) latestChanged()
    }
    fun submit(command: DetourCommand, onStarted: () -> Unit = {}) {
        if (loading || busy || ambiguous != null || !current()) return
        val explicitRetry = retry === command
        if (!explicitRetry && state?.let(command.canSend) != true) return
        busy = true
        scope.launch {
            try {
                if (!current()) return@launch
                if (explicitRetry) {
                    refresh()
                    if (!current()) return@launch
                    val latest = state ?: return@launch
                    if (!command.canSend(latest)) {
                        reconcile(command)
                        return@launch
                    }
                }
                error = null
                retry = null
                onStarted()
                val result = command.send()
                if (!scope.isActive || !ApiClient.isCurrentSession(owner)) return@launch
                val problem = result.exceptionOrNull()
                val apiError = problem as? ApiException
                val retryable = problem != null && (apiError == null || apiError.status == 408 || apiError.status >= 500)
                error = problem?.let { apiError?.message ?: failed }
                if (retryable) {
                    ambiguous = command
                } else {
                    if (result.isSuccess) latestChanged()
                    if (!current()) return@launch
                    refresh()
                    if (problem != null && current() && !loadFailed) latestChanged()
                }
            } finally {
                busy = false
            }
        }
    }
    val locked = busy || loading || ambiguous != null
    val capKind = target.proposalKind?.takeIf { it in detourKinds }
    val capProposal = target.proposalId?.takeIf {
        target.status == "confirmed" && target.onboardAt == null && !target.proposalFallback.isNullOrBlank()
    }?.let { runCatching { DetourCapScope(it, target.version) }.getOrNull() }
    val cap = if (capKind != null && capProposal != null) rememberPassengerDetourCap(
        bookingId, owner, capProposal, capKind, authorized, !locked, ::current,
        readMode = { refresh()?.capMode }, onRecorded = onCapRecorded, paused = target.proposalPaused,
    ) else null

    LaunchedEffect(authorized, ambiguous) {
        val command = ambiguous
        if (authorized && command != null) {
            refresh()
            reconcile(command)
        } else if (cap == null && authorized && !busy && !loadFailed && state == null) {
            refresh()
        }
    }

    if (cap == null && !available && retry == null && ambiguous == null && error == null) return null
    val summary = state
    val earlyChoice = preparation?.choicePending == true
    val choiceLocked = locked || (earlyChoice && preparationReadFailed)
    val cover = rememberShortfallCoverConsent(
        bookingId, owner, authorized,
        advertised = confirmedBeforeBoarding && summary?.shortfallCoverConsentEnabled == true,
        enabled = !choiceLocked, isCurrent = ::current, onChanged = { scope.launch { refresh() } },
    )
    val pollPreparation = authorized && confirmedBeforeBoarding && !preparationUnavailable &&
        summary?.agreements?.isNotEmpty() == true
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(bookingId, owner, pollPreparation, lifecycle) {
        if (!pollPreparation) return@LaunchedEffect
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (current() && !preparationUnavailable) {
                if (!loading && !busy && ambiguous == null && refreshPreparation() && !loading && !busy) {
                    refresh(includePreparation = false)
                }
                delay(PENDING_BOOKING_REFRESH_MS)
            }
        }
    }
    val selected = draft?.takeIf {
        target.proposalId == null && it.version == target.version && summary?.requestFallbacks?.get(it.kind) == it.fallback
    }
    val ownerActions = rememberDetourOwnerResponse(
        ownerResponse, bookingId.takeIf { summary?.requiresOwnerContact == true && authorized }, detourKinds.toSet(),
        owner, summary?.ownerAnswers.orEmpty().filterValues { it.bookingId == bookingId },
        isCurrent = { current() && authorized },
        readTarget = { kind ->
            MeetingPointApi.detour(bookingId, owner).fold(
                onSuccess = { Result.success(it.ownerAnswers[kind]) },
                onFailure = {
                    val error = it as? ApiException
                    if (error?.status == 404 && error.detailCode == "detour_unavailable") Result.success(null)
                    else Result.failure(it)
                },
            )
        },
        onChanged = { scope.launch { refresh() } },
        onOpenIncident = onOpenIncident,
    )
    val propose = appText("Предложить заезд", "Өҫтәмә инеү тәҡдим итеү")
    val fallback = appText("Запасная остановка", "Запас туҡталыш")
    val repeat = appText("Повторить", "Ҡабатлау")
    if (selected != null && retry == null) {
        val city = if (selected.kind == "pickup") target.pickupStop?.ifBlank { null } ?: target.fromCity
        else target.dropoffStop?.ifBlank { null } ?: target.toCity
        fun editorCurrent() = current() && draft == selected && state?.requestFallbacks?.get(selected.kind) == selected.fallback
        MeetingPointSheet(
            city = city,
            title = if (selected.kind == "pickup") appText("Где тебя забрать?", "Һине ҡайҙан алырға?")
            else appText("Где тебя высадить?", "Һине ҡайҙа төшөрөргә?"),
            initial = null,
            onDone = { point ->
                if (editorCurrent() && !point.clear && (point.landmarkId != null || (point.lat != null && point.lng != null))) {
                    val id = UUID.randomUUID().toString()
                    submit(DetourCommand(send = {
                        ApiClient.proposeMeetingPoint(
                            bookingId, selected.kind, point, selected.version, proposalId = id,
                            owner = owner, detourFallback = selected.fallback,
                        )
                    }, canSend = { it.requestFallbacks[selected.kind] == selected.fallback },
                        proposal = DetourProposalIntent(selected.kind, selected.version, id),
                        observed = { it.agreements[selected.kind]?.proposalId == id }),
                        onStarted = { draft = null })
                }
            },
            onDismiss = { draft = null },
            busy = locked,
            detourFallback = selected.fallback,
            isCurrent = ::editorCurrent,
        )
    }
    return PassengerDetourUi(summary?.jointCapScope) {
        TripAuthorityContent(::current) {
            AppCard {
                Column(
                    Modifier.fillMaxWidth().padding(CanonSpace.lg),
                    verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
                ) {
                    Text(appText("Заезд с маршрута", "Маршруттан ситкә инеү"), style = CanonBodyStrong, color = CanonText)
                    if (locked && cap == null) {
                        Text(appText("Обновляем заезд…", "Өҫтәмә инеүҙе яңыртабыҙ…"), style = CanonCaption, color = CanonMuted)
                    }
                    if (loadFailed && cap == null) {
                        Text(appText("Не получилось загрузить заезд", "Өҫтәмә инеүҙе тейәп булманы"), style = CanonCaption, color = CanonText)
                        if (retry == null) AppButton(text = repeat, enabled = !locked, onClick = { scope.launch { refresh() } })
                    }
                    error?.let { Text(it, style = CanonCaption, color = CanonText) }
                    retry?.let { command ->
                        AppButton(text = repeat, enabled = !locked, onClick = { submit(command) })
                        AppButton(
                            text = appText("Закрыть", "Ябыу"),
                            style = AppButtonStyle.Secondary, enabled = !locked,
                            onClick = { retry = null; error = null },
                        )
                    }
                    target.proposalFallback?.let { stop ->
                        Text("$fallback · $stop", style = CanonCaption, color = CanonMuted)
                    }
                    cap?.content?.invoke()
                    val cancelShortfall = summary?.shortfallCancelAvailable == true && onShortfallCancel != null
                    val choices = junctions.takeIf { onShortfallJunction != null }.orEmpty()
                    if (authorized && confirmedBeforeBoarding &&
                        (earlyChoice || cancelShortfall || choices.isNotEmpty() || cover.hasChoice)) {
                        Text(
                            if (earlyChoice) appText("Водитель готовит ранний выезд. Выбери, как поехать.",
                                "Йөрөтөүсе иртә юлға сығырға әҙерләнә. Нисек барыуҙы һайла.")
                            else appText("Для заезда не набралось нужное число пассажиров",
                                "Өҫтәмә инеү өсөн кәрәкле һанда юлсы йыйылманы"),
                            style = CanonCaption, color = CanonText,
                        )
                        if (earlyChoice && preparationReadFailed) {
                            Text(appText("Не получилось обновить выбор.", "Һайлауҙы яңыртып булманы."),
                                style = CanonCaption, color = CanonRed)
                            AppButton(
                                text = appText("Проверить ещё раз", "Тағы бер тикшерергә"),
                                style = AppButtonStyle.Secondary, enabled = !locked && !preparationReading,
                                onClick = { if (current() && !loading && !preparationReading) scope.launch { refresh() } },
                            )
                        }
                        choices.forEach { preview ->
                            AppButton(
                                text = if (preview.requestedSide != null) shortfallJunctionLabel(preview.requestedSide)
                                else appText("Перейти на запасную остановку", "Запас туҡталышҡа күсергә"),
                                style = AppButtonStyle.Secondary, enabled = !choiceLocked && !cover.working,
                                onClick = {
                                    if (current() && !loading && !busy && ambiguous == null && preview in junctions &&
                                        !(preparation?.choicePending == true && preparationReadFailed)) {
                                        latestJunctionAction?.invoke(preview)
                                    }
                                },
                            )
                        }
                        if (cancelShortfall) AppButton(
                            text = appText("Отменить бронь без штрафа", "Бронде штрафһыҙ кире алырға"),
                            style = AppButtonStyle.Secondary, enabled = !choiceLocked && !cover.working,
                            onClick = {
                                if (current() && !loading && !busy && ambiguous == null &&
                                    !(preparation?.choicePending == true && preparationReadFailed) &&
                                    state?.shortfallCancelAvailable == true) onShortfallCancel?.invoke()
                            },
                        )
                    }
                    cover.content()
                    if (authorized && target.status == "confirmed" && !locked && !loadFailed &&
                        onShortfallJunction != null && summary?.shortfallJunctionSides?.isNotEmpty() == true &&
                        choices.isEmpty()) {
                        Text(appText("Запасные остановки сейчас недоступны", "Запас туҡталыштар әле мөмкин түгел"),
                            style = CanonCaption, color = CanonMuted)
                    }
                    if (summary != null) {
                        if (authorized && showFixedContributions && target.status == "confirmed" && target.onboardAt == null) {
                            FixedDetourContributionRows(summary.fixedContributions.shares)
                        }
                        if (retry == null && (cap == null || summary.capMode == DetourCapMode.Off)) AppButton(
                            text = appText("Обновить заезд", "Өҫтәмә инеүҙе яңыртыу"),
                            style = AppButtonStyle.Secondary, enabled = !locked,
                            onClick = { if (cap == null) scope.launch { refresh() } else cap.refresh() },
                        )
                        if (summary.agreements.isEmpty() && summary.requestFallbacks.isEmpty() && !locked && target.proposalFallback == null) {
                            Text(appText("Сейчас заезд недоступен", "Әле өҫтәмә инеү мөмкин түгел"), style = CanonCaption, color = CanonMuted)
                        }
                        if (summary.requiresOwnerContact) Text(
                            appText("Ответит заказчик после связи с пассажиром.", "Заказ биреүсе юлсы менән бәйләнешкә ингәс яуап бирер."),
                            style = CanonCaption, color = CanonMuted,
                        )
                        detourKinds.forEach { kind ->
                            val title = detourOwnerKindText(kind)
                            val agreement = summary.agreements[kind]
                            val stop = summary.requestFallbacks[kind]
                            if (agreement != null) {
                                Text("$title · " + appText("Заезд согласован", "Өҫтәмә инеү килешелде"), style = CanonBodyStrong, color = CanonText)
                                Text("$fallback · ${agreement.fallback}", style = CanonCaption, color = CanonMuted)
                                if (agreement.fulfilledAt != null &&
                                    !(kind in ownerActions.fulfilledKinds && summary.requiresOwnerContact)) {
                                    Text(appText("Выполнение подтверждено", "Үтәлеүе раҫланды"), style = CanonCaption, color = CanonText)
                                }
                                if (summary.requiresOwnerContact || kind in ownerActions.recoveryKinds) {
                                    ownerActions.actions(kind, !locked && retry == null)
                                }
                                val boardingAt = summary.boardingAt
                                if (!summary.requiresOwnerContact && kind in summary.fulfillable && boardingAt != null && retry == null) {
                                    AppButton(
                                        text = appText("Подтвердить выполнение", "Үтәлеүен раҫлау"),
                                        enabled = !locked,
                                        onClick = {
                                            submit(DetourCommand(
                                                send = { MeetingPointApi.fulfillDetour(bookingId, kind, agreement, boardingAt, owner) },
                                                canSend = { fresh ->
                                                    val term = fresh.agreements[kind]
                                                    kind in fresh.fulfillable && fresh.boardingAt == boardingAt &&
                                                        term != null && term.proposalId == agreement.proposalId &&
                                                        term.proposalVersion == agreement.proposalVersion
                                                },
                                                observed = { fresh ->
                                                    val term = fresh.agreements[kind]
                                                    fresh.boardingAt == boardingAt && term != null && term.proposalId == agreement.proposalId &&
                                                        term.proposalVersion == agreement.proposalVersion && term.fulfilledAt != null
                                                },
                                            ))
                                        },
                                    )
                                }
                            }
                            if (agreement == null && kind in ownerActions.recoveryKinds) {
                                Text(title, style = CanonBodyStrong, color = CanonText)
                                ownerActions.actions(kind, !locked && retry == null)
                            }
                            if (stop != null && target.proposalId == null && selected == null && retry == null) {
                                AppButton(
                                    text = "$propose · $title",
                                    style = AppButtonStyle.Secondary, enabled = !locked,
                                    onClick = {
                                        if (current()) {
                                            draft = DetourDraft(kind, stop, target.version)
                                        }
                                    },
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}
