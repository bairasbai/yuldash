package com.yuldash.app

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
import com.yuldash.app.data.BaggageFareAgreement
import com.yuldash.app.data.BaggageFareReceipt
import com.yuldash.app.data.BookingDetailsDto
import com.yuldash.app.data.acceptBaggageFareAgreement
import com.yuldash.app.data.getBaggageFareAgreement
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

@Composable
internal fun BaggageFareAgreementCard(
    details: BookingDetailsDto, generation: Long, currentDetails: () -> BookingDetailsDto?,
) {
    if (!details.baggageSurchargeRequested || details.role !in setOf("driver", "passenger") ||
        details.status !in setOf("pending", "confirmed", "onboard")) return
    key(details.bookingId, generation, details.meetingVersion, details.payMethod, details.role, details.status) {
        BaggageFareContent(details.bookingId, generation, details.role, details.status) {
            currentDetails()?.let {
                it.bookingId == details.bookingId && it.baggageSurchargeRequested &&
                    it.meetingVersion == details.meetingVersion && it.payMethod == details.payMethod &&
                    it.role == details.role && it.status == details.status
            } == true
        }
    }
}

@Composable
internal fun DriverPendingBaggageFareCard(
    bookingId: Int, generation: Long, enabled: Boolean, isCurrent: () -> Boolean,
    onConfirm: (String) -> Unit,
) {
    key(bookingId, generation, enabled) {
        BaggageFareContent(bookingId, generation, "driver", "pending", onConfirm.takeIf { enabled }, isCurrent)
    }
}

@Composable
private fun BaggageFareContent(
    bookingId: Int, generation: Long, role: String, status: String,
    confirmCapacity: ((String) -> Unit)? = null, isCurrent: () -> Boolean,
) {
    val session by ApiClient.sessionChanges.collectAsState()
    val currentAuthority by rememberUpdatedState(isCurrent)
    val scope = rememberCoroutineScope()
    fun current() = scope.isActive && ApiClient.isCurrentSession(generation) && currentAuthority()
    if (session != generation || !current()) return
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var agreement by remember { mutableStateOf<BaggageFareAgreement?>(null) }
    var failure by remember { mutableStateOf<Throwable?>(null) }
    var busy by remember { mutableStateOf(false) }
    var attempt by remember { mutableIntStateOf(0) }
    var reload by remember { mutableIntStateOf(0) }
    LaunchedEffect(lifecycle, reload) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (current() && failure == null) {
                if (!busy) {
                    val readAttempt = attempt
                    val result = ApiClient.getBaggageFareAgreement(bookingId, generation)
                    if (current() && readAttempt == attempt) {
                        result.onSuccess { agreement = it }.onFailure { error ->
                            agreement = null
                            failure = error
                        }
                    }
                }
                delay(FARE_REFRESH_MS)
            }
        }
    }

    fun accept(version: String) {
        if (busy || !current() || agreement?.quote?.fare?.version != version) return
        busy = true
        attempt++
        scope.launch {
            try {
                val result = ApiClient.acceptBaggageFareAgreement(bookingId, generation, version)
                if (!current()) return@launch
                result.onSuccess { agreement = it }.onFailure { error ->
                    agreement = null
                    failure = error
                }
            } finally {
                busy = false
            }
        }
    }
    fun refresh() {
        if (current() && !busy) {
            failure = null
            agreement = null
            reload++
        }
    }

    val currentAgreement = agreement
    val quote = currentAgreement?.quote
    if (quote != null || currentAgreement?.receipt?.current != true) AppCard {
        Column(Modifier.padding(CanonSpace.md), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Text(appText("Стоимость поездки с багажом", "Багажлы сәфәр хаҡы"), style = CanonHeading, color = CanonText)
            if (quote != null) {
                val fare = quote.fare
                BaggageFareAmounts(fare.sectionRubles, fare.baggageRubles, fare.detourRubles, fare.totalRubles)
                when {
                    confirmCapacity != null && quote.passengerAccepted -> AppButton(
                        appText("Багаж поместится. Подтвердить заявку", "Багаж һыя. Заявканы раҫлау"),
                        onClick = {
                            if (current() && agreement?.quote == quote) confirmCapacity(fare.version)
                        },
                    )
                    role == "driver" && status == "pending" -> if (!quote.passengerAccepted) BaggageStatus(
                        appText("Ждём согласия пассажира с этой суммой.", "Пассажирҙың ошо суммаға ризалығын көтәбеҙ."),
                    )
                    quote.canAccept -> AppButton(
                        if (fare.totalRubles == null) appText("Подтвердить известные суммы", "Билдәле суммаларҙы раҫлау")
                        else appText("Согласиться с итогом", "Бөтә суммаға ризалашыу"),
                        onClick = { accept(fare.version) }, loading = busy, enabled = !busy,
                    )
                    role == "passenger" && quote.passengerAccepted -> BaggageStatus(
                        appText("Ждём согласия водителя.", "Йөрөтөүсенең ризалығын көтәбеҙ."),
                    )
                    role == "driver" && quote.driverAccepted -> BaggageStatus(
                        appText("Ждём согласия пассажира.", "Пассажирҙың ризалығын көтәбеҙ."),
                    )
                }
            } else {
                BaggageStatus(when {
                    (failure as? ApiException)?.status == 409 ->
                        appText("Условия изменились. Проверь актуальную сумму.", "Шарттар үҙгәрҙе. Яңы сумманы тикшер.")
                    failure != null -> appText("Не получилось проверить стоимость.", "Хаҡты тикшереп булманы.")
                    currentAgreement == null -> appText("Проверяем стоимость…", "Хаҡты тикшерәбеҙ…")
                    else -> appText("Текущий итог недоступен.", "Әлеге дөйөм сумма мөмкин түгел.")
                })
            }
            if (quote != null || failure != null || currentAgreement != null) AppButton(
                appText("Обновить стоимость", "Хаҡты яңыртыу"),
                onClick = ::refresh, style = AppButtonStyle.Secondary, enabled = !busy,
            )
        }
    }
    currentAgreement?.receipt?.let { receipt ->
        BaggageFareReceiptCard(receipt, (::refresh).takeIf { receipt.current && quote == null && status == "confirmed" })
    }
}

@Composable
internal fun BaggageFareReceiptCard(receipt: BaggageFareReceipt, onRefresh: (() -> Unit)? = null) {
    AppCard {
        val fare = receipt.fare
        Column(Modifier.padding(CanonSpace.md), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Text(when {
                receipt.current -> appText("Сумма с багажом согласована", "Багаж менән сумма килешелгән")
                else -> appText("Ранее согласованная сумма с багажом", "Багаж менән алдан килешелгән сумма")
            }, style = CanonHeading, color = CanonText)
            BaggageFareAmounts(fare.sectionRubles, fare.baggageRubles, fare.detourRubles, fare.totalRubles)
            onRefresh?.let { AppButton(appText("Обновить стоимость", "Хаҡты яңыртыу"),
                onClick = it, style = AppButtonStyle.Secondary) }
        }
    }
}

@Composable
internal fun BaggageFareAmounts(section: Long, baggage: Long, detour: Long?, total: Long?) {
    BaggageAmount(appText("Цена участка", "Юл өлөшө хаҡы"), section)
    BaggageAmount(appText("Доплата за багаж", "Багаж өсөн өҫтәмә хаҡ"), baggage)
    BaggageAmount(appText("Доля заезда", "Өҫтәмә инеү өлөшө"), detour)
    BaggageAmount(appText("Итого", "Бөтәһе"), total, strong = true)
}

@Composable
private fun BaggageAmount(label: String, rubles: Long?, strong: Boolean = false) {
    val amount = rubles?.let { fareAmount(it).replace(' ', '\u00A0') } ?: appText("Пока неизвестно", "Әлегә билдәһеҙ")
    Text("$label · $amount",
        style = if (strong) CanonBodyStrong else CanonBody, color = CanonText)
}

@Composable
private fun BaggageStatus(message: String) {
    Text(message, style = CanonBody, color = CanonMutedStrong,
        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
}
