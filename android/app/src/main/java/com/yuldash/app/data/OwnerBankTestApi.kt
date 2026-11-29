package com.yuldash.app.data

import org.json.JSONObject

private const val ROOT = "/admin/rideshare-bank"
internal const val MAX_OWNER_SETTLEMENT_KOP = 9_007_199_254_740_991L
private val scopePattern = Regex("[a-f0-9]{64}")
private val operationPattern = Regex("[a-f0-9]{32}")
private val commandPattern = Regex("[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
private val amountPattern = Regex("[0-9]+(?:[.,][0-9]{1,2})?")

internal enum class OwnerBankSettlementKind(val wire: String) {
    Refund("refunds"), Payout("payouts"),
}

internal data class OwnerBankRevisions(val paid: Long, val card: Long) {
    fun json(): JSONObject = JSONObject().put("paid_revision", paid).put("card_revision", card)
}

internal data class OwnerBankCommand(
    val id: String,
    val checkoutId: Long,
    val kind: OwnerBankSettlementKind,
    val amountKop: Long,
    val revisions: OwnerBankRevisions?,
) {
    fun json(): JSONObject = JSONObject().put("command_id", id).put("amount_kop", amountKop)
        .put("switches", revisions?.json() ?: JSONObject.NULL)
}

internal data class OwnerBankOperation(val id: String, val kind: String, val state: String, val amountKop: Long?)
internal data class OwnerBankCheckout(
    val id: Long,
    val detached: Boolean,
    val blockedReason: String?,
    val refundableKop: Long,
    val payableKop: Long,
    val active: OwnerBankOperation?,
    val canReauthorize: Boolean,
    val canCancelUnsent: Boolean,
)
internal data class OwnerBankPage(
    val scope: String,
    val items: List<OwnerBankCheckout>,
    val before: Long?,
    val revisions: OwnerBankRevisions?,
)

internal fun parseOwnerSettlementKop(input: String, limit: Long): Long? {
    val value = input.trim()
    if (!amountPattern.matches(value)) return null
    val parts = value.replace(',', '.').split('.')
    val whole = parts[0].toLongOrNull() ?: return null
    val fraction = parts.getOrNull(1)?.padEnd(2, '0')?.toLongOrNull() ?: 0L
    val max = minOf(limit, MAX_OWNER_SETTLEMENT_KOP)
    if (max < fraction || whole > (max - fraction) / 100L) return null
    return (whole * 100L + fraction).takeIf { it > 0L }
}

private fun JSONObject.bankInteger(key: String): Long? =
    when (val raw = opt(key)) {
        is Int -> raw.toLong()
        is Long -> raw
        else -> null
    }?.takeIf { it in 0..MAX_OWNER_SETTLEMENT_KOP }

private fun JSONObject.revisions(): OwnerBankRevisions =
    OwnerBankRevisions(requireNotNull(bankInteger("paid_revision")), requireNotNull(bankInteger("card_revision")))

private fun JSONObject.ownerOperation(): OwnerBankOperation = OwnerBankOperation(
    (get("id") as String).also { require(operationPattern.matches(it)) },
    get("resource") as String, get("state") as String, bankInteger("amount_kop"),
)

private fun JSONObject.ownerPage(expectedScope: String?): OwnerBankPage {
    val scope = get("test_scope") as String
    require(scopePattern.matches(scope) && (expectedScope == null || expectedScope == scope))
    val rows = getJSONArray("items")
    return OwnerBankPage(
        scope, List(rows.length()) { index ->
            val row = rows.getJSONObject(index)
            OwnerBankCheckout(
                requireNotNull(row.bankInteger("id")).also { require(it > 0) }, row.get("detached") as Boolean,
                row.opt("blocked_reason") as? String, requireNotNull(row.bankInteger("refundable_kop")),
                requireNotNull(row.bankInteger("payable_kop")), row.optJSONObject("active")?.ownerOperation(),
                row.get("can_reauthorize") as Boolean, row.get("can_cancel_unsent") as Boolean,
            )
        }, bankInteger("before"), optJSONObject("switches")?.revisions(),
    )
}

internal fun parseStoredOwnerBankCommand(record: JSONObject): OwnerBankCommand {
    val body = record.getJSONObject("body")
    val id = body.get("command_id") as String
    require(commandPattern.matches(id))
    val kind = OwnerBankSettlementKind.entries.first { it.wire == record.get("kind") }
    val amount = requireNotNull(body.bankInteger("amount_kop")).also { require(it > 0) }
    val revisions = body.optJSONObject("switches")?.revisions()
    require(kind != OwnerBankSettlementKind.Payout || revisions != null)
    return OwnerBankCommand(id, requireNotNull(record.bankInteger("checkout_id")).also { require(it > 0) },
        kind, amount, revisions)
}

internal suspend fun ApiClient.ownerBankPage(generation: Long, scope: String? = null, before: Long? = null): Result<OwnerBankPage> =
    accountSettingsRequest("GET", "$ROOT/checkouts" + (before?.let { "?before=$it" } ?: ""), generation,
        bankTestScope = scope).mapCatching { it.ownerPage(scope) }

internal suspend fun ApiClient.sendOwnerBankCommand(generation: Long, scope: String, command: OwnerBankCommand): Result<OwnerBankOperation> =
    accountSettingsRequest("POST", "$ROOT/checkouts/${command.checkoutId}/${command.kind.wire}", generation,
        command.json(), scope).mapCatching {
        it.ownerOperation().also { operation ->
            require(operation.kind == command.kind.wire && operation.amountKop == command.amountKop)
        }
    }

internal suspend fun ApiClient.ownerBankReceipt(generation: Long, scope: String, command: OwnerBankCommand): Result<OwnerBankOperation> =
    accountSettingsRequest("GET", "$ROOT/commands/${command.id}", generation, bankTestScope = scope).mapCatching { receipt ->
        val operation = receipt.getJSONObject("operation").ownerOperation()
        require(receipt.get("command_id") == command.id && receipt.bankInteger("checkout_id") == command.checkoutId &&
            operation.kind == command.kind.wire && operation.amountKop == command.amountKop)
        operation
    }

internal suspend fun ApiClient.changeOwnerBankPayout(
    generation: Long, scope: String, checkout: Long, operation: String, revisions: OwnerBankRevisions?,
): Result<OwnerBankOperation> {
    require(operationPattern.matches(operation))
    val action = if (revisions == null) "cancel-unsent" else "reauthorize"
    return accountSettingsRequest("POST", "$ROOT/checkouts/$checkout/payouts/$operation/$action", generation,
        revisions?.json(), scope).mapCatching { it.ownerOperation().also { result -> require(result.id == operation) } }
}
