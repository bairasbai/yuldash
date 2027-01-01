package com.yuldash.app

import android.content.Context
import android.widget.Toast
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.BookingChildRestraintMode
import com.yuldash.app.data.BookingCommandApi
import com.yuldash.app.data.BookingCreatedDto
import com.yuldash.app.data.ChildRestraintCount
import com.yuldash.app.data.CommandIntent
import com.yuldash.app.data.MeetingPointInput
import com.yuldash.app.data.bookWithStatus
import com.yuldash.app.data.bookingPayload

/** Демо-поездка не бронируется; человек видит причину вместо молчащей кнопки. */
internal fun bookingRideIdOrNotify(ride: Ride?, context: Context, language: AppLanguage): Int? {
    val id = ride?.id?.toIntOrNull()
    if (id == null) {
        Toast.makeText(
            context,
            if (language == AppLanguage.Ba)
                "Был — өлгө сәфәр. Ысын сәфәрҙәр бәйләнеш ҡайтҡас күренер."
            else
                "Это пример поездки. Настоящие появятся, когда вернётся связь.",
            Toast.LENGTH_LONG,
        ).show()
    }
    return id
}

/** Отказ «у тебя уже есть бронь» (409 с `booking_id`: другое число мест, остановка, подросток) — номер своей
 *  брони, чтобы открыть её, а не оставить человека с отказом (приёмка #189). */
internal fun existingBookingIdOf(e: Throwable): Int? =
    (e as? ApiException)?.takeIf { it.status == 409 }?.detail?.optInt("booking_id", 0)?.takeIf { it > 0 }

internal fun hasAccompaniedMinorSeats(seats: Int, baggageSeats: Int?, largeBaggage: Boolean): Boolean =
    if (baggageSeats != null) seats - baggageSeats >= 2 else seats >= 2 && !largeBaggage

internal fun minorNeedsAdultSeat(seats: Int, baggageSeats: Int?, request: ChildRestraintCount?): Boolean =
    request != null && request.seats + request.boosters >= seats - (baggageSeats ?: 0)

// Booking terms captured by the visible form must survive an account-safe exact retry.
internal suspend fun submitDisplayedBooking(
    ride: Ride, rideId: Int, generation: Long,
    recovery: BookingRecoveryState, original: PreparedBookingRequest?,
    seats: Int, payMethod: String, payAmount: Int?, minor: Boolean, guardianName: String, guardianPhone: String,
    frontSeat: Boolean, pickupStop: String?, dropoffStop: String?, meeting: MeetingPointInput?, alighting: MeetingPointInput?,
    travelerName: String?, largeBaggage: Boolean, routeDetour: Boolean, boardingAssistance: Boolean, baggageSeats: Int,
    expectedBookingMode: String?, baggageSurcharge: BookingBaggageConsent?, roadwayPin: RoadwayBookingConsent?, canSend: () -> Boolean,
    childRestraintMode: BookingChildRestraintMode? = null,
    childRestraintRequest: ChildRestraintCount? = null,
    minorAccompanied: Boolean = false,
    onPrepared: (String, String) -> Unit,
): Result<BookingCreatedDto> {
    if (original != null) return BookingCommandApi.repeatPrepared(rideId, original.wireBody, generation, original.key)
    val explicitBaggageSeats = baggageSeats.takeIf {
        travelerName == null && (baggageSurcharge != null || !recovery.retry && ride.travelerCountAvailable)
    }
    if (minor && (ride.noMinors || !minorAccompanied ||
            !hasAccompaniedMinorSeats(seats, explicitBaggageSeats, ride.directBookingPolicyV52 && largeBaggage) ||
            minorNeedsAdultSeat(seats, explicitBaggageSeats, childRestraintRequest))) {
        return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Changed))
    }
    val expectedPrice = segmentPriceRub(ride, pickupStop, dropoffStop) ?: ride.price
    val expectedCodriverVersion = ride.codriverCrewVersion.takeIf { ride.codriver != null }
    if (roadwayPin != null) {
        if (!canSend() || minor || travelerName != null || largeBaggage || routeDetour || boardingAssistance ||
            baggageSeats != 0 || meeting?.isEmpty == false || alighting?.isEmpty == false ||
            childRestraintRequest != null || (childRestraintMode != null && childRestraintMode != BookingChildRestraintMode.NotNeeded) ||
            roadwayPin != RoadwayBookingConsent(roadwayPin.quote, seats, payMethod, frontSeat, expectedBookingMode)) {
            return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Changed))
        }
        val body = roadwayPin.quote.bookingBody(rideId, seats, payMethod, frontSeat, expectedBookingMode, expectedCodriverVersion)
        return BookingCommandApi.book(rideId, body, generation, recovery.slot?.key, recovery.retry, onPrepared, canSend = canSend)
    }
    if (baggageSurcharge != null) {
        val shown = baggageSurcharge.terms
        if (!canSend() || childRestraintMode != null && childRestraintMode != BookingChildRestraintMode.NotNeeded) {
            return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Changed))
        }
        if (shown != bookingBaggageTerms(ride, seats, pickupStop, dropoffStop, meeting, alighting,
                routeDetour, payMethod)) return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Changed))
        val body = bookingPayload(rideId, shown.seats, shown.payMethod, null, minor, guardianName, guardianPhone,
            frontSeat, shown.pickupStop, shown.dropoffStop, shown.pricePerSeat, shown.termsVersion, shown.meeting, shown.alighting,
            travelerName, largeBaggage, shown.routeDetour, boardingAssistance, baggageSeats, expectedBookingMode, shown.codriverVersion,
            minorAccompanied = minorAccompanied)
        body.remove("pay_amount")
        body.put("baggage_surcharge_rubles", baggageSurcharge.rubles).put("baggage_fare_accepted", true)
        return BookingCommandApi.book(rideId, body, generation, recovery.slot?.key, recovery.retry, onPrepared,
            routePlaces(ride), canSend = canSend)
    }
    return ApiClient.bookWithStatus(
        rideId, seats, payMethod, payAmount, minor, guardianName, guardianPhone, frontSeat, pickupStop, dropoffStop,
        // RS-02 А/Б: цена участка и версия условий, которые человек видел на экране.
        expectedPrice = expectedPrice,
        expectedTermsVersion = ride.termsVersion,
        expectedBookingMode = expectedBookingMode,
        expectedCodriverVersion = expectedCodriverVersion,
        meeting = meeting, alighting = alighting, expectedGeneration = generation,
        previousKey = recovery.slot?.key, retry = recovery.retry, onPrepared = onPrepared, travelerName = travelerName,
        largeBaggage = ride.directBookingPolicyV52 && largeBaggage,
        routeDetour = ride.directBookingPolicyV52 && routeDetour,
        boardingAssistance = boardingAssistance,
        baggageSeats = explicitBaggageSeats,
        publishedRoute = routePlaces(ride),
        childRestraintMode = childRestraintMode,
        childRestraintRequest = childRestraintRequest,
        minorAccompanied = minorAccompanied,
    )
}
