package com.yuldash.app.data

import android.content.SharedPreferences
import kotlinx.coroutines.CancellationException
import org.json.JSONObject

internal enum class DriverRefusalDecision(val wire: String) {
    Junction("junction"), Cancel("cancel_without_penalty"),
}

internal data class DriverRefusalTarget(
    val kind: String,
    val agreementId: String,
    val agreementVersion: Int,
    val junctionStop: String?,
    val basePriceRubles: Int,
    val termsKey: String,
) {
    fun refuse(id: String, expectedRevision: Int) = DriverRefusalCommand(
        id, expectedRevision + 1, kind, termsKey, agreementId = agreementId, agreementVersion = agreementVersion,
    )
}

internal data class PendingDriverRefusal(
    val id: String,
    val revision: Int,
    val target: DriverRefusalTarget,
    val junctionTermsKey: String?,
    val choices: Set<DriverRefusalDecision>,
) {
    fun answer(decision: DriverRefusalDecision) = DriverRefusalCommand(
        id, revision, target.kind, target.termsKey, decision = decision,
        junctionTermsKey = if (decision == DriverRefusalDecision.Junction) requireNotNull(junctionTermsKey) else null,
    )
}

internal data class DriverRefusalState(
    val revision: Int,
    val targets: List<DriverRefusalTarget>,
    val pending: PendingDriverRefusal?,
    val canChoose: Boolean,
)

internal data class DriverRefusalReceipt(
    val id: String,
    val revision: Int,
    val kind: String,
    val junctionStop: String?,
    val basePriceRubles: Int,
    val decision: DriverRefusalDecision?,
)

/** Only the exact command and server reference are persisted. Junction names and prices are read live. */
internal data class DriverRefusalCommand(
    val id: String,
    val revision: Int,
    val kind: String,
    val termsKey: String,
    val agreementId: String? = null,
    val agreementVersion: Int? = null,
    val decision: DriverRefusalDecision? = null,
    val junctionTermsKey: String? = null,
) {
    val actor get() = if (decision == null) FallbackActor.Driver else FallbackActor.Passenger

    fun permitted(state: DriverRefusalState?): Boolean {
        state ?: return false
        val answer = decision
        return if (answer == null) {
            state.pending == null && state.revision < Int.MAX_VALUE && revision == state.revision + 1 &&
                state.targets.any { it.refuse(id, state.revision) == this }
        } else {
            val pending = state.pending ?: return false
            state.canChoose && answer in pending.choices && pending.answer(answer) == this
        }
    }

    fun body() = JSONObject().put("refusal_id", id).put("terms_key", termsKey).apply {
        if (decision == null) {
            put("expected_revision", revision - 1).put("kind", kind)
                .put("agreement_id", agreementId).put("agreement_version", agreementVersion)
        } else {
            put("revision", revision).put("decision", decision.wire)
            if (junctionTermsKey != null) put("junction_terms_key", junctionTermsKey)
        }
    }

    fun stored() = body().put("kind", kind).put("junction_terms_key", junctionTermsKey ?: JSONObject.NULL)

    fun matches(receipt: DriverRefusalReceipt) =
        receipt.id == id && receipt.revision == revision && receipt.kind == kind
}

internal fun parseSavedDriverRefusalCommand(body: JSONObject): DriverRefusalCommand {
    val decision = if (body.has("decision")) driverRefusalDecision(body.refusalText("decision")) else null
    val revision = if (decision == null) Math.addExact(body.refusalInt("expected_revision", 0), 1)
    else body.refusalInt("revision", 1)
    val junctionKey = body.refusalOptionalTermsKey("junction_terms_key")
    require((junctionKey != null) == (decision == DriverRefusalDecision.Junction))
    return DriverRefusalCommand(
        body.refusalId("refusal_id"), revision, body.refusalKind(), body.refusalTermsKey("terms_key"),
        agreementId = if (decision == null) body.refusalId("agreement_id") else null,
        agreementVersion = if (decision == null) body.refusalInt("agreement_version", 0) else null,
        decision = decision, junctionTermsKey = junctionKey,
    )
}

internal fun parseDriverRefusalState(body: JSONObject): DriverRefusalState {
    val revision = body.refusalInt("revision", 0)
    val items = body.getJSONArray("targets")
    require(items.length() <= detourKinds.size)
    require(items.length() == 0 || revision < Int.MAX_VALUE)
    val targets = List(items.length()) { items.getJSONObject(it).driverRefusalTarget() }
    require(targets.map { it.kind }.distinct().size == targets.size)
    val pending = if (body.get("pending") == JSONObject.NULL) null else body.getJSONObject("pending").let {
        val target = it.driverRefusalTarget()
        val version = it.refusalInt("revision", 1)
        require(version == revision)
        val junctionKey = it.refusalOptionalTermsKey("junction_terms_key")
        val choices = it.getJSONArray("choices")
        require(choices.length() <= DriverRefusalDecision.entries.size)
        val allowed = List(choices.length()) { index -> driverRefusalDecision(choices.get(index) as String) }.toSet()
        require(allowed.size == choices.length())
        require(DriverRefusalDecision.Junction !in allowed || target.junctionStop != null && junctionKey != null)
        PendingDriverRefusal(it.refusalId("refusal_id"), version, target, junctionKey, allowed)
    }
    val canChoose = body.get("can_choose") as Boolean
    require(!canChoose || pending != null && DriverRefusalDecision.Cancel in pending.choices)
    return DriverRefusalState(revision, targets, pending, canChoose)
}

internal fun parseDriverRefusalReceipt(body: JSONObject, id: String): DriverRefusalReceipt {
    require(body.refusalId("refusal_id") == id)
    val outcome = body.refusalOptionalText("decision")?.let(::driverRefusalDecision)
    val stop = body.refusalOptionalText("junction_stop")
    require(outcome != DriverRefusalDecision.Junction || stop != null)
    return DriverRefusalReceipt(
        id, body.refusalInt("revision", 1), body.refusalKind(), stop, body.refusalInt("base_price_rubles", 0), outcome,
    )
}

private fun JSONObject.driverRefusalTarget() = DriverRefusalTarget(
    refusalKind(), refusalId("agreement_id"), refusalInt("agreement_version", 0),
    refusalOptionalText("junction_stop"), refusalInt("base_price_rubles", 0), refusalTermsKey("terms_key"),
)

private fun driverRefusalDecision(value: String): DriverRefusalDecision =
    DriverRefusalDecision.entries.single { it.wire == value }

private fun JSONObject.refusalText(key: String): String = (get(key) as String).also { require(it.isNotBlank()) }

private fun JSONObject.refusalOptionalText(key: String): String? =
    if (get(key) == JSONObject.NULL) null else refusalText(key)

private fun JSONObject.refusalKind(): String = refusalText("kind").also { require(it in detourKinds) }

private fun JSONObject.refusalId(key: String): String = refusalText(key).also { require(it.length <= 40) }

private val refusalTermsFormat = Regex("[0-9a-f]{64}")

private fun JSONObject.refusalTermsKey(key: String): String = refusalText(key).also {
    require(refusalTermsFormat.matches(it))
}

private fun JSONObject.refusalOptionalTermsKey(key: String): String? =
    if (get(key) == JSONObject.NULL) null else refusalTermsKey(key)

private fun JSONObject.refusalInt(key: String, minimum: Int): Int =
    (get(key) as Int).also { require(it >= minimum) }

internal object DriverRefusalApi {
    private var prefs: SharedPreferences? = null

    fun prefKey(account: String) = "rideshare_driver_refusal:$account"
    fun init(storage: SharedPreferences) { prefs = storage }
    fun purge(account: String) { runCatching { checkNotNull(prefs).edit().remove(prefKey(account)).commit() } }

    private fun path(bookingId: Int) = "/bookings/$bookingId/detour/driver-refusal"

    suspend fun state(bookingId: Int, generation: Long): Result<DriverRefusalState?> =
        authorized(generation) { owner ->
            val capability = MeetingPointApi.detour(bookingId, generation)
            val error = capability.exceptionOrNull()
            if (error != null) return@authorized emptyWhenUnavailable(error)
            if (capability.getOrNull()?.driverRefusalEnabled != true) return@authorized Result.success(null)
            request(owner, "GET", path(bookingId)).fold(
                onSuccess = { runCatching { parseDriverRefusalState(it) } },
                onFailure = { emptyWhenUnavailable(it) },
            )
        }

    suspend fun saved(bookingId: Int, actor: FallbackActor, generation: Long): Result<DriverRefusalCommand?> =
        authorized(generation) { owner ->
            withOwner(owner) { current(owner, bookingId, actor) }
        }

    suspend fun replace(
        bookingId: Int, actor: FallbackActor, generation: Long,
        previous: DriverRefusalCommand?, command: DriverRefusalCommand,
    ): Result<Unit> = authorized(generation) { owner ->
        withOwner(owner) {
            require(command.actor == actor && current(owner, bookingId, actor) == previous)
            val history = read(owner)
            history.put(storeKey(bookingId, actor), command.stored())
            check(checkNotNull(prefs).edit().putString(prefKey(owner.account), history.toString()).commit())
        }
    }

    suspend fun receipt(bookingId: Int, id: String, generation: Long): Result<DriverRefusalReceipt?> =
        authorized(generation) { owner ->
            request(owner, "GET", "${path(bookingId)}/receipt?refusal_id=${android.net.Uri.encode(id)}").fold(
                onSuccess = { runCatching { parseDriverRefusalReceipt(it, id) } },
                onFailure = { if (it is ApiException && it.status == 404) Result.success(null) else Result.failure(it) },
            )
        }

    suspend fun send(bookingId: Int, command: DriverRefusalCommand, generation: Long, isCurrent: () -> Boolean):
        Result<DriverRefusalReceipt> = authorized(generation) { owner ->
        withOwner(owner) { require(current(owner, bookingId, command.actor) == command) }
            .getOrElse { return@authorized Result.failure(it) }
        check(isCurrent())
        val route = path(bookingId) + if (command.decision == null) "" else "/answer"
        request(owner, "POST", route, command.body().toString()).mapCatching {
            parseDriverRefusalReceipt(it, command.id).also { receipt ->
                require(command.matches(receipt) && (command.decision == null || receipt.decision == command.decision))
            }
        }
    }

    private fun read(owner: BookingCommandApi.CommandOwner): JSONObject =
        checkNotNull(prefs).getString(prefKey(owner.account), null)?.let(::JSONObject) ?: JSONObject()

    private fun storeKey(bookingId: Int, actor: FallbackActor) = "${actor.name}:$bookingId"

    private fun current(owner: BookingCommandApi.CommandOwner, bookingId: Int, actor: FallbackActor) =
        read(owner).optJSONObject(storeKey(bookingId, actor))?.let(::parseSavedDriverRefusalCommand)

    private fun <T> emptyWhenUnavailable(error: Throwable): Result<T?> =
        if (error is ApiException && (error.status == 404 || error.detailCode == "detour_driver_refusal_stage")) Result.success(null)
        else Result.failure(error)

    private suspend fun request(owner: BookingCommandApi.CommandOwner, method: String, path: String, body: String? = null) =
        ApiClient.bookingCommandRequest(method, path, body, owner.generation, owner.base,
            blockDuringDeletion = true, withoutAuthReplay = method == "POST")

    private suspend fun <T> withOwner(owner: BookingCommandApi.CommandOwner, action: () -> T): Result<T> =
        BookingCommandApi.withCommandOwner(owner) {
            check(BookingCommandApi.publicationAllowed(owner.generation))
            action()
        }

    private suspend fun <T> authorized(generation: Long, action: suspend (BookingCommandApi.CommandOwner) -> Result<T>): Result<T> {
        val owner = BookingCommandApi.commandOwner(generation).getOrElse { return Result.failure(it) }
        return try { action(owner) } catch (error: CancellationException) { throw error }
        catch (error: Exception) { Result.failure(error) }
    }
}
