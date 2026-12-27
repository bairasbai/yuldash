package com.yuldash.app.data

import org.json.JSONObject

internal object AdminPaymentCommands {
    suspend fun decidePayment(owner: Long, paymentId: Int, confirm: Boolean): Result<Unit> {
        require(paymentId > 0)
        val action = if (confirm) "confirm" else "reject"
        return post(owner, "/admin/payments/$paymentId/$action", JSONObject()).mapCatching { receipt ->
            val status = if (confirm) "succeeded" else "canceled"
            check(receipt.opt("payment_id") == paymentId && receipt.opt("status") == status) {
                "Payment receipt did not confirm the action"
            }
        }
    }

    suspend fun decideDebt(owner: Long, debtId: Int, amountKop: Int, confirm: Boolean): Result<Boolean> {
        require(debtId > 0 && amountKop > 0)
        val action = if (confirm) "confirm" else "reject"
        return post(owner, "/admin/debts/$debtId/$action", JSONObject().put("amount_kop", amountKop))
            .mapCatching { receipt ->
                val already = receipt.alreadySettled()
                val amountField = if (confirm) "paid_kop" else "unpaid_kop"
                val status = if (confirm || already) "paid" else "unpaid"
                check(receipt.opt("status") == status && receipt.opt(amountField) == (if (already) 0 else amountKop)) {
                    "Debt receipt did not confirm the amount"
                }
                already
            }
    }

    suspend fun forgiveDebt(owner: Long, debtId: Int, reason: String): Result<Boolean> {
        require(debtId > 0)
        return post(owner, "/admin/debts/$debtId/forgive", JSONObject().put("reason", reason.take(300)))
            .mapCatching { receipt ->
                val already = receipt.alreadySettled()
                val forgiven = receipt.opt("forgiven_kop")
                check(receipt.opt("status") == "paid" && (already || forgiven is Int && forgiven >= 0)) {
                    "Debt receipt did not confirm forgiveness"
                }
                already
            }
    }

    private fun JSONObject.alreadySettled(): Boolean {
        val already = opt("already")
        check(opt("ok") == true && (already == null || already is Boolean)) { "Invalid debt receipt" }
        return already == true
    }

    private suspend fun post(owner: Long, path: String, body: JSONObject): Result<JSONObject> =
        ApiClient.authorized("POST", path, body, owner, oneShot = true, retryOnNetwork = false, withoutAuthReplay = true)
}
