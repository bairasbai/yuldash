package com.yuldash.app

import android.os.SystemClock
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.InstantEstimateDto
import com.yuldash.app.data.TaxiOrderAttempt
import com.yuldash.app.data.TaxiQuoteExpiredException
import com.yuldash.app.data.TaxiStop
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive

internal data class TaxiQuotePoint(val latitude: Double, val longitude: Double)

internal data class TaxiQuoteInputs(
    val from: TaxiQuotePoint?,
    val to: TaxiQuotePoint?,
    val category: String,
    val revision: Int,
    val roundTrip: Boolean,
    val returnWaitMin: Int,
    val stops: List<TaxiStop>,
    val scheduledAtMs: Long?,
    val options: Set<String>,
)

internal class TaxiOrderQuote(
    val inputs: TaxiQuoteInputs,
    val estimate: InstantEstimateDto,
    val startedAtMs: Long,
) {
    fun remainingMs() = taxiPriceLockRemainingMs(startedAtMs, estimate.priceLockedSec)
}

internal class TaxiOrderQuoteState {
    var quote by mutableStateOf<TaxiOrderQuote?>(null)
        private set
    var estimating by mutableStateOf(false)
        private set
    var revision by mutableIntStateOf(0)
        private set
    var priceChanged by mutableStateOf(false)
        private set
    var errorText by mutableStateOf<String?>(null)
        private set
    private var expiredQuote by mutableStateOf<TaxiOrderQuote?>(null)

    fun current(inputs: TaxiQuoteInputs) = quote?.takeIf { it.inputs == inputs }

    // Пока цена пересчитывается, настройки обратной поездки относятся к прежнему маршруту.
    fun estimateForSameRoute(inputs: TaxiQuoteInputs) = quote?.takeIf {
        it.inputs.from == inputs.from && it.inputs.to == inputs.to && it.inputs.stops == inputs.stops
    }?.estimate

    fun isExpired(candidate: TaxiOrderQuote) = expiredQuote === candidate || candidate.remainingMs() == 0L

    fun markExpired(candidate: TaxiOrderQuote) {
        if (quote === candidate) expiredQuote = candidate
    }

    fun discard() {
        quote = null
        expiredQuote = null
    }

    fun retry() {
        revision++
    }

    fun startOrder() {
        priceChanged = false
        errorText = null
    }

    fun orderFailed(error: Throwable, requestedQuote: TaxiOrderQuote, verifyMsg: String, createFailMsg: String) {
        if (error is TaxiQuoteExpiredException) {
            markExpired(requestedQuote)
        } else if (error is ApiException && error.status == 409 && error.detailCode == "price_changed") {
            discard()
            priceChanged = true
            retry()
        } else {
            errorText = if (error is TaxiOrderAttempt.Unresolved) verifyMsg
                else (error as? ApiException)?.message ?: createFailMsg
        }
    }

    suspend fun refresh(
        generation: Long,
        inputs: TaxiQuoteInputs,
        expiredTime: Boolean,
        readLabels: () -> Pair<String, String>,
        isCurrent: () -> Boolean,
        estimateFailMsg: String,
    ) {
        val f = inputs.from
        val t = inputs.to
        if (expiredTime || f == null || t == null) {
            discard()
            estimating = false
            return
        }
        estimating = true
        errorText = null
        delay(350) // GPS может уточнять позицию между фиксациями.
        if (!isCurrent()) return
        val (fromText, toText) = readLabels()
        val startedAtMs = SystemClock.elapsedRealtime()
        val result = ApiClient.instantEstimate(
            f.latitude, f.longitude, t.latitude, t.longitude, fromText, toText, inputs.category,
            roundTrip = inputs.roundTrip, returnWaitMin = inputs.returnWaitMin, stops = inputs.stops,
            scheduledAtIso = inputs.scheduledAtMs?.let(::isoWithOffset), options = inputs.options.toList(),
            expectedGeneration = generation,
        )
        if (!isCurrent()) return
        result.onSuccess {
            quote = TaxiOrderQuote(inputs, it, startedAtMs)
            expiredQuote = null
        }.onFailure {
            discard()
            errorText = (it as? ApiException)?.message ?: estimateFailMsg
        }
        estimating = false
    }
}

@Composable
internal fun TaxiOrderQuoteEffects(
    state: TaxiOrderQuoteState,
    inputs: TaxiQuoteInputs,
    generation: Long,
    expiredTime: Boolean,
    resumed: Boolean,
    readLabels: () -> Pair<String, String>,
    isCurrent: () -> Boolean,
) {
    val estimateFailMsg = appText("Не удалось оценить цену", "Хаҡты баһалап булманы")
    LaunchedEffect(generation, inputs, expiredTime) {
        state.refresh(generation, inputs, expiredTime, readLabels, { isActive && isCurrent() }, estimateFailMsg)
    }
    val quote = state.current(inputs)
    LaunchedEffect(quote, resumed) {
        if (quote == null || !resumed || quote.estimate.priceLockedSec <= 0) return@LaunchedEffect
        var remainingMs = quote.remainingMs()
        while (remainingMs > 0L) {
            delay(remainingMs)
            remainingMs = quote.remainingMs()
        }
        state.markExpired(quote)
    }
}
