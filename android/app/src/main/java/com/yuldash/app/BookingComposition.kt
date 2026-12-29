package com.yuldash.app

import androidx.compose.animation.AnimatedContent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Remove
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import com.yuldash.app.data.BookingDetailsDto
import com.yuldash.app.data.OfflineTripSnapshots

internal fun boundedBaggageSeats(seats: Int, baggageSeats: Int): Int =
    baggageSeats.coerceIn(0, (seats - 1).coerceAtLeast(0))

@Composable
internal fun bookingCompositionUnavailableText(): String =
    appText("Указать число людей в этой брони пока нельзя", "Был брондә кешеләр һанын әлегә күрһәтеп булмай")

internal fun LazyListScope.bookingCompositionItem(details: BookingDetailsDto?) {
    // A pending reply revokes the previous private permit but still supplies fresh own-booking details.
    val verified = details?.takeIf {
        if (it.status == "pending") OfflineTripSnapshots.currentPendingPassengerDetails(it)
        else OfflineTripSnapshots.currentAcceptedDetails(it)
    } ?: return
    verified.childRestraintMode?.let { mode ->
        item(key = "booking-child-restraint-details") { ChildRestraintNotice(mode, detail = verified.driverChildRestraint) }
    }
    val travelers = verified.travelerCount ?: return
    val baggage = verified.baggageSeats ?: return
    item(key = "booking-composition-details") { BookingCompositionSummary(travelers, baggage) }
}

@Composable
internal fun TripBookingParticipants(details: BookingDetailsDto?, role: String) {
    visibleBookingTraveler(details?.traveler)?.let { name ->
        BookingTravelerText(name, details?.passengerName.takeIf { role == "driver" })
    }
    details?.childRestraintMode?.let { ChildRestraintNotice(it, forDriver = role == "driver", detail = details.driverChildRestraint) }
    if (role != "passenger") return
    val travelers = details?.travelerCount ?: return
    val baggage = details.baggageSeats ?: return
    BookingCompositionSummary(travelers, baggage)
}

@Composable
internal fun BookingCompositionSummary(travelers: Int, baggageSeats: Int) {
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        BookingTravelerCount(travelers)
        Text(bookingBaggageSeatsLabel() + " · $baggageSeats", style = CanonBody, color = CanonText)
    }
}

@Composable
private fun bookingBaggageSeatsLabel() = appText("Места для багажа", "Багаж өсөн урындар")

@Composable
private fun BookingTravelerCount(travelers: Int) {
    Text(appText("Пассажиры", "Пассажирҙар") + " · $travelers", style = CanonBody, color = CanonText)
}

@Composable
internal fun BookingCompositionPicker(
    seats: Int,
    baggageSeats: Int,
    largeBaggage: Boolean,
    available: Boolean,
    enabled: Boolean,
    onChange: (Int) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        BookingTravelerCount(seats - baggageSeats)
        if (largeBaggage) {
            val label = bookingBaggageSeatsLabel()
            Text(label, style = CanonBody, color = CanonText)
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
                IconButton(enabled = enabled && baggageSeats > 0, onClick = { onChange(baggageSeats - 1) }) {
                    Icon(Icons.Default.Remove, "$label · " + appText("Меньше мест", "Урындарҙы кәметеү"))
                }
                AnimatedContent(targetState = baggageSeats, label = "bookingBaggageSeats") { count ->
                    Text(count.toString(), style = CanonHeading, color = CanonText)
                }
                IconButton(enabled = enabled && available && baggageSeats < seats - 1, onClick = { onChange(baggageSeats + 1) }) {
                    Icon(Icons.Default.Add, "$label · " + appText("Больше мест", "Урындарҙы арттырыу"))
                }
            }
        }
        if (!available && baggageSeats > 0) {
            Text(bookingCompositionUnavailableText(), style = CanonCaption, color = CanonMuted)
        }
    }
}
