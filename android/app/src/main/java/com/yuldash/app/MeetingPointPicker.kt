package com.yuldash.app

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.LocationOn
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.referentialEqualityPolicy
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.unit.dp
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.MeetingPointInput
import com.yuldash.app.data.OfflineTripSnapshots
import kotlinx.coroutines.launch
import kotlinx.coroutines.isActive

/** RS-03 А: «Уточнить место (по желанию)» — точка на карте или ориентир + короткое пояснение.
 *  Ничего не обязательно: не указал — как раньше (место = остановка/начало/конец). */

/** Строка в форме брони под выбором посадки/высадки: текущее значение + «Изменить». */
@Composable
internal fun MeetingPointRow(
    title: String,
    point: MeetingPointInput?,
    enabled: Boolean = true,
    onEdit: () -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 48.dp)
            .clickable(enabled = enabled, onClickLabel = title) { onEdit() },
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm),
    ) {
        Icon(Icons.Default.LocationOn, contentDescription = null, tint = CanonGreen2)
        Column(Modifier.weight(1f)) {
            Text(title, style = CanonCaption, color = CanonMuted)
            Text(
                when {
                    point == null || point.isEmpty -> appText("По желанию — ориентир или точка на карте", "Телһәләгең буйынса — билгеле урын йәки карта нөктәһе")
                    point.landmarkId != null && point.landmarkTitle.isNotBlank() -> point.landmarkTitle
                    point.note.isNotBlank() -> point.note
                    else -> appText("Точка на карте указана", "Карта нөктәһе күрһәтелгән")
                },
                style = CanonBody, color = CanonText, fontWeight = if (point != null && !point.isEmpty) FontWeight.Bold else FontWeight.Normal,
            )
        }
        Icon(Icons.Default.Edit, contentDescription = appText("Изменить место", "Урынды үҙгәртеү"), tint = CanonMuted)
    }
}

@Composable
private fun LocalAppLanguageSafe(): Boolean = LocalAppLanguage.current == AppLanguage.Ba

/** Equal DETAILS can carry a new proof. Callbacks must follow the accepted instance. */
@Composable
private fun <T> rememberMeetingReference(value: T): State<T> {
    val state = remember { mutableStateOf(value, referentialEqualityPolicy()) }
    state.value = value
    return state
}

// Callable references can compare equal while they capture different accepted DETAILS.
private fun meetingAuthorityCallback(current: () -> Boolean): () -> Boolean = { current() }

internal fun hasOwnPickup(d: com.yuldash.app.data.BookingDetailsDto?): Boolean = d?.role == "passenger" &&
    (d.meetLat != null || d.meetNote.isNotBlank() || d.meetLandmarkRu.isNotBlank() || d.meetLandmarkBa.isNotBlank())

/** Свои данные из ответа сервера доступны пассажиру независимо от открытия чужих контактов. */
@Composable
internal fun OwnMeetingPoints(
    details: com.yuldash.app.data.BookingDetailsDto?,
    isCurrent: () -> Boolean = { currentOwnBookingDetails(details) != null },
    onChanged: () -> Unit = {},
) {
    val d = details?.takeIf { it.role == "passenger" } ?: return
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    val latest by rememberMeetingReference(d)
    fun current() = scope.isActive && latest === d && isCurrent()
    TripAuthorityContent(::current) {
        Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            OwnMeetingPoint(d, pickup = true, isCurrent = ::current, onChanged = onChanged)
            OwnMeetingPoint(d, pickup = false, isCurrent = ::current, onChanged = onChanged)
        }
    }
}

@Composable
private fun OwnMeetingPoint(
    d: com.yuldash.app.data.BookingDetailsDto, pickup: Boolean, isCurrent: () -> Boolean, onChanged: () -> Unit,
) {
    val kind = if (pickup) "pickup" else "dropoff"
    if (kind in d.pausedMeetingPoints) return
    val ru = if (pickup) d.meetLandmarkRu else d.alightLandmarkRu
    val ba = if (pickup) d.meetLandmarkBa else d.alightLandmarkBa
    val note = if (pickup) d.meetNote else d.alightNote
    val roadway = d.roadwayPin?.let { if (pickup) it.pickup else it.dropoff }
    val text = if (roadway != null) roadwayPointLabel(roadway)
        else listOf(if (LocalAppLanguageSafe()) ba.ifBlank { ru } else ru, note)
            .filter { it.isNotBlank() }.joinToString(" · ")
    val lat = if (pickup) d.meetLat else d.alightLat
    val lng = if (pickup) d.meetLng else d.alightLng
    if (text.isBlank() && (lat == null || lng == null)) return
    val title = if (pickup) appText("Место посадки", "Ултырыу урыны") else appText("Место высадки", "Төшөү урыны")
    AppCard {
        Column(Modifier.fillMaxWidth().padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Text(title, style = CanonBodyStrong, color = CanonText)
            Text(text.ifBlank { appText("Точка на карте", "Карталағы нөктә") }, style = CanonBody, color = CanonText)
            if (lat != null && lng != null) {
                MeetingMapButton(
                    d.bookingId, d.role, d.meetingVersion, kind, lat, lng,
                    label = if (pickup) appText("Маршрут к месту посадки", "Ултырыу урынына маршрут")
                           else appText("Маршрут к месту высадки", "Төшөү урынына маршрут"),
                    title = title, isCurrent = isCurrent, onChanged = onChanged,
                )
            }
        }
    }
}

/** Один блок своих точек и команд в деталях брони и в основной поездке. */
@Composable
internal fun PassengerMeetingPoints(details: com.yuldash.app.data.BookingDetailsDto?, isCurrentParent: (() -> Boolean)? = null, completionScope: kotlinx.coroutines.CoroutineScope? = null, detourActions: (@Composable () -> Unit)? = null, onChanged: () -> Unit) {
    val d = details?.takeIf { it.role == "passenger" } ?: return
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    val session = remember(d.bookingId) { com.yuldash.app.data.ApiClient.queueSessionGeneration() }
    val latest by rememberMeetingReference(d)
    fun ownerMounted() = scope.isActive && ApiClient.isCurrentSession(session) && isCurrentParent?.invoke() != false
    fun mounted() = ownerMounted() && latest === d
    fun current() = (if (completionScope == null) mounted() else completionScope.isActive &&
        com.yuldash.app.data.ApiClient.isCurrentSession(session) && isCurrentParent?.invoke() != false) &&
        currentOwnBookingDetails(d) != null
    var busy by remember(d.bookingId) { mutableStateOf(false) }
    var error by remember(d.bookingId) { mutableStateOf<String?>(null) }
    val failed = appText("Не получилось изменить место. Повторить?", "Урынды үҙгәртеп булманы. Ҡабатлайынмы?")
    fun submit(onSaved: () -> Unit = {}, onStale: () -> Boolean = { false }, request: suspend () -> Result<*>) {
        if (busy || !current()) return
        busy = true; error = null
        (completionScope ?: scope).launch {
            try {
                if (!current()) return@launch
                val result = request()
                if (completionScope == null && !mounted()) return@launch
                result.onSuccess {
                    if (com.yuldash.app.data.ApiClient.isCurrentSession(session) && isCurrentParent?.invoke() != false) {
                        onSaved(); onChanged()
                    }
                }.onFailure { e ->
                    val refusal = e as? ApiException
                    val authoritative = OfflineTripSnapshots.projection(d.bookingId)?.details
                    val recoveringOwnEditor = refusal?.status == 409 && refusal.detailCode == "meeting_point_stale" &&
                        ownerMounted() && authoritative == d && currentOwnBookingDetails(authoritative) != null && onStale()
                    if (!mounted() && !recoveringOwnEditor) return@onFailure
                    error = refusal?.message ?: failed
                    if (refusal?.detailCode in setOf("meeting_point_stale", "detour_branch_paused")) onChanged()
                }
            } finally { busy = false }
        }
    }
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
        d.pausedMeetingPoints.forEach { SeasonalDetourNotice(it) }
        OwnMeetingPoints(d, ::current, onChanged)
        detourActions?.invoke()
        if (d.roadwayPin != null) return@Column
        BookingMeetingActions(d, busy = busy, error = error, isCurrent = meetingAuthorityCallback(::current),
            onPropose = { kind, point, onSaved, onStale -> submit(onSaved, onStale) {
                com.yuldash.app.data.ApiClient.proposeMeetingPoint(d.bookingId, kind, point, d.meetingVersion, owner = session)
            } },
            onWithdraw = { d.meetingProposal?.let { proposal -> submit {
                com.yuldash.app.data.ApiClient.withdrawMeetingPoint(d.bookingId, proposal.proposalId, d.meetingVersion, owner = session)
            } } })
        error?.let { Text(it, style = CanonCaption, color = CanonText) }
    }
}

internal fun meetingAfterStopChange(previous: String?, next: String?, point: MeetingPointInput?): MeetingPointInput? =
    point.takeIf { previous == next }

internal fun meetingPointDraft(d: com.yuldash.app.data.BookingDetailsDto, kind: String, isBa: Boolean = false): MeetingPointInput {
    val pickup = kind == "pickup"
    val ru = if (pickup) d.meetLandmarkRu else d.alightLandmarkRu
    val ba = if (pickup) d.meetLandmarkBa else d.alightLandmarkBa
    return MeetingPointInput(
        lat = if (pickup) d.meetLat else d.alightLat, lng = if (pickup) d.meetLng else d.alightLng,
        landmarkId = if (pickup) d.meetLandmarkId else d.alightLandmarkId,
        note = if (pickup) d.meetNote else d.alightNote,
        landmarkTitle = if (isBa) ba.ifBlank { ru } else ru,
    )
}

internal fun meetingEditableKinds(status: String): List<String> = when (status) {
    "pending", "confirmed" -> listOf("pickup", "dropoff")
    "onboard" -> listOf("dropoff")
    else -> emptyList()
}

private class OpenMeetingEditor(val kind: String, val city: String, version: Int) {
    var version by mutableIntStateOf(version)
    var awaitingConflictRefresh by mutableStateOf(false)
}

/** RS-03 Б: блок «место» на экране поездки пассажира.
 *  Есть предложение — «ждём ответа» + «Отозвать»; pending — «Изменить место» (сразу);
 *  confirmed/onboard — «Предложить другое место». Точку меняет только пассажир. */
@Composable
internal fun BookingMeetingActions(
    details: com.yuldash.app.data.BookingDetailsDto,
    busy: Boolean = false,
    error: String? = null,
    isCurrent: () -> Boolean = { currentOwnBookingDetails(details) != null },
    onPropose: (kind: String, point: MeetingPointInput, onSaved: () -> Unit, onStale: () -> Boolean) -> Unit,
    onWithdraw: () -> Unit,
) {
    if (details.role != "passenger") return
    val actionScope = androidx.compose.runtime.rememberCoroutineScope()
    val latest by rememberMeetingReference(details)
    fun current() = actionScope.isActive && latest === details && isCurrent()
    val status = details.status
    if (status != "pending" && status != "confirmed" && status != "onboard") return
    val proposal = details.meetingProposal
    AppCard {
        Column(Modifier.fillMaxWidth().padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            if (proposal != null) {
                when {
                    proposal.branchPaused -> if (proposal.kind !in details.pausedMeetingPoints) {
                        SeasonalDetourNotice(proposal.kind)
                    }
                    details.pausedMeetingPoints.isEmpty() -> Text(
                        appText("Ждём ответа водителя — пока действует прежнее место.", "Йөрөтөүсөнөң яуабын көтәбеҙ — әлегә иҫке урын ҡала."),
                        style = CanonCaption, color = CanonMuted,
                    )
                }
                AppButton(
                    text = appText("Отозвать предложение", "Тәҡдимде кире алыу"),
                    onClick = { if (current()) onWithdraw() }, enabled = !busy,
                    style = AppButtonStyle.Secondary,
                )
            } else {
                fun cityFor(kind: String): String = if (kind == "pickup") {
                    details.pickupStop?.takeIf { it.isNotBlank() } ?: details.fromCity
                } else {
                    details.dropoffStop?.takeIf { it.isNotBlank() } ?: details.toCity
                }
                var editing by remember(ApiClient.queueSessionGeneration(), details.bookingId) {
                    mutableStateOf<OpenMeetingEditor?>(null)
                }
                val kinds = meetingEditableKinds(status)
                val editor = editing
                val activeEditor = editor?.takeIf {
                    it.kind in kinds && it.city == cityFor(it.kind) &&
                        (it.version == details.meetingVersion ||
                            (it.awaitingConflictRefresh && it.version < details.meetingVersion))
                }
                SideEffect {
                    if (editor != null && editing === editor && current()) {
                        if (activeEditor == null) {
                            editing = null
                        } else if (editor.version != details.meetingVersion) {
                            editor.version = details.meetingVersion
                            editor.awaitingConflictRefresh = false
                        }
                    }
                }
                kinds.forEach { kind ->
                    AppButton(
                        text = if (kind == "pickup") appText("Изменить место посадки", "Ултырыу урынын үҙгәртеү")
                               else appText("Изменить место высадки", "Төшөү урынын үҙгәртеү"),
                        onClick = {
                            if (editing == null && !busy && current()) {
                                editing = OpenMeetingEditor(kind, cityFor(kind), details.meetingVersion)
                            }
                        },
                        enabled = !busy,
                        style = AppButtonStyle.Secondary, icon = Icons.Default.Edit,
                    )
                }
                if ((status == "confirmed" || status == "onboard") && details.pausedMeetingPoints.isEmpty()) {
                    Text(
                        appText("Пока водитель не ответил — действует прежнее место.", "Йөрөтөүсе яуап биргәнсе — иҫке урын ҡала."),
                        style = CanonCaption, color = CanonMuted,
                    )
                }
                if (activeEditor != null) {
                    fun canSubmit() = editing === activeEditor && !activeEditor.awaitingConflictRefresh &&
                        activeEditor.version == details.meetingVersion && current()
                    key(activeEditor) {
                        MeetingPointSheet(
                            city = activeEditor.city,
                            title = if (activeEditor.kind == "pickup") appText("Где тебя забрать?", "Һине ҡайҙан алырға?")
                                else appText("Где тебя высадить?", "Һине ҡайҙа төшөрөргә?"),
                            initial = meetingPointDraft(details, activeEditor.kind, LocalAppLanguageSafe()),
                            onDone = { point ->
                                if (canSubmit()) onPropose(
                                    activeEditor.kind, point,
                                    { if (editing === activeEditor) editing = null },
                                    {
                                        val sameEditor = editing === activeEditor && activeEditor.version == details.meetingVersion
                                        if (sameEditor) activeEditor.awaitingConflictRefresh = true
                                        sameEditor
                                    },
                                )
                            },
                            onDismiss = { if (editing === activeEditor) editing = null },
                            busy = busy,
                            error = error,
                            isCurrent = meetingAuthorityCallback(::current),
                            allowSubmit = canSubmit(),
                        )
                    }
                }
            }
        }
    }
}


@Composable
internal fun SeasonalDetourNotice(kind: String) {
    val side = if (kind == "dropoff") appText("Высадка", "Төшөү") else appText("Посадка", "Ултырыу")
    val notice = appText("Заезд приостановлен. Уточни место в чате.", "Өҫтәмә инеү туҡтатылды. Урынды чатта асыҡла.")
    Text("$side · $notice", style = CanonCaption, color = CanonWarn, modifier = Modifier.appearIn(0))
}

/** RS-03 А: обе строки «уточнить место» под выбором участка + шторки выбора. Ничего не
 *  обязательно: блок раскрывается по тапу, пусто — бронь как раньше. */
@Composable
internal fun BookingMeetingPoints(
    ride: Ride,
    pickupStop: String?,
    dropoffStop: String?,
    meetPickup: MeetingPointInput?,
    onMeetPickup: (MeetingPointInput) -> Unit,
    meetDropoff: MeetingPointInput?,
    onMeetDropoff: (MeetingPointInput) -> Unit,
    enabled: Boolean = true,
) {
    var editing by remember { mutableStateOf<String?>(null) }   // "pickup" | "dropoff" | null
    AppCard {
        Column(Modifier.fillMaxWidth().padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Text(appText("Точное место (по желанию)", "Теүәл урын (телһәң)"), style = CanonBodyStrong, color = CanonText)
            Text(
                appText("Водитель увидит точку после подтверждения брони.", "Йөрөтөүсе нөктәне броньде раҫлағас күрер."),
                style = CanonCaption, color = CanonMuted,
            )
            MeetingPointRow(
                title = appText("Где тебя забрать?", "Һине ҡайҙан алырға?"),
                point = meetPickup, enabled = enabled,
                onEdit = { editing = "pickup" },
            )
            MeetingPointRow(
                title = appText("Где тебя высадить?", "Һине ҡайҙа төшөрөргә?"),
                point = meetDropoff, enabled = enabled,
                onEdit = { editing = "dropoff" },
            )
        }
    }
    when (editing) {
        "pickup" -> MeetingPointSheet(
            city = pickupStop?.takeIf { it.isNotBlank() } ?: ride.from,
            title = appText("Где тебя забрать?", "Һине ҡайҙан алырға?"),
            initial = meetPickup,
            onDone = { onMeetPickup(it); editing = null },
            onDismiss = { editing = null },
        )
        "dropoff" -> MeetingPointSheet(
            city = dropoffStop?.takeIf { it.isNotBlank() } ?: ride.to,
            title = appText("Где тебя высадить?", "Һине ҡайҙа төшөрөргә?"),
            initial = meetDropoff,
            onDone = { onMeetDropoff(it); editing = null },
            onDismiss = { editing = null },
        )
    }
}

/** Черновик участка и его точек меняется согласованно; владелец экрана не дублирует правила сброса. */
internal class BookingMeetingDraft(
    private val ride: Ride?,
    pickupState: androidx.compose.runtime.MutableState<String?>,
    dropoffState: androidx.compose.runtime.MutableState<String?>,
    meetingState: androidx.compose.runtime.MutableState<MeetingPointInput?>,
    alightingState: androidx.compose.runtime.MutableState<MeetingPointInput?>,
) {
    var pickup by pickupState
    var dropoff by dropoffState
    var meeting by meetingState
    var alighting by alightingState
    fun selectPickup(next: String?) {
        val nextDropoff = ride?.let { keepValidDropoff(it, next, dropoff) }
        meeting = meetingAfterStopChange(pickup, next, meeting)
        alighting = meetingAfterStopChange(dropoff, nextDropoff, alighting)
        pickup = next; dropoff = nextDropoff
    }
    fun selectDropoff(next: String?) {
        alighting = meetingAfterStopChange(dropoff, next, alighting)
        dropoff = next
    }

    fun refreshRoute(previous: Ride, updated: Ride) {
        if (routePlaces(previous) == routePlaces(updated)) return
        meeting = null
        alighting = null
        if (!segmentReady(updated, pickup, dropoff)) {
            pickup = initialPickupStop(updated)
            dropoff = initialDropoffStop(updated)
        }
    }
}

@Composable
internal fun rememberBookingMeetingDraft(ride: Ride?, session: Long, guest: RestoredGuestBooking? = null): BookingMeetingDraft {
    val pickup = androidx.compose.runtime.saveable.rememberSaveable(ride?.id, session) {
        mutableStateOf(if (guest != null) guest.pickup else ride?.let(::initialPickupStop))
    }
    val dropoff = androidx.compose.runtime.saveable.rememberSaveable(ride?.id, session) {
        mutableStateOf(if (guest != null) guest.dropoff else ride?.let(::initialDropoffStop))
    }
    val meeting = androidx.compose.runtime.saveable.rememberSaveable(ride?.id, session, stateSaver = com.yuldash.app.data.MeetingPointInputSaver) { mutableStateOf<MeetingPointInput?>(null) }
    val alighting = androidx.compose.runtime.saveable.rememberSaveable(ride?.id, session, stateSaver = com.yuldash.app.data.MeetingPointInputSaver) { mutableStateOf<MeetingPointInput?>(null) }
    return remember(ride, session, pickup, dropoff, meeting, alighting) { BookingMeetingDraft(ride, pickup, dropoff, meeting, alighting) }
}
