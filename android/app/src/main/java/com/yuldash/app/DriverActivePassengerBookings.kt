package com.yuldash.app

import android.os.SystemClock
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Modifier
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.BoardingResult
import com.yuldash.app.data.DriverBookingDto
import com.yuldash.app.data.DriverRefusalDecision
import com.yuldash.app.data.FallbackActor
import com.yuldash.app.data.JointCapActor
import com.yuldash.app.data.boardingUndoSecondsAt
import kotlinx.coroutines.CoroutineScope

/** Commands stay with the cabinet while a passenger card is scrolled out of the lazy list. */
@Composable
internal fun rememberDriverActivePassengerBookings(
    driverBookings: List<DriverBookingDto>,
    driverRides: List<Ride>,
    boardingOwner: Long,
    boardingScope: CoroutineScope?,
    onBoardingResult: ((Int, BoardingResult) -> Unit)?,
    onFallbackPointChanged: ((FallbackCardScope, String) -> Unit)?,
    onRefusalChanged: () -> Unit,
    meetingAnswers: DriverMeetingAnswerState?,
    onAnswerMeeting: (Int, String, Int, Boolean) -> Unit,
    bookingDecisionBlocked: (Int) -> Boolean,
    driverStageDecisions: DriverDecisionUi?,
    onOpenTrip: (Int) -> Unit,
): LazyListScope.() -> Unit {
    val boardingActions = remember(boardingOwner) { DriverCabinetBoardingActions() }
    val ownerId = ApiClient.myUserId()?.takeIf { ApiClient.isCurrentSession(boardingOwner) }
    val fallbackCards = remember(boardingOwner, ownerId) { mutableMapOf<FallbackCardScope, FallbackCardState>() }
    val fallbackScopes = if (ownerId != null && onFallbackPointChanged != null) {
        driverFallbackScopes(driverBookings, driverRides, ownerId, boardingOwner)
    } else emptyMap()
    val latestFallbackScopes by rememberUpdatedState(fallbackScopes)
    val ridingBookings = driverBookings.filter { it.status == "confirmed" || it.status == "onboard" }
    val latestRidingBookings by rememberUpdatedState(ridingBookings)
    SideEffect {
        fallbackCards.keys.retainAll(fallbackScopes.values.toSet())
        meetingAnswers?.retainCaps(ridingBookings, boardingOwner)
    }

    return {
        if (ridingBookings.isNotEmpty()) {
            item(key = RIDING_HEADER_KEY) {
                SectionHeader(
                    appText("Едут с тобой", "Һинең менән баралар"),
                    appText(
                        "Поездка ещё не закончилась. Оценить сможешь, когда завершишь рейс.",
                        "Сәфәр әле тамамланманы. Рейсты тамамлағас баһалай алаһың.",
                    ),
                )
            }
            items(ridingBookings, key = { "ride-${it.bookingId}" }) { b ->
                Card(
                    colors = CardDefaults.cardColors(containerColor = CanonSurface),
                    shape = CanonItemShape,
                    elevation = CardDefaults.cardElevation(defaultElevation = CanonDepth.card),
                ) {
                    Column(Modifier.padding(CanonSpace.md), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                        PassengerRow(b)
                        DriverMeetingAnswerRow(b, meetingAnswers, boardingOwner, onAnswerMeeting)
                        val jointCap = rememberJointDetourCapCard(
                            b.bookingId, boardingOwner, JointCapActor.Driver, authorized = ownerId != null,
                            revision = b.meetingVersion,
                            showFixedContributions = b.status == "confirmed" && b.boardingUndo.onboardAt == null &&
                                driverRides.none { ride -> ride.id == b.rideId.toString() && ride.hasDeparted },
                            isCurrent = { latestRidingBookings.any { it.bookingId == b.bookingId && it.rideId == b.rideId } },
                        )
                        jointCap()
                        fallbackScopes[b.bookingId]?.let { authority ->
                            key(authority) {
                                val fallback = rememberFallbackCard(
                                    fallbackCards.getOrPut(authority) { FallbackCardState(authority) },
                                    authorized = true,
                                    isCurrent = { latestFallbackScopes[b.bookingId] == authority },
                                    onAccepted = { onFallbackPointChanged?.invoke(authority, it.kind) },
                                )
                                fallback()
                            }
                        }
                        if (ownerId != null && b.routeDetour) {
                            val refusal = rememberDriverRefusalCard(
                                b.bookingId, boardingOwner, FallbackActor.Driver, authorized = true,
                                actionsAllowed = b.bookingId in fallbackScopes, revision = b.meetingVersion,
                                isCurrent = {
                                    latestRidingBookings.any { it.bookingId == b.bookingId && it.rideId == b.rideId }
                                },
                                canAct = { latestFallbackScopes[b.bookingId]?.meetingVersion == b.meetingVersion },
                                onOutcome = { receipt ->
                                    val authority = latestFallbackScopes[b.bookingId]
                                    if (receipt.decision == DriverRefusalDecision.Junction && authority != null) {
                                        onFallbackPointChanged?.invoke(authority, receipt.kind)
                                    } else onRefusalChanged()
                                },
                            )
                            refusal.content()
                        }
                        AppButton(text = appText("Открыть поездку", "Сәфәрҙе асыу"), onClick = { onOpenTrip(b.bookingId) })
                        // Seasonal pause hides the meeting point, but the driver still needs to mark
                        // arrival ("Подъезжаю") and boarding ("Сел"). Show controls for confirmed/
                        // onboard regardless of pausedMeetingPoints; the pause only suppresses the
                        // meeting point UI, not the arrival/boarding flow.
                        if (b.status == "onboard" || b.status == "confirmed") {
                            DriverBoardingControls(
                                b.bookingId, b.status, b.boardingUndoSecondsAt(SystemClock.elapsedRealtime()),
                                passengerId = b.passengerId, passengerName = b.passengerName,
                                noShowAt = b.noShowAt, noShowNeedsArriving = b.noShowNeedsArriving, initialNoShowTerms = b.noShowTerms,
                                arrivingOpensAt = b.arrivingOpensAt, boardingUndo = b.boardingUndo,
                                boardingScope = boardingScope, boardingOwner = boardingOwner,
                                boardingActions = boardingActions,
                                bookingDecisionBlocked = { bookingDecisionBlocked(b.bookingId) },
                                stageDecisions = driverStageDecisions,
                                boardingUndoDeadlineElapsedMs = b.boardingUndoDeadlineElapsedMs,
                                meetingVersion = b.meetingVersion,
                                onArrivalChanged = onRefusalChanged,
                                onBoardingResult = onBoardingResult?.let { apply -> { result -> apply(b.bookingId, result) } },
                            )
                        }
                        DriverRideShareButton(b.bookingId, b.rideId)
                    }
                }
            }
        }
    }
}

internal fun List<DriverBookingDto>.withoutAcceptedFallbackPoint(
    authority: FallbackCardScope,
    kind: String,
): List<DriverBookingDto> = map { booking ->
    if (booking.bookingId != authority.bookingId || booking.rideId != authority.rideId ||
        booking.meetingVersion != authority.meetingVersion) booking
    else if (kind == "pickup") booking.copy(
        meetLat = null, meetLng = null, meetNote = "", meetLandmarkRu = "", meetLandmarkBa = "",
    ) else booking.copy(
        alightLat = null, alightLng = null, alightNote = "", alightLandmarkRu = "", alightLandmarkBa = "",
    )
}
