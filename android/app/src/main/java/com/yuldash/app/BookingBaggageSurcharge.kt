package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Checkbox
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.MAX_BAGGAGE_SURCHARGE_RUBLES
import com.yuldash.app.data.MeetingPointInput
import com.yuldash.app.data.baggageSurchargeAvailable
import com.yuldash.app.data.validBaggageSurchargeBody
import org.json.JSONObject

internal data class BookingBaggageForm(
    val selected: Boolean,
    val consent: BookingBaggageConsent?,
    val selectionCurrent: () -> Boolean,
    val content: (@Composable () -> Unit)?,
)

internal data class BookingBaggageTerms(
    val rideId: String, val termsVersion: Long, val codriverVersion: Long?,
    val seats: Int, val pricePerSeat: Int, val pickupStop: String?, val dropoffStop: String?,
    val meeting: MeetingPointInput?, val alighting: MeetingPointInput?,
    val routeDetour: Boolean, val payMethod: String,
)

internal fun bookingBaggageTerms(
    ride: Ride, seats: Int, pickupStop: String?, dropoffStop: String?,
    meeting: MeetingPointInput?, alighting: MeetingPointInput?, routeDetour: Boolean, payMethod: String,
): BookingBaggageTerms = BookingBaggageTerms(
    ride.id, ride.termsVersion, ride.codriverCrewVersion.takeIf { ride.codriver != null }, seats,
    segmentPriceRub(ride, pickupStop, dropoffStop) ?: ride.price, pickupStop, dropoffStop,
    meeting?.takeUnless { it.isEmpty }, alighting?.takeUnless { it.isEmpty }, routeDetour, payMethod,
)

internal class BookingBaggageConsent(
    val terms: BookingBaggageTerms, val rubles: Int, private val stillAccepted: () -> Boolean,
) {
    fun matches(
        ride: Ride?, seats: Int, draft: BookingMeetingDraft, largeBaggage: Boolean,
        routeDetour: Boolean, boardingAssistance: Boolean, selectedBaggageSeats: Int,
    ): Boolean = ride != null && largeBaggage && !boardingAssistance &&
        boundedBaggageSeats(seats, selectedBaggageSeats) == 0 && stillAccepted() &&
        terms == bookingBaggageTerms(ride, seats, draft.pickup, draft.dropoff, draft.meeting, draft.alighting,
            routeDetour, terms.payMethod)
}

internal data class BookingBaggageFarePreview(
    val sectionRubles: Long, val baggageRubles: Long, val detourRubles: Long?, val totalRubles: Long?,
)

internal fun bookingBaggageFarePreview(wire: String): BookingBaggageFarePreview? {
    val body = JSONObject(wire)
    if (!validBaggageSurchargeBody(body)) return null
    val section = body.getLong("expected_price") * body.getInt("seats")
    val baggage = body.getLong("baggage_surcharge_rubles")
    val detour = 0L.takeUnless { body.opt("route_detour") == true }
    return BookingBaggageFarePreview(section, baggage, detour, detour?.let { section + baggage + it })
}

@Composable
internal fun rememberBookingBaggageForm(
    terms: BookingBaggageTerms, generation: Long, canOffer: Boolean, eligible: Boolean, segmentReady: Boolean,
    enabled: Boolean, isCurrent: () -> Boolean, currentPayMethod: () -> String, stillEligible: () -> Boolean,
): BookingBaggageForm {
    var selected by rememberSaveable(terms.rideId, generation) { mutableStateOf(false) }
    var amount by rememberSaveable(terms.rideId, generation) { mutableStateOf("") }
    var load by remember(terms.rideId, generation) { mutableStateOf<Result<Boolean>?>(null) }
    var reload by remember(terms.rideId, generation) { mutableIntStateOf(0) }
    val current by rememberUpdatedState(isCurrent)
    val latestPayMethod by rememberUpdatedState(currentPayMethod)
    val currentEligibility by rememberUpdatedState(stillEligible)
    LaunchedEffect(canOffer, generation, reload) {
        if (canOffer && current() && load?.getOrNull() == null) {
            load = null
            val result = ApiClient.baggageSurchargeAvailable(generation)
            if (current()) load = result
        }
    }
    val rubles = amount.toIntOrNull()?.takeIf { it in 1..MAX_BAGGAGE_SURCHARGE_RUBLES }
    val section = if (segmentReady) terms.pricePerSeat.toLong() * terms.seats else 0L
    val available = load?.getOrNull() == true
    val canAccept = canOffer && available && eligible && rubles != null && section > 0
    var accepted by remember(selected, canAccept, amount, terms) { mutableStateOf(false) }
    val latestAccepted by rememberUpdatedState(terms.takeIf { selected && accepted && canAccept })
    val shownSelection = canOffer && selected
    val selectionCurrent = { shownSelection == (canOffer && selected) }
    if (!canOffer || !selected && !eligible || !selected && load?.getOrNull() == false) {
        return BookingBaggageForm(false, null, selectionCurrent, null)
    }
    val consent = rubles?.takeIf { selected && accepted && canAccept }?.let { agreedRubles ->
        BookingBaggageConsent(terms, agreedRubles) {
            current() && currentEligibility() && selected && accepted && latestAccepted == terms &&
                latestPayMethod() == terms.payMethod && amount.toIntOrNull() == agreedRubles
        }
    }
    return BookingBaggageForm(shownSelection, consent, selectionCurrent) {
        if (selected || available && eligible) {
            AppCard {
                Column(Modifier.padding(CanonSpace.md), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                    BaggageCheck(
                        appText("Предложить доплату за багаж", "Багаж өсөн өҫтәмә хаҡ тәҡдим итеү"),
                        selected, enabled, { selected = it; accepted = false },
                    )
                    if (selected) {
                        if (!eligible) Text(
                            appText("Выбери поездку для себя, без места для багажа и без помощи при посадке.",
                                "Үҙең өсөн сәфәр һайла, багажға урын һәм ултырыуҙа ярҙам алма."),
                            style = CanonBody, color = CanonMutedStrong,
                        )
                        OutlinedTextField(
                            value = amount,
                            onValueChange = {
                                val next = it.filter { char -> char in '0'..'9' }.take(MAX_BAGGAGE_SURCHARGE_RUBLES.toString().length)
                                if (next != amount) accepted = false
                                amount = next
                            },
                            modifier = Modifier.fillMaxWidth(), singleLine = true,
                            label = { Text(appText("Доплата за багаж, ₽", "Багаж өсөн өҫтәмә хаҡ, ₽")) },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                            enabled = enabled && available && eligible,
                            isError = amount.isNotEmpty() && rubles == null,
                            supportingText = if (amount.isNotEmpty() && rubles == null) { {
                                Text(appText("Введи целые рубли от 1 до 100 000.", "1-ҙән 100 000-гә тиклем бөтөн һум индер."))
                            } } else null,
                        )
                        if (rubles != null && section > 0) {
                            val baggage = rubles.toLong()
                            BaggageFareAmounts(section, baggage, if (terms.routeDetour) null else 0L,
                                if (terms.routeDetour) null else section + baggage)
                            BaggageCheck(
                                if (terms.routeDetour) appText(
                                    "Согласен с ценой участка и доплатой. Итог согласуем после расчёта заезда.",
                                    "Юл өлөшө хаҡы һәм өҫтәмә хаҡ менән ризамын. Инеү хаҡы иҫәпләнгәс, бөтә сумманы килешербеҙ.",
                                ) else appText("Согласен с показанной суммой", "Күрһәткән сумма менән ризамын"),
                                accepted, enabled && canAccept, { accepted = it },
                            )
                        }
                    }
                }
            }
        }
        if (load == null || load?.isFailure == true || selected && !available) {
            val message = when {
                load == null -> appText("Проверяем, доступна ли доплата…", "Өҫтәмә хаҡ мөмкинме — тикшерәбеҙ…")
                load?.isFailure == true -> appText("Не получилось проверить доступность доплаты.", "Өҫтәмә хаҡ мөмкинме — тикшереп булманы.")
                else -> appText("Доплата пока недоступна.", "Өҫтәмә хаҡ әлегә мөмкин түгел.")
            }
            Text(message, style = CanonBody, color = CanonMutedStrong,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
            if (load?.isFailure == true) AppButton(appText("Проверить ещё раз", "Тағы бер тикшерергә"),
                onClick = { if (current()) reload++ }, style = AppButtonStyle.Secondary, enabled = enabled)
        }
    }
}

@Composable
private fun BaggageCheck(label: String, checked: Boolean, enabled: Boolean, onChecked: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge)
            .toggleable(checked, enabled = enabled, role = Role.Checkbox, onValueChange = onChecked),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Checkbox(checked, onCheckedChange = null, enabled = enabled)
        Text(label, modifier = Modifier.weight(1f), style = CanonBody, color = CanonText)
    }
}
