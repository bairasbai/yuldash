package com.yuldash.app

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.InstantReceiptDto
import org.json.JSONObject

// В чеке нет признака гостя, а старый DTO заказа не отличает отсутствие for_other от false.
internal fun allowsDriverRating(order: JSONObject, orderId: Int): Boolean =
    order.opt("id") == orderId && order.opt("role") == "driver" && order.opt("status") == "done" &&
        order.opt("for_other") == false && order.opt("can_rate") == true

/** Подтверждение права на оценку не задерживает показ самого чека и доступ к помощи. */
@Composable
internal fun rememberTaxiReceiptRatingAllowed(
    receipt: InstantReceiptDto,
    generation: Long,
    loadRemote: Boolean,
    isCurrentParent: () -> Boolean,
): Boolean {
    if (receipt.role != "driver") return receipt.role == "passenger"
    val id = receipt.orderId
    if (!loadRemote || id <= 0) return false
    val current by rememberUpdatedState(isCurrentParent)
    var allowed by remember(id, generation) { mutableStateOf(false) }
    LaunchedEffect(id, generation) {
        if (!current() || !ApiClient.isCurrentSession(generation)) return@LaunchedEffect
        val order = ApiClient.authorized(
            "GET", "/instant/orders/$id", null, generation, freshRead = true, retryOnNetwork = false,
        ).getOrNull() ?: return@LaunchedEffect
        ApiClient.runIfCurrentSession(generation) {
            if (current()) allowed = allowsDriverRating(order, id)
        }
    }
    return allowed
}
