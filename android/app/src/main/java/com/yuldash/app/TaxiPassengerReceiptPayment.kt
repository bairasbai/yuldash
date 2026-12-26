package com.yuldash.app

import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Payments
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.InstantReceiptDto
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

@Composable
internal fun taxiPayMethodLabel(method: String): String = when (method) {
    "card" -> appText("Картой", "Карта менән")
    "yookassa" -> appText("Онлайн", "Онлайн түләү")
    else -> payMethodLabel(method)
}

private enum class TaxiReceiptPaymentState { Idle, CashSubmitting, OnlineSubmitting, OnlineUnconfirmed, Checking, CheckRequired }

@Composable
internal fun TaxiPassengerReceiptPayment(
    receipt: InstantReceiptDto,
    generation: Long,
    isCurrentReceipt: () -> Boolean,
    onPaymentReceipt: (InstantReceiptDto) -> Unit,
) {
    if (receipt.cashMarkAvailable == null) {
        PayOnlineCard(
            amountKop = receipt.amountKop,
            pay = { method, owner ->
                ApiClient.payInstantOrder(receipt.orderId, method, expectedGeneration = owner)
            },
            targetKey = "taxi:${receipt.orderId}",
            ownerGeneration = generation,
            isCurrentParent = isCurrentReceipt,
        )
        return
    }

    val scope = rememberCoroutineScope()
    val currentReceipt by rememberUpdatedState(isCurrentReceipt)
    val updateReceipt by rememberUpdatedState(onPaymentReceipt)
    var state by remember(receipt.orderId, generation) { mutableStateOf(TaxiReceiptPaymentState.Idle) }

    fun isCurrent(): Boolean = scope.isActive && ApiClient.isCurrentSession(generation) && currentReceipt()
    fun commit(action: () -> Unit) {
        ApiClient.runIfCurrentSession(generation) { if (isCurrent()) action() }
    }
    var canAcceptUnpaid by remember(receipt.orderId, generation) { mutableStateOf(false) }
    suspend fun readReceipt() {
        if (!isCurrent()) return
        val updated = ApiClient.getInstantReceipt(receipt.orderId, expectedGeneration = generation).getOrNull()
        commit {
            if (updated == null || updated.orderId != receipt.orderId || updated.role != "passenger") {
                state = TaxiReceiptPaymentState.CheckRequired
            } else if (updated.paid && updated.paymentMethod in setOf("cash", "card", "sbp", "yookassa")) {
                updateReceipt(updated)
            } else if (!updated.paid && canAcceptUnpaid && updated.cashMarkAvailable != null) {
                updateReceipt(updated)
                state = TaxiReceiptPaymentState.Idle
                canAcceptUnpaid = false
            } else {
                state = TaxiReceiptPaymentState.CheckRequired
            }
        }
    }
    fun checkReceipt() {
        if (!isCurrent()) return
        val refreshAvailability = state == TaxiReceiptPaymentState.Idle && receipt.cashMarkAvailable == false
        if (!refreshAvailability && state != TaxiReceiptPaymentState.OnlineUnconfirmed &&
            state != TaxiReceiptPaymentState.CheckRequired) return
        if (refreshAvailability) canAcceptUnpaid = true
        state = TaxiReceiptPaymentState.Checking
        scope.launch { readReceipt() }
    }

    if (receipt.cashMarkAvailable == true) {
        AppButton(
            text = appText("Оплатил наличными", "Наличный менән түләнем"),
            onClick = {
                if (!isCurrent() || state != TaxiReceiptPaymentState.Idle) return@AppButton
                state = TaxiReceiptPaymentState.CashSubmitting
                scope.launch {
                    if (!isCurrent()) return@launch
                    val failure = ApiClient.markInstantCashFromReceipt(receipt.orderId, generation).exceptionOrNull()
                    commit {
                        canAcceptUnpaid = failure is ApiException && failure.status == 409 &&
                            failure.detailCode == "taxi_online_payment_open"
                    }
                    // Даже при потере ответа сервер мог сохранить оплату. Повторяем только чтение.
                    readReceipt()
                }
            },
            style = AppButtonStyle.Secondary,
            icon = Icons.Default.Payments,
            loading = state == TaxiReceiptPaymentState.CashSubmitting,
            enabled = state == TaxiReceiptPaymentState.Idle,
        )
    }
    if (receipt.cashMarkAvailable == false || state == TaxiReceiptPaymentState.CheckRequired ||
        state == TaxiReceiptPaymentState.OnlineUnconfirmed || state == TaxiReceiptPaymentState.Checking
    ) {
        Text(
            if (receipt.cashMarkAvailable == false) appText(
                "Проверь онлайн-оплату перед расчётом наличными.",
                "Наличный менән иҫәпләшер алдынан онлайн түләүҙе тикшер.",
            ) else appText("Оплата пока не подтверждена.", "Түләү әлегә раҫланмаған."),
            style = CanonBody,
            color = CanonMuted,
        )
        AppButton(
            text = appText("Проверить чек", "Чекты тикшереү"),
            onClick = { checkReceipt() },
            style = AppButtonStyle.Secondary,
            loading = state == TaxiReceiptPaymentState.Checking,
            enabled = state != TaxiReceiptPaymentState.OnlineSubmitting,
        )
    }

    PayOnlineCard(
        amountKop = receipt.amountKop,
        pay = { method, owner ->
            val result = ApiClient.payInstantOrder(
                receipt.orderId, method, expectedGeneration = owner, singleAttempt = true,
            )
            val unavailable = (result.exceptionOrNull() as? ApiException)?.status == 503
            commit {
                state = TaxiReceiptPaymentState.OnlineUnconfirmed
                canAcceptUnpaid = unavailable
            }
            if (unavailable) checkReceipt()
            result
        },
        targetKey = "taxi:${receipt.orderId}",
        ownerGeneration = generation,
        isCurrentParent = { isCurrent() },
        submitEnabled = state == TaxiReceiptPaymentState.Idle,
        tryStart = {
            if (!isCurrent() || state != TaxiReceiptPaymentState.Idle) false
            else {
                state = TaxiReceiptPaymentState.OnlineSubmitting
                true
            }
        },
        allowReset = false,
        onPaid = { checkReceipt() },
        onCanceled = {
            canAcceptUnpaid = true
            checkReceipt()
        },
    )
}
