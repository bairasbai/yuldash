package com.yuldash.app.data

import android.content.SharedPreferences
import java.time.Instant
import kotlinx.coroutines.CancellationException
import org.json.JSONObject

private val coverTermsKey = Regex("[a-f0-9]{64}")
private val coverAcceptedTime = Regex("\\d{4}-\\d\\d-\\d\\dT\\d\\d:\\d\\d:\\d\\d(?:\\.\\d{1,6})?Z")

internal fun isShortfallCoverKey(value: String) = coverTermsKey.matches(value)

internal data class ShortfallCoverPreview(
    val termsKey: String, val sides: List<String>, val totalRubles: Int, val maximumRubles: Int,
) {
    fun command(bookingId: Int) = CommandFingerprint.create(
        ShortfallCoverApi.SCOPE, bookingId.toLong(),
        JSONObject().put("terms_key", termsKey).put("total_rubles", totalRubles),
    )
}

internal data class ShortfallCoverReceipt(val preview: ShortfallCoverPreview, val acceptedAt: Instant)

internal fun parseShortfallCoverPreview(body: JSONObject): ShortfallCoverPreview {
    val termsKey = (body.get("terms_key") as String).also { require(isShortfallCoverKey(it)) }
    val sides = body.getJSONArray("sides")
    require(sides.length() in 1..detourKinds.size)
    val ordered = List(sides.length()) { sides.get(it) as String }
    require(detourKinds.filter { it in ordered } == ordered)
    val total = (body.get("total_rubles") as Int).also { require(it >= 0) }
    val maximum = (body.get("maximum_rubles") as Int).also { require(it >= total) }
    return ShortfallCoverPreview(termsKey, ordered, total, maximum)
}

internal fun parseShortfallCoverReceipt(body: JSONObject): ShortfallCoverReceipt {
    val accepted = (body.get("accepted_at") as String).also { require(coverAcceptedTime.matches(it)) }
    return ShortfallCoverReceipt(parseShortfallCoverPreview(body), Instant.parse(accepted))
}

internal data class SavedShortfallCover(val slot: CommandIntent.Slot) {
    val bookingId get() = slot.rideId
    val termsKey get() = requireNotNull(slot.detourCoverTermsKey)
    fun matches(preview: ShortfallCoverPreview) = preview.termsKey == termsKey &&
        preview.command(bookingId).payloadHash == slot.hash

    fun canRetry(preview: ShortfallCoverPreview?) = slot.state == CommandIntent.State.Unknown &&
        CommandIntent.canRetry(slot) && preview != null && matches(preview)
}

internal sealed interface ShortfallCoverResult {
    data object Unseen : ShortfallCoverResult
    data class Applied(val receipt: ShortfallCoverReceipt) : ShortfallCoverResult
    data class Refused(val state: CommandIntent.State) : ShortfallCoverResult
}

internal object ShortfallCoverApi {
    const val SCOPE = "booking.detour_shortfall_cover"
    private var prefs: SharedPreferences? = null
    private val store = CommandIntent(
        read = { account -> checkNotNull(prefs).getString(prefKey(account), null) },
        write = { account, value -> checkNotNull(prefs).edit().putString(prefKey(account), value).commit() },
    )

    fun prefKey(account: String) = "rideshare_detour_shortfall_cover:$account"
    fun init(storage: SharedPreferences) { prefs = storage }
    fun purge(account: String) { runCatching { store.purge(account) } }

    suspend fun saved(bookingId: Int, generation: Long): Result<SavedShortfallCover?> = authorized(generation) { owner ->
        use(owner) { current(owner, bookingId) }
    }

    suspend fun preview(bookingId: Int, generation: Long): Result<ShortfallCoverPreview?> =
        authorized(generation) { owner ->
            request(owner, "GET", "/bookings/$bookingId/detour/shortfall/cover-preview")
                .fold(onSuccess = { body ->
                    // An older server can still support the read-only preview.
                    if (body.has("terms_key")) runCatching { parseShortfallCoverPreview(body) } else Result.success(null)
                }, onFailure = { error ->
                    if (error is ApiException && error.status in setOf(404, 409)) Result.success(null)
                    else Result.failure(error)
                })
        }

    suspend fun reserve(bookingId: Int, preview: ShortfallCoverPreview, generation: Long): Result<SavedShortfallCover> =
        authorized(generation) { owner ->
            use(owner) {
                val prior = current(owner, bookingId)
                if (prior?.termsKey == preview.termsKey && prior.slot.state == CommandIntent.State.Applied) {
                    throw CommandIntent.Failure(CommandIntent.Problem.Superseded, prior.slot)
                }
                val command = preview.command(bookingId)
                SavedShortfallCover(store.prepare(owner.account, bookingId, command.payloadHash, prior?.slot?.key,
                    retry = false, detourCoverTermsKey = preview.termsKey))
            }
        }

    suspend fun send(saved: SavedShortfallCover, preview: ShortfallCoverPreview, generation: Long,
                     isCurrent: () -> Boolean): Result<ShortfallCoverResult> = authorized(generation) { owner ->
        val command = preview.command(saved.bookingId)
        val valid = use(owner) {
            require(saved.matches(preview))
            store.prepare(owner.account, saved.bookingId, command.payloadHash, saved.slot.key, retry = true,
                detourCoverTermsKey = saved.termsKey)
        }
        if (valid.isFailure) return@authorized Result.failure(checkNotNull(valid.exceptionOrNull()))
        if (!isCurrent()) return@authorized Result.failure(CommandIntent.Failure(CommandIntent.Problem.Superseded))
        val path = "/bookings/" + saved.bookingId + "/commands/v1/accept-detour-shortfall-cover"
        val response = request(owner, "POST", path, command.wireBody, saved.slot.key)
            .mapCatching {
                parseShortfallCoverReceipt(it).also { receipt -> require(receipt.preview == preview) }
            }
        val receipt = response.getOrNull() ?: return@authorized check(owner, saved)
        settle(owner, saved, ShortfallCoverResult.Applied(receipt))
    }

    suspend fun check(saved: SavedShortfallCover, generation: Long): Result<ShortfallCoverResult> =
        authorized(generation) { owner -> check(owner, saved) }

    suspend fun close(saved: SavedShortfallCover, generation: Long, isCurrent: () -> Boolean): Result<ShortfallCoverResult> =
        authorized(generation) { owner ->
            val prior = check(owner, saved).getOrElse { return@authorized Result.failure(it) }
            if (prior != ShortfallCoverResult.Unseen) return@authorized Result.success(prior)
            val current = use(owner) { requireCurrent(owner, saved) }.getOrElse { return@authorized Result.failure(it) }
            if (!isCurrent() || current.slot.state != CommandIntent.State.Unknown) {
                return@authorized Result.failure(CommandIntent.Failure(CommandIntent.Problem.Superseded))
            }
            val body = JSONObject().put("scope", SCOPE).put("target_id", current.bookingId)
                .put("payload_hash", current.slot.hash)
            val response = request(owner, "POST", "/command-intents/" + current.slot.key + "/close", body.toString())
                .getOrElse { return@authorized check(owner, current) }
            // A late original request can win the lock. Read its immutable receipt.
            if (response.opt("state") == "applied") return@authorized check(owner, current)
            val result = parseShortfallCoverIntent(response, current)
            require(result != ShortfallCoverResult.Unseen)
            settle(owner, current, result)
        }

    private suspend fun check(owner: BookingCommandApi.CommandOwner, saved: SavedShortfallCover): Result<ShortfallCoverResult> {
        val stored = use(owner) { requireCurrent(owner, saved) }.getOrElse { return Result.failure(it) }
        val path = "/bookings/" + stored.bookingId + "/detour/shortfall/cover-receipt?terms_key=" + stored.termsKey
        val response = request(owner, "GET", path)
        val receipt = response.getOrNull()
        if (receipt != null) {
            val parsed = parseShortfallCoverReceipt(receipt)
            require(stored.matches(parsed.preview))
            return settle(owner, stored, ShortfallCoverResult.Applied(parsed))
        }
        val error = response.exceptionOrNull()
        if (error !is ApiException || error.status != 404) return Result.failure(checkNotNull(error))
        val intent = request(owner, "GET", "/command-intents/" + stored.slot.key)
            .getOrElse { return Result.failure(it) }
        return settle(owner, stored, parseShortfallCoverIntent(intent, stored))
    }

    private suspend fun settle(owner: BookingCommandApi.CommandOwner, saved: SavedShortfallCover,
                               result: ShortfallCoverResult): Result<ShortfallCoverResult> = use(owner) {
        val current = requireCurrent(owner, saved)
        val settled = when (result) {
            ShortfallCoverResult.Unseen -> current.slot.state == CommandIntent.State.Unknown
            is ShortfallCoverResult.Applied -> store.settle(owner.account, saved.slot, CommandIntent.State.Applied)
            is ShortfallCoverResult.Refused -> store.settle(owner.account, saved.slot, result.state)
        }
        if (!settled) throw CommandIntent.Failure(CommandIntent.Problem.Superseded)
        result
    }

    private fun current(owner: BookingCommandApi.CommandOwner, bookingId: Int) =
        store.list(owner.account).firstOrNull { it.rideId == bookingId }?.let { SavedShortfallCover(it) }

    private fun requireCurrent(owner: BookingCommandApi.CommandOwner, saved: SavedShortfallCover) =
        current(owner, saved.bookingId)?.takeIf { it.slot.key == saved.slot.key && it.slot.hash == saved.slot.hash }
            ?: throw CommandIntent.Failure(CommandIntent.Problem.Superseded)

    private suspend fun request(owner: BookingCommandApi.CommandOwner, method: String, path: String,
                                body: String? = null, key: String? = null) =
        ApiClient.bookingCommandRequest(method, path, body, owner.generation, owner.base, key,
            blockDuringDeletion = true, withoutAuthReplay = method == "POST")

    private suspend fun <T> use(owner: BookingCommandApi.CommandOwner, action: () -> T): Result<T> =
        BookingCommandApi.withCommandOwner(owner) {
            if (!BookingCommandApi.publicationAllowed(owner.generation)) {
                throw CommandIntent.Failure(CommandIntent.Problem.Superseded)
            }
            action()
        }

    private suspend fun <T> authorized(generation: Long, action: suspend (BookingCommandApi.CommandOwner) -> Result<T>): Result<T> {
        val owner = BookingCommandApi.commandOwner(generation).getOrElse { return Result.failure(it) }
        return try { action(owner) } catch (error: CancellationException) { throw error }
        catch (error: Exception) { Result.failure(error) }
    }
}

internal fun parseShortfallCoverIntent(body: JSONObject, saved: SavedShortfallCover): ShortfallCoverResult {
    require(listOf("scope", "ref_id", "ref_kind", "current", "result_code").all(body::has))
    val unreferenced = body.isNull("ref_id") && body.isNull("ref_kind") && body.isNull("current")
    val state = body.getString("state")
    if (state == "unseen") {
        require(unreferenced && body.isNull("scope") && body.isNull("result_code"))
        return ShortfallCoverResult.Unseen
    }
    require(body.get("scope") == ShortfallCoverApi.SCOPE && body.get("target_id") == saved.bookingId &&
        body.get("payload_hash") == saved.slot.hash)
    return when (state) {
        "rejected", "closed_no_effect" -> {
            require(unreferenced && body.get("result_code") is String)
            val terminal = if (state == "rejected") CommandIntent.State.Rejected else CommandIntent.State.Closed
            ShortfallCoverResult.Refused(terminal)
        }
        "applied" -> {
            require(body.get("ref_kind") == "booking" && body.get("ref_id") == saved.bookingId)
            val current = body.optJSONObject("current")
            if (current != null) {
                require(body.isNull("result_code") && current.opt("accepted") == true &&
                    current.get("terms_key") == saved.termsKey)
                error("Recorded shortfall cover is not readable yet")
            }
            require(body.get("result_code") == "idempotency_result_gone")
            ShortfallCoverResult.Refused(CommandIntent.State.Applied)
        }
        else -> error("Unknown shortfall cover intent state")
    }
}
