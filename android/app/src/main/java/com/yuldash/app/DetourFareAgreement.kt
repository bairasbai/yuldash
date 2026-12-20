package com.yuldash.app

import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.BookingDetailsDto
import com.yuldash.app.data.DetourFareAgreement
import com.yuldash.app.data.DetourFareBreakdown
import com.yuldash.app.data.DetourFareReceipt
import com.yuldash.app.data.acceptDetourFareAgreement
import com.yuldash.app.data.getDetourFareAgreement
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlin.coroutines.coroutineContext

internal const val FARE_REFRESH_MS = 10_000L

private data class FareContext(
    val role: String,
    val status: String,
    val hasDetour: Boolean,
    val beforeBoarding: Boolean,
    val meetingVersion: Int,
    val payMethod: String,
    val payAmount: Int?,
    val price: Int,
)

private fun BookingDetailsDto.fareContext() = FareContext(
    role, status, routeDetour, status == "confirmed" && boardingUndo.onboardAt == null,
    meetingVersion, payMethod, payAmount, price,
)

@Composable
internal fun DetourFareAgreementCard(
    details: BookingDetailsDto,
    generation: Long,
    currentDetails: () -> BookingDetailsDto?,
) {
    if (details.baggageSurchargeRequested) return
    val terms = details.fareContext()
    if (terms.status != "confirmed" && terms.status != "onboard") return
    key(details.bookingId, generation, terms) {
        DetourFareAgreementContent(details.bookingId, generation, terms) {
            currentDetails()?.let { it.bookingId == details.bookingId && it.fareContext() == terms } == true
        }
    }
}

@Composable
private fun DetourFareAgreementContent(
    bookingId: Int,
    generation: Long,
    terms: FareContext,
    isCurrent: () -> Boolean,
) {
    val currentGeneration by ApiClient.sessionChanges.collectAsState()
    val latestCurrent by rememberUpdatedState(isCurrent)
    val scope = rememberCoroutineScope()
    fun current() = scope.isActive && ApiClient.isCurrentSession(generation) && latestCurrent()
    if (currentGeneration != generation || !current()) return
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var agreement by remember { mutableStateOf<DetourFareAgreement?>(null) }
    var failure by remember { mutableStateOf<Throwable?>(null) }
    var reloading by remember { mutableStateOf(terms.hasDetour) }
    var accepting by remember { mutableStateOf(false) }
    var reload by remember { mutableIntStateOf(0) }
    var acceptanceAttempt by remember { mutableIntStateOf(0) }
    var seenTerms by remember { mutableStateOf(false) }

    LaunchedEffect(bookingId, generation, lifecycle, reload) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (current()) {
                if (!accepting && failure == null) {
                    val attempt = acceptanceAttempt
                    val result = ApiClient.getDetourFareAgreement(bookingId, generation)
                    coroutineContext.ensureActive()
                    if (current() && attempt == acceptanceAttempt) {
                        result.onSuccess {
                            agreement = it
                            seenTerms = it.receipt != null || it.quote != null
                        }.onFailure { error ->
                            failure = error
                            agreement = null
                        }
                        reloading = false
                    }
                }
                if (!terms.hasDetour && agreement?.receipt == null && agreement?.quote == null) break
                delay(FARE_REFRESH_MS)
            }
        }
    }

    val quote = agreement?.quote
    val receipt = agreement?.receipt
    if ((failure as? ApiException)?.status in setOf(401, 403, 404, 410) ||
        (quote == null && receipt == null && !reloading && (failure == null || !(terms.hasDetour || seenTerms)))) return
    TripAuthorityContent(::current) {
        Column(Modifier.padding(bottom = CanonSpace.md), verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
            if (quote != null && receipt?.current != true) {
                val driver = terms.role == "driver"
                val acceptedHere = if (driver) quote.driverAccepted else quote.passengerAccepted
                FareCard {
                    Text(appText("Стоимость поездки с заездом", "Өҫтәмә инеүле сәфәр хаҡы"), color = CanonText, style = CanonHeading)
                    DetourFareBreakdownRows(quote.fare)
                    FareLine(appText("Итого к согласованию", "Килешеү өсөн бөтәһе"), fareAmount(quote.fare.totalRubles), strong = true)
                    if (acceptedHere && terms.beforeBoarding) {
                        Text(
                            if (driver) appText("Ждём согласия пассажира.", "Юлсының ризалығын көтәбеҙ.")
                            else appText("Ждём согласия водителя.", "Йөрөтөүсенең ризалығын көтәбеҙ."),
                            color = CanonMutedStrong, style = CanonCaption, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                        )
                    } else if (quote.canAccept && terms.beforeBoarding) {
                        AppButton(
                            text = appText("Согласиться с суммой", "Суммаға ризалашыу"),
                            loading = accepting,
                            onClick = {
                                if (accepting || failure != null || !current() || agreement?.quote != quote) return@AppButton
                                accepting = true
                                acceptanceAttempt++
                                scope.launch {
                                    val result = ApiClient.acceptDetourFareAgreement(bookingId, quote.fare.version, generation)
                                    coroutineContext.ensureActive()
                                    if (!current()) return@launch
                                    result.onSuccess { agreement = it }.onFailure {
                                        failure = it
                                        agreement = null
                                    }
                                    accepting = false
                                }
                            },
                        )
                    }
                }
            }
            receipt?.let { DetourFareReceiptCard(it) }
            if (failure != null || reloading) FareCard {
                Text(appText("Стоимость поездки с заездом", "Өҫтәмә инеүле сәфәр хаҡы"), color = CanonText, style = CanonHeading)
                val message = when {
                    reloading -> appText("Проверяем стоимость…", "Хаҡты тикшерәбеҙ…")
                    (failure as? ApiException)?.status == 409 -> appText(
                        "Условия изменились. Проверь свежую стоимость.",
                        "Шарттар үҙгәрҙе. Яңы хаҡты тикшер.",
                    )
                    else -> appText("Не получилось проверить стоимость.", "Хаҡты тикшереп булманы.")
                }
                Text(message, color = CanonMutedStrong, style = CanonBody, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                if (!reloading) AppButton(
                    text = appText("Проверить ещё раз", "Тағы бер тикшерергә"),
                    style = AppButtonStyle.Secondary,
                    onClick = {
                        if (reloading || !current()) return@AppButton
                        reloading = true
                        failure = null
                        reload++
                    },
                )
            }
        }
    }
}

@Composable
internal fun DetourFareReceiptCard(receipt: DetourFareReceipt) {
    FareCard {
        val heading = if (receipt.current) appText("Согласованная стоимость поездки", "Сәфәрҙең килешелгән хаҡы")
            else appText("Предыдущее соглашение о стоимости", "Хаҡ буйынса элекке килешеү")
        Text(heading, color = CanonText, style = CanonHeading, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        DetourFareBreakdownRows(receipt.fare)
        FareLine(
            if (receipt.current) appText("Согласованная сумма", "Килешелгән сумма") else appText("Прежняя сумма", "Элекке сумма"),
            fareAmount(receipt.fare.totalRubles), strong = true,
        )
        FareLine(appText("Дата согласования", "Килешеү көнө"), formatDepart(receipt.agreedAt))
        if (receipt.current) Text(
            appText("Водитель и пассажир подтвердили стоимость.", "Йөрөтөүсе менән юлсы хаҡты раҫланы."),
            color = CanonMutedStrong, style = CanonCaption,
        )
    }
}

@Composable
private fun FareCard(content: @Composable () -> Unit) {
    AppCard(Modifier.animateContentSize()) {
        Column(Modifier.padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            content()
        }
    }
}

@Composable
private fun DetourFareBreakdownRows(fare: DetourFareBreakdown) {
    FareLine(appText("Цена за место", "Бер урын хаҡы"), fareAmount(fare.unitRubles))
    FareLine(appText("Оплачиваемых мест", "Түләүле урындар"), fare.paidSeats.toString())
    fare.travelerCount?.let { FareLine(appText("Пассажиров", "Юлсылар"), it.toString()) }
    fare.baggageSeats?.let { FareLine(appText("Мест для багажа", "Йөк өсөн урындар"), it.toString()) }
    FareLine(appText("Стоимость участка", "Юл өлөшө хаҡы"), fareAmount(fare.sectionRubles))
    FareLine(appText("Доля заезда", "Өҫтәмә инеү өлөшө"), fareAmount(fare.detourRubles))
    val method = fare.payMethod?.let { payMethodLabel(it) } ?: appText("Не указан", "Күрсәтелмәгән")
    FareLine(appText("Способ расчёта", "Түләү ысулы"), method)
}

@Composable
private fun FareLine(label: String, value: String, strong: Boolean = false) {
    Text("$label · $value", color = CanonText, style = if (strong) CanonBodyStrong else CanonBody)
}

internal fun fareAmount(rubles: Long): String = kopToRub(rideshareRubToKop(rubles))
