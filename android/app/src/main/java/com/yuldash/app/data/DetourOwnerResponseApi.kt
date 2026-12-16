package com.yuldash.app.data

import android.content.SharedPreferences
import kotlinx.coroutines.CancellationException
import org.json.JSONObject

enum class DetourOwnerOutcome(val wire: String) {
    Fulfilled("fulfilled"), NotFulfilled("not_fulfilled"), CannotVerify("cannot_verify");

    internal val needsContact: Boolean get() = this != CannotVerify
}

data class DetourOwnerAnswerTarget(
    val bookingId: Int,
    val kind: String,
    val proposalId: String,
    val proposalVersion: Int,
    val boardingAt: String,
    val ownerResponseVersion: Int,
    val detourRevision: Int?,
)

data class DetourCaseOwnerAnswer(
    val outcome: DetourOwnerOutcome,
    val boardingAt: String,
    val respondedAt: String,
    val contactClaimed: Boolean,
)

internal enum class DetourOwnerEffect(val wire: String) {
    Fulfilled("fulfilled"), Recorded("recorded"), UnderReview("under_review"),
}

internal data class DetourOwnerReceipt(val effect: DetourOwnerEffect, val incidentId: Int?)

internal class DetourOwnerCommand(
    val target: DetourOwnerAnswerTarget,
    val outcome: DetourOwnerOutcome,
    contacted: Boolean,
) {
    init {
        require(!outcome.needsContact || contacted)
        require(target.ownerResponseVersion in 0 until Int.MAX_VALUE)
    }

    val snapshot = CommandFingerprint.create(
        DetourOwnerResponseApi.SCOPE, target.bookingId.toLong(), JSONObject()
            .put("kind", target.kind)
            .put("proposal_id", target.proposalId)
            .put("proposal_version", target.proposalVersion)
            .put("boarding_at", target.boardingAt)
            .put("expected_owner_response_version", target.ownerResponseVersion)
            .put("expected_detour_revision", target.detourRevision ?: JSONObject.NULL)
            .put("outcome", outcome.wire)
            .put("contacted_traveler", outcome.needsContact && contacted),
    )
}

/** A receipt reference. The detour target and original body never reach preferences. */
internal data class SavedDetourOwnerAnswer(val kind: String, val slot: CommandIntent.Slot) {
    val bookingId get() = slot.rideId
    val key get() = slot.key
    val terms get() = requireNotNull(slot.detourOwnerTerms)

    fun repeatWith(target: DetourOwnerAnswerTarget?): DetourOwnerCommand? {
        if (slot.state != CommandIntent.State.Unknown || target == null || target.bookingId != bookingId || target.kind != kind ||
            target.ownerResponseVersion != terms.replyVersion - 1 || !CommandIntent.canRetry(slot)) return null
        // A contact claim could only be reserved after the affirmative checkbox was checked.
        return DetourOwnerCommand(target, terms.outcome, contacted = terms.outcome.needsContact)
            .takeIf { it.snapshot.payloadHash == slot.hash }
    }
}

internal sealed interface DetourOwnerRecovery {
    data object Unseen : DetourOwnerRecovery
    data class Applied(val receipt: DetourOwnerReceipt) : DetourOwnerRecovery
    data class Refused(val code: String, val state: CommandIntent.State = CommandIntent.State.Rejected) : DetourOwnerRecovery
}

internal object DetourOwnerResponseApi {
    const val SCOPE = "booking.detour_owner_response"
    private var prefs: SharedPreferences? = null
    private val stores = detourKinds.associateWith { kind ->
        CommandIntent(
            read = { account -> checkNotNull(prefs).getString(prefKey(kind, account), null) },
            write = { account, value -> checkNotNull(prefs).edit().putString(prefKey(kind, account), value).commit() },
        )
    }

    fun prefKey(kind: String, account: String) = "rideshare_detour_owner_response:$kind:$account"
    fun init(storage: SharedPreferences) { prefs = storage }
    fun purge(account: String) { stores.values.forEach { store -> runCatching { store.purge(account) } } }

    suspend fun saved(bookingId: Int, kinds: Set<String>, generation: Long): Result<List<SavedDetourOwnerAnswer>> =
        authorized(generation) { owner ->
            use(owner) { kinds.mapNotNull { current(owner, bookingId, it) } }
        }

    suspend fun reserve(command: DetourOwnerCommand, generation: Long): Result<SavedDetourOwnerAnswer> =
        authorized(generation) { owner ->
            use(owner) {
                val target = command.target
                val prior = current(owner, target.bookingId, target.kind)
                val terms = CommandIntent.DetourOwnerTerms(command.outcome, target.ownerResponseVersion + 1)
                val slot = stores.getValue(target.kind).prepare(
                    owner.account, target.bookingId, command.snapshot.payloadHash, prior?.key, retry = false, detourOwnerTerms = terms,
                )
                SavedDetourOwnerAnswer(target.kind, slot)
            }
        }

    suspend fun send(saved: SavedDetourOwnerAnswer, command: DetourOwnerCommand, generation: Long): Result<DetourOwnerRecovery> =
        authorized(generation) { owner ->
            val valid = use(owner) {
                val target = command.target
                require(saved.bookingId == target.bookingId && saved.kind == target.kind &&
                    saved.terms.outcome == command.outcome && saved.terms.replyVersion - 1 == target.ownerResponseVersion)
                stores.getValue(saved.kind).prepare(owner.account, saved.bookingId, command.snapshot.payloadHash,
                    saved.key, retry = true, detourOwnerTerms = saved.terms)
            }
            if (valid.isFailure) return@authorized Result.failure(checkNotNull(valid.exceptionOrNull()))
            val reply = request(owner, "POST", "/bookings/" + saved.bookingId + "/detour/owner-response/commands/v1",
                checkNotNull(command.snapshot.wireBody), saved.key)
                .mapCatching {
                    val receipt = parseDetourOwnerReceipt(it, saved)
                    require(command.target.detourRevision == null || receipt.effect == DetourOwnerEffect.UnderReview)
                    DetourOwnerRecovery.Applied(receipt)
                }
            val result = reply.getOrNull() ?: return@authorized check(owner, saved, close = false)
            settle(owner, saved, result)
        }

    suspend fun check(saved: SavedDetourOwnerAnswer, generation: Long, close: Boolean = false): Result<DetourOwnerRecovery> =
        authorized(generation) { owner -> check(owner, saved, close) }

    private suspend fun check(
        owner: BookingCommandApi.CommandOwner, saved: SavedDetourOwnerAnswer, close: Boolean,
    ): Result<DetourOwnerRecovery> {
        val local = use(owner) {
            current(owner, saved.bookingId, saved.kind)?.takeIf { it.key == saved.key && it.slot.hash == saved.slot.hash }
                ?: throw CommandIntent.Failure(CommandIntent.Problem.Superseded)
        }.getOrElse { return Result.failure(it) }
        val closing = close && local.slot.state == CommandIntent.State.Unknown
        val path = "/command-intents/" + local.key
        val body = if (closing) JSONObject().put("scope", SCOPE).put("target_id", local.bookingId)
            .put("payload_hash", local.slot.hash).toString() else null
        val reply = request(owner, if (closing) "POST" else "GET", if (closing) "$path/close" else path, body)
            .mapCatching { parseDetourOwnerRecovery(it, local) }
            .getOrElse { return Result.failure(it) }
        if (closing && reply == DetourOwnerRecovery.Unseen) return Result.failure(IllegalStateException("Unconfirmed close"))
        return settle(owner, local, reply)
    }

    private suspend fun settle(
        owner: BookingCommandApi.CommandOwner, saved: SavedDetourOwnerAnswer, result: DetourOwnerRecovery,
    ): Result<DetourOwnerRecovery> = use(owner) {
        val local = current(owner, saved.bookingId, saved.kind)?.takeIf { it.key == saved.key }
            ?: throw CommandIntent.Failure(CommandIntent.Problem.Superseded)
        val state = when (result) {
            DetourOwnerRecovery.Unseen -> CommandIntent.State.Unknown
            is DetourOwnerRecovery.Applied -> CommandIntent.State.Applied
            is DetourOwnerRecovery.Refused -> result.state
        }
        val accepted = if (state == CommandIntent.State.Unknown) local.slot.state == state
            else stores.getValue(saved.kind).settle(owner.account, saved.slot, state)
        if (!accepted) throw CommandIntent.Failure(CommandIntent.Problem.Superseded)
        result
    }

    private fun current(owner: BookingCommandApi.CommandOwner, bookingId: Int, kind: String) =
        stores.getValue(kind).list(owner.account).firstOrNull { it.rideId == bookingId }?.let {
            requireNotNull(it.detourOwnerTerms)
            SavedDetourOwnerAnswer(kind, it)
        }

    private suspend fun request(
        owner: BookingCommandApi.CommandOwner, method: String, path: String, body: String?, key: String? = null,
    ) = ApiClient.bookingCommandRequest(method, path, body, owner.generation, owner.base, key,
        blockDuringDeletion = true, withoutAuthReplay = method == "POST")

    private suspend fun <T> use(owner: BookingCommandApi.CommandOwner, action: () -> T): Result<T> =
        BookingCommandApi.withCommandOwner(owner) {
            if (!BookingCommandApi.publicationAllowed(owner.generation)) throw CommandIntent.Failure(CommandIntent.Problem.Superseded)
            action()
        }

    private suspend fun <T> authorized(
        generation: Long, action: suspend (BookingCommandApi.CommandOwner) -> Result<T>,
    ): Result<T> {
        val owner = BookingCommandApi.commandOwner(generation).getOrElse { return Result.failure(it) }
        return try { action(owner) } catch (error: CancellationException) { throw error }
        catch (error: Exception) { Result.failure(error) }
    }
}

internal fun parseDetourOwnerRecovery(body: JSONObject, saved: SavedDetourOwnerAnswer): DetourOwnerRecovery {
    require(listOf("scope", "ref_id", "ref_kind", "current", "result_code").all(body::has))
    val unreferenced = body.isNull("ref_id") && body.isNull("ref_kind") && body.isNull("current")
    val state = body.getString("state")
    if (state == "unseen") {
        require(unreferenced && body.isNull("scope") && body.isNull("result_code"))
        return DetourOwnerRecovery.Unseen
    }
    require(body.getString("scope") == DetourOwnerResponseApi.SCOPE)
    return when (state) {
        "applied" -> {
            require(body.getString("ref_kind") == "booking" && body.strictInt("ref_id", 1) == saved.bookingId)
            if (body.isNull("current")) {
                require(body.getString("result_code") == "idempotency_result_gone")
                DetourOwnerRecovery.Refused("idempotency_result_gone", CommandIntent.State.Applied)
            } else {
                require(body.isNull("result_code"))
                DetourOwnerRecovery.Applied(parseDetourOwnerReceipt(body.getJSONObject("current"), saved))
            }
        }
        "rejected", "closed_no_effect" -> {
            require(unreferenced)
            DetourOwnerRecovery.Refused(body.getString("result_code"),
                if (state == "rejected") CommandIntent.State.Rejected else CommandIntent.State.Closed)
        }
        else -> error("Unknown owner response state")
    }
}

internal fun JSONObject.detourOwnerAnswerTarget(): DetourOwnerAnswerTarget? = runCatching {
    DetourOwnerAnswerTarget(
        bookingId = strictInt("booking_id", 1),
        kind = (get("kind") as String).also { require(it in detourKinds) },
        proposalId = ownerResponseString("proposal_id"),
        proposalVersion = strictInt("proposal_version", 1),
        boardingAt = ownerResponseString("boarding_at"),
        ownerResponseVersion = strictInt("expected_owner_response_version", 0).also { require(it < Int.MAX_VALUE) },
        detourRevision = if (isNull("expected_detour_revision")) null else strictInt("expected_detour_revision", 0),
    )
}.getOrNull()

internal fun JSONObject.detourCaseOwnerAnswer(): DetourCaseOwnerAnswer? = runCatching {
    DetourCaseOwnerAnswer(
        outcome = DetourOwnerOutcome.entries.single { it.wire == get("outcome") },
        boardingAt = ownerResponseString("boarding_at"),
        respondedAt = ownerResponseString("responded_at"),
        contactClaimed = get("contact_claimed") as Boolean,
    )
}.getOrNull()

internal fun JSONObject.detourRevision(): Int? = (opt("detour_revision") as? Int)?.takeIf { it >= 0 }

private fun parseDetourOwnerReceipt(body: JSONObject, saved: SavedDetourOwnerAnswer): DetourOwnerReceipt {
    require(body.get("kind") == saved.kind && body.get("outcome") == saved.terms.outcome.wire)
    require(body.strictInt("version", 1) == saved.terms.replyVersion)
    body.ownerResponseString("responded_at")
    val effect = DetourOwnerEffect.entries.single { it.wire == body.get("effect") }
    val incidentId = if (body.isNull("incident_id")) null else body.strictInt("incident_id", 1)
    require((effect == DetourOwnerEffect.UnderReview) == (incidentId != null))
    require(effect != DetourOwnerEffect.Fulfilled || saved.terms.outcome == DetourOwnerOutcome.Fulfilled)
    return DetourOwnerReceipt(effect, incidentId)
}

private fun JSONObject.strictInt(key: String, min: Int): Int = (get(key) as Int).also { require(it >= min) }

private fun JSONObject.ownerResponseString(key: String): String = (get(key) as String).also {
    require(it.isNotBlank() && it.length <= 40)
}
