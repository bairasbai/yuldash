package com.yuldash.app.data

import org.json.JSONArray
import org.json.JSONObject

internal data class AdminDebtForgivenessPreview(
    val debtId: Int,
    val amountKop: Int,
    val debts: List<Debt>,
) {
    data class Debt(val debtId: Int, val amountKop: Int, val week: String)
}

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

    suspend fun previewForgiveness(owner: Long, debtId: Int): Result<AdminDebtForgivenessPreview> {
        require(debtId > 0)
        return ApiClient.authorized("GET", forgivenessPath(debtId), null, owner, freshRead = true)
            .mapCatching { body ->
                val amountKop = body.opt("amount_kop") as? Int ?: error("Invalid forgiveness total")
                val rows = body.getJSONArray("debts")
                val debts = List(rows.length()) { index ->
                    val row = rows.getJSONObject(index)
                    val id = row.opt("debt_id") as? Int ?: error("Invalid forgiveness debt ID")
                    val amount = row.opt("amount_kop") as? Int ?: error("Invalid forgiveness debt amount")
                    val week = row.opt("week") as? String ?: error("Invalid forgiveness debt week")
                    check(id > 0 && amount >= 0) { "Invalid forgiveness debt" }
                    AdminDebtForgivenessPreview.Debt(id, amount, week)
                }
                val ids = debts.map { it.debtId }
                check(
                    body.opt("debt_id") == debtId && ids.maxOrNull() == debtId && ids.toSet().size == ids.size &&
                        amountKop >= 0 && debts.sumOf { it.amountKop.toLong() } == amountKop.toLong(),
                ) { "Invalid forgiveness group" }
                AdminDebtForgivenessPreview(debtId, amountKop, debts)
            }
    }

    suspend fun forgiveDebt(owner: Long, preview: AdminDebtForgivenessPreview, reason: String): Result<Unit> {
        require(reason.isNotBlank() && reason.length <= 300)
        val debtIds = preview.debts.map { it.debtId }
        val body = JSONObject().put("debt_ids", JSONArray(debtIds))
            .put("amount_kop", preview.amountKop)
            .put("reason", reason)
        return post(owner, forgivenessPath(preview.debtId), body)
            .mapCatching { receipt ->
                val ids = receipt.getJSONArray("debt_ids")
                val confirmedIds = List(ids.length()) { index ->
                    ids.opt(index) as? Int ?: error("Invalid forgiven debt ID")
                }
                check(
                    receipt.opt("ok") == true && receipt.opt("status") == "paid" && !receipt.has("already") &&
                        receipt.opt("forgiven_kop") == preview.amountKop && confirmedIds.sorted() == debtIds.sorted(),
                ) { "Debt receipt did not confirm the group" }
            }
    }

    private fun forgivenessPath(debtId: Int): String = "/admin/debts/$debtId/forgive-group"

    private fun JSONObject.alreadySettled(): Boolean {
        val already = opt("already")
        check(opt("ok") == true && (already == null || already is Boolean)) { "Invalid debt receipt" }
        return already == true
    }

    private suspend fun post(owner: Long, path: String, body: JSONObject): Result<JSONObject> =
        ApiClient.authorized("POST", path, body, owner, oneShot = true, retryOnNetwork = false, withoutAuthReplay = true)
}
