package com.yuldash.app.data

import android.content.SharedPreferences
import java.util.UUID
import org.json.JSONArray
import org.json.JSONObject

internal enum class BookingDecisionAction(val scope: String, val endpoint: String, val driverStatus: String? = null) {
    Confirm("booking.confirm", "confirm"), ConfirmAssisted("booking.confirm", "confirm-boarding-assistance"),
    ConfirmBaggage("booking.confirm", "confirm-baggage-surcharge"),
    Decline("booking.cancel", "cancel"),
    PassengerCancel("booking.cancel", "cancel"),
    PassengerCancelShortfall("booking.detour_shortfall_cancel", "cancel-detour-shortfall"),
    PassengerShortfallJunction("booking.detour_shortfall_junction", "choose-detour-shortfall-junction"),
    NoShow("booking.no_show", "no-show"),
    Boarded("booking.driver_status", "driver-status", "boarded"),
    DriverDone("booking.driver_status", "driver-status", "done");

    val isPassengerCancellation: Boolean get() = this == PassengerCancel || this == PassengerCancelShortfall
    val forPassenger: Boolean get() = isPassengerCancellation || this == PassengerShortfallJunction
    val needsTerms: Boolean get() = this == Decline || this == ConfirmBaggage || forPassenger
    val privateHold: TripPrivateCommandKind? get() = when (this) {
        PassengerCancelShortfall -> TripPrivateCommandKind.ShortfallCancellation
        PassengerShortfallJunction -> TripPrivateCommandKind.ShortfallJunction
        else -> null
    }
}

internal data class PassengerCancellationTerms(
    val owner: BookingCommandApi.CommandOwner,
    val bookingId: Int,
    val status: String,
    val consequence: String,
    val termsKey: String,
    val action: BookingDecisionAction = BookingDecisionAction.PassengerCancel,
)

internal data class ShortfallJunctionTerms(
    val owner: BookingCommandApi.CommandOwner,
    val bookingId: Int,
    val meetingVersion: Int,
    val stop: String,
    val side: String,
    val termsKey: String,
    val requestedSide: String? = null,
)

private val passengerReasons = setOf("", "plans_changed", "found_other", "driver_no_response")

internal data class BookingDecision(
    val bookingId: Int, val action: BookingDecisionAction, val key: String, val hash: String,
    val createdAt: Long, val state: CommandIntent.State, val termsKey: String? = null, val reason: String? = null,
    val junctionSide: String? = null,
)

internal data class BookingDecisionOutcome(
    val state: CommandIntent.State,
    val bookingStatus: String? = null,
    val declined: Boolean = false,
    val rejectionMessage: String? = null,
    val contactThenCancel: Boolean = false,
    val rejectionCode: String? = null,
    val noShow: Boolean = false,
    val noShowRefusal: ApiException? = null,
    val appliedDriverStatus: String? = null,
    val boarding: BoardingResult? = null,
    val driverStatusRefusal: ApiException? = null,
    val meetingVersion: Int? = null,
)

internal class BookingDecisionFailure(
    val problem: CommandIntent.Problem, val original: ApiException? = null, val rejectionCode: String? = null,
) :
    IllegalStateException(problem.name)

internal class BookingDecisionStore(
    private val read: (String) -> String?,
    private val write: (String, String?) -> Boolean,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    companion object {
        private const val MAX_SLOTS = 64
        private const val RETRY_MS = 24 * 60 * 60 * 1000L
        private val keyPattern = Regex("cmd1_[a-f0-9-]{36}")
        val hashPattern = Regex("[a-f0-9]{64}")
        fun prefKey(account: String) = "rideshare_driver_decisions:$account"
    }

    private val failed = mutableSetOf<String>()

    fun list(account: String): List<BookingDecision> = storage {
        check(account !in failed)
        val array = read(account)?.let(::JSONArray) ?: return@storage emptyList()
        require(array.length() <= MAX_SLOTS)
        List(array.length()) { index ->
            val row = array.getJSONObject(index)
            BookingDecision(row.getInt("booking_id"), BookingDecisionAction.valueOf(row.getString("action")),
                row.getString("key"), row.getString("hash"), row.getLong("created"),
                CommandIntent.State.valueOf(row.getString("state")), row.opt("terms_key") as? String,
                row.opt("reason") as? String, if (row.has("junction_side")) row.get("junction_side") as String else null).also {
                require(it.bookingId > 0 && it.createdAt >= 0 && it.key.matches(keyPattern) && it.hash.matches(hashPattern))
                require(if (it.action.needsTerms) it.termsKey?.matches(hashPattern) == true else it.termsKey == null)
                require(if (it.action == BookingDecisionAction.PassengerCancel) it.reason in passengerReasons else it.reason == null)
                require(it.junctionSide == null ||
                    (it.action == BookingDecisionAction.PassengerShortfallJunction && it.junctionSide in detourKinds))
            }
        }.also { require(it.map(BookingDecision::bookingId).distinct().size == it.size) }
    }

    fun reserve(
        account: String, bookingId: Int, action: BookingDecisionAction, hash: String,
        previousKey: String?, termsKey: String?, reason: String? = null, junctionSide: String? = null,
    ): BookingDecision {
        val rows = list(account)
        val prior = rows.find { it.bookingId == bookingId }
        if (prior?.state == CommandIntent.State.Unknown || prior?.key != previousKey) {
            throw BookingDecisionFailure(CommandIntent.Problem.Superseded)
        }
        val updated = rows.filter { it.bookingId != bookingId }.toMutableList()
        if (updated.size >= MAX_SLOTS) {
            val evict = updated.indexOfFirst { it.state != CommandIntent.State.Unknown }
            if (evict < 0) throw BookingDecisionFailure(CommandIntent.Problem.Full)
            updated.removeAt(evict)
        }
        val decision = BookingDecision(bookingId, action, CommandFingerprint.KEY_PREFIX + UUID.randomUUID(),
            hash, clock(), CommandIntent.State.Unknown, termsKey, reason, junctionSide)
        save(account, updated + decision)
        return decision
    }

    fun repeat(account: String, decision: BookingDecision): BookingDecision {
        val current = list(account).find { it.bookingId == decision.bookingId }
        if (current?.key != decision.key || current.state != CommandIntent.State.Unknown) {
            throw BookingDecisionFailure(CommandIntent.Problem.Superseded)
        }
        if (clock() - current.createdAt !in 0L until RETRY_MS) throw BookingDecisionFailure(CommandIntent.Problem.Expired)
        return current
    }

    fun settle(account: String, decision: BookingDecision, state: CommandIntent.State): Boolean {
        val rows = list(account)
        val current = rows.find { it.bookingId == decision.bookingId }
        if (current?.key != decision.key) return false
        if (current.state != CommandIntent.State.Unknown || state == CommandIntent.State.Unknown) return current.state == state
        save(account, rows.map { if (it == current) current.copy(state = state) else it })
        return true
    }

    fun purge(account: String) {
        persist(account, null)
        failed.remove(account)
    }

    private fun save(account: String, rows: List<BookingDecision>) {
        val array = JSONArray()
        rows.forEach {
            array.put(JSONObject().put("booking_id", it.bookingId).put("action", it.action.name)
                .put("key", it.key).put("hash", it.hash).put("created", it.createdAt).put("state", it.state.name)
                .put("terms_key", it.termsKey).put("reason", it.reason).put("junction_side", it.junctionSide))
        }
        persist(account, array.toString())
    }

    private fun persist(account: String, value: String?) = storage {
        try { check(write(account, value)) } catch (error: Exception) {
            failed.add(account)
            throw error
        }
    }

    private inline fun <T> storage(action: () -> T): T = try { action() } catch (_: Exception) {
        throw BookingDecisionFailure(CommandIntent.Problem.Storage)
    }
}

internal object BookingDecisionApi {
    private var prefs: SharedPreferences? = null
    private val store = BookingDecisionStore(
        read = { account -> checkNotNull(prefs).getString(BookingDecisionStore.prefKey(account), null) },
        write = { account, value -> checkNotNull(prefs).edit().putString(BookingDecisionStore.prefKey(account), value).commit() },
    )

    fun init(storage: SharedPreferences) { prefs = storage }
    fun purge(account: String) { runCatching { store.purge(account) } }

    suspend fun pending(generation: Long, passenger: Boolean = false): Result<List<BookingDecision>> = authorized(generation) { owner ->
        use(owner) { store.list(owner.account).filter {
            it.state == CommandIntent.State.Unknown && it.action.forPassenger == passenger
        } }
    }

    suspend fun decide(
        generation: Long, id: Int, action: BookingDecisionAction, baggageVersion: String? = null,
    ): Result<BookingDecisionOutcome> =
        authorized(generation) { owner ->
            require(id > 0 && !action.forPassenger)
            require(if (action == BookingDecisionAction.ConfirmBaggage)
                baggageVersion?.matches(baggageFareVersion) == true else baggageVersion == null)
            val prior = use(owner) { store.list(owner.account).find { it.bookingId == id } }
                .getOrElse { return@authorized Result.failure(it) }
            if (prior?.action?.forPassenger == true) {
                return@authorized Result.failure(BookingDecisionFailure(CommandIntent.Problem.Changed))
            }
            if (prior?.state == CommandIntent.State.Unknown) return@authorized check(owner, prior, false)
            if (prior?.state == CommandIntent.State.Applied && !newStageAllowed(owner, prior, action)) {
                return@authorized check(owner, prior, false)
            }
            if (action == BookingDecisionAction.ConfirmBaggage &&
                request(owner, "GET", "/bookings/capabilities").getOrNull()?.opt("baggage_surcharge") != true) {
                return@authorized Result.failure(BookingDecisionFailure(CommandIntent.Problem.Rejected,
                    rejectionCode = BOOKING_BAGGAGE_UNAVAILABLE))
            }
            val terms = if (action == BookingDecisionAction.Decline) {
                val actor = request(owner, "GET", "/bookings/$id/role").getOrElse { return@authorized Result.failure(it) }
                if (actor.optString("role") != "driver") {
                    return@authorized Result.failure(BookingDecisionFailure(CommandIntent.Problem.Changed))
                }
                val preview = request(owner, "GET", "/bookings/$id/cancel-preview").getOrElse { return@authorized Result.failure(it) }
                if (preview.optString("booking_status") != "pending") {
                    return@authorized Result.failure(BookingDecisionFailure(CommandIntent.Problem.Changed))
                }
                preview.getString("terms_key")
            } else baggageVersion
            val snapshot = CommandFingerprint.create(action.scope, id.toLong(), body(action, terms))
            val decision = use(owner) { store.reserve(owner.account, id, action, snapshot.payloadHash, prior?.key, terms) }
                .getOrElse { return@authorized Result.failure(it) }
            send(owner, decision)
        }

    private suspend fun newStageAllowed(
        owner: BookingCommandApi.CommandOwner,
        prior: BookingDecision,
        action: BookingDecisionAction,
    ): Boolean = when (prior.action) {
        BookingDecisionAction.Confirm, BookingDecisionAction.ConfirmAssisted, BookingDecisionAction.ConfirmBaggage ->
            action == BookingDecisionAction.NoShow || action.driverStatus != null
        BookingDecisionAction.Boarded -> when (action) {
            BookingDecisionAction.DriverDone -> true
            BookingDecisionAction.Boarded, BookingDecisionAction.NoShow -> {
                val actor = request(owner, "GET", "/bookings/${prior.bookingId}/role").getOrThrow()
                actor.optString("role") == "driver" && actor.optString("status") == "confirmed" && correctedBoarding(actor)
            }
            else -> false
        }
        else -> false
    }

    suspend fun repeat(
        generation: Long, decision: BookingDecision, canSend: () -> Boolean = { true },
    ): Result<BookingDecisionOutcome> =
        authorized(generation) { owner ->
            val current = use(owner) { store.repeat(owner.account, decision) }.getOrElse { return@authorized Result.failure(it) }
            send(owner, current, canSend)
        }

    suspend fun check(generation: Long, decision: BookingDecision, close: Boolean): Result<BookingDecisionOutcome> =
        authorized(generation) { owner -> check(owner, decision, close) }

    suspend fun preparePassengerCancellation(
        generation: Long, id: Int, status: String, shortfall: Boolean = false,
    ): Result<PassengerCancellationTerms> =
        authorized(generation) { owner ->
            require(id > 0 && status in setOf("pending", "confirmed") && (!shortfall || status == "confirmed"))
            val saved = use(owner) { store.list(owner.account).find { it.bookingId == id } }
                .getOrElse { return@authorized Result.failure(it) }
            if (saved?.state == CommandIntent.State.Unknown) {
                return@authorized Result.failure(BookingDecisionFailure(CommandIntent.Problem.Unknown))
            }
            val actor = request(owner, "GET", "/bookings/$id/role").getOrElse { return@authorized Result.failure(it) }
            if (actor.optString("role") != "passenger" || (shortfall && actor.optString("status") != status)) {
                return@authorized Result.failure(BookingDecisionFailure(CommandIntent.Problem.Changed))
            }
            val previewPath = if (shortfall) "detour/shortfall/cancel-preview" else "cancel-preview"
            request(owner, "GET", "/bookings/$id/$previewPath").mapCatching { preview ->
                val consequence = preview.optString("consequence")
                val action = if (shortfall) {
                    if (consequence != "no_penalty") throw BookingDecisionFailure(CommandIntent.Problem.Changed)
                    BookingDecisionAction.PassengerCancelShortfall
                } else {
                    if (preview.optString("booking_status") != status || consequence !in setOf("early", "late", "driver_departed")) {
                        throw BookingDecisionFailure(CommandIntent.Problem.Changed)
                    }
                    BookingDecisionAction.PassengerCancel
                }
                val terms = preview.getString("terms_key")
                require(terms.matches(BookingDecisionStore.hashPattern))
                PassengerCancellationTerms(owner, id, status, consequence, terms, action)
            }
        }

    suspend fun cancelPassenger(
        generation: Long, terms: PassengerCancellationTerms, reason: String, canSend: () -> Boolean = { true },
    ): Result<BookingDecisionOutcome> =
        authorized(generation) { owner ->
            if (owner != terms.owner) return@authorized Result.failure(BookingDecisionFailure(CommandIntent.Problem.Superseded))
            val action = terms.action
            require(action.isPassengerCancellation && reason in passengerReasons)
            val storedReason = reason.takeIf { action == BookingDecisionAction.PassengerCancel }
            val id = terms.bookingId
            val prior = use(owner) { store.list(owner.account).find { it.bookingId == id } }
                .getOrElse { return@authorized Result.failure(it) }
            if (prior != null && prior.action.isPassengerCancellation &&
                prior.state in setOf(CommandIntent.State.Unknown, CommandIntent.State.Applied)) {
                return@authorized check(owner, prior, false)
            }
            if (prior?.state == CommandIntent.State.Unknown) {
                return@authorized Result.failure(BookingDecisionFailure(CommandIntent.Problem.Changed))
            }
            val snapshot = CommandFingerprint.create(action.scope, id.toLong(), body(action, terms.termsKey, storedReason))
            val decision = use(owner) { store.reserve(owner.account, id, action, snapshot.payloadHash, prior?.key, terms.termsKey, storedReason) }
                .getOrElse { return@authorized Result.failure(it) }
            send(owner, decision, canSend)
        }

    suspend fun previewShortfallJunction(generation: Long, id: Int, side: String? = null): Result<ShortfallJunctionTerms?> =
        authorized(generation) { owner ->
            require(id > 0 && (side == null || side in detourKinds))
            val query = side?.let { "?side=$it" }.orEmpty()
            val response = request(owner, "GET", "/bookings/$id/detour/shortfall/junction-preview$query")
            val refusal = response.exceptionOrNull() as? ApiException
            if (refusal?.status == 404 || refusal?.detailCode == "detour_shortfall_junction_unavailable") {
                return@authorized Result.success(null)
            }
            response.mapCatching { preview ->
                if (!preview.has("terms_key")) return@mapCatching null
                val version = preview.get("meeting_version") as Int
                val stop = preview.get("stop") as String
                val previewSide = preview.get("side") as String
                val termsKey = preview.get("terms_key") as String
                require(version >= 0 && stop.isNotBlank() && stop.length <= 160 && previewSide in detourKinds &&
                    (side == null || side == previewSide) &&
                    termsKey.matches(BookingDecisionStore.hashPattern))
                ShortfallJunctionTerms(owner, id, version, stop, previewSide, termsKey, requestedSide = side)
            }
        }

    suspend fun chooseShortfallJunction(
        generation: Long, terms: ShortfallJunctionTerms, canSend: () -> Boolean,
    ): Result<BookingDecisionOutcome> = authorized(generation) { owner ->
        if (owner != terms.owner) return@authorized Result.failure(BookingDecisionFailure(CommandIntent.Problem.Superseded))
        require(terms.requestedSide == null || terms.requestedSide == terms.side)
        val id = terms.bookingId
        val action = BookingDecisionAction.PassengerShortfallJunction
        val decision = use(owner) {
            val prior = store.list(owner.account).find { it.bookingId == id }
            val fingerprint = CommandFingerprint.create(
                action.scope, id.toLong(), body(action, terms.termsKey, junctionSide = terms.requestedSide),
            )
            store.reserve(owner.account, id, action, fingerprint.payloadHash, prior?.key, terms.termsKey,
                junctionSide = terms.requestedSide)
        }.getOrElse { return@authorized Result.failure(it) }
        send(owner, decision, canSend)
    }

    private suspend fun updatePassportHold(
        owner: BookingCommandApi.CommandOwner, decision: BookingDecision, held: Boolean,
    ): Boolean {
        val ticket = OfflineTripSnapshots.ticket()?.takeIf {
            it.owner.generation == owner.generation && it.owner.userId == owner.userId &&
                snapshotOrigin(owner.base) == it.owner.origin
        } ?: return false
        val kind = decision.action.privateHold ?: return false
        return OfflineTripSnapshots.coldPassport.setPrivateCommandHold(ticket, decision.bookingId, decision.key, held, kind)
    }

    private suspend fun send(
        owner: BookingCommandApi.CommandOwner, decision: BookingDecision, canSend: () -> Boolean = { true },
    ): Result<BookingDecisionOutcome> {
        val snap = CommandFingerprint.create(
            decision.action.scope, decision.bookingId.toLong(),
            body(decision.action, decision.termsKey, decision.reason, decision.junctionSide),
        )
        require(snap.payloadHash == decision.hash)
        if (decision.action.privateHold != null) {
            if (!updatePassportHold(owner, decision, held = true)) {
                return Result.failure(BookingDecisionFailure(CommandIntent.Problem.Storage))
            }
            if (!canSend()) return Result.failure(BookingDecisionFailure(CommandIntent.Problem.Superseded))
        }
        val path = "/bookings/" + decision.bookingId + "/commands/v1/" + decision.action.endpoint
        val response = request(owner, "POST", path, snap.wireBody, decision.key,
            withoutAuthReplay = decision.action == BookingDecisionAction.ConfirmBaggage).mapCatching {
            booking(it, decision, owner.userId)
        }
        val result = response.getOrNull()
        if (result != null) {
            return if (decision.action == BookingDecisionAction.PassengerShortfallJunction) check(owner, decision, false)
            else settle(owner, decision, result)
        }
        val refusal = response.exceptionOrNull() as? ApiException
        if (refusal != null && refusal.status in 400..499 && refusal.status !in setOf(401, 404, 405, 408, 429)) {
            val checked = check(owner, decision, false).getOrNull()
            if (checked != null && checked.state != CommandIntent.State.Unknown) {
                return Result.success(if (checked.state == CommandIntent.State.Rejected) checked.copy(
                    rejectionMessage = refusal.message,
                    noShowRefusal = refusal.takeIf { decision.action == BookingDecisionAction.NoShow },
                    driverStatusRefusal = refusal.takeIf { decision.action.driverStatus != null },
                ) else checked)
            }
        }
        return Result.failure(BookingDecisionFailure(CommandIntent.Problem.Unknown, refusal))
    }

    private suspend fun check(owner: BookingCommandApi.CommandOwner, decision: BookingDecision, close: Boolean): Result<BookingDecisionOutcome> {
        val current = use(owner) { store.list(owner.account).find { it.bookingId == decision.bookingId } }
            .getOrElse { return Result.failure(it) }
        if (current?.key != decision.key || (close && current.state != CommandIntent.State.Unknown)) {
            return Result.failure(BookingDecisionFailure(CommandIntent.Problem.Superseded))
        }
        val scope = current.action.scope
        val path = "/command-intents/" + current.key + if (close) "/close" else ""
        val body = if (close) JSONObject().put("scope", scope).put("target_id", current.bookingId)
            .put("payload_hash", current.hash).toString() else null
        val outcome = request(owner, if (close) "POST" else "GET", path, body,
            withoutAuthReplay = close && current.action == BookingDecisionAction.ConfirmBaggage)
            .mapCatching { receipt(it, current, owner.userId, close) }.getOrElse { return Result.failure(it) }
        return settle(owner, current, outcome)
    }

    private suspend fun settle(owner: BookingCommandApi.CommandOwner, decision: BookingDecision, outcome: BookingDecisionOutcome): Result<BookingDecisionOutcome> {
        val closureRole = when (decision.action) {
            BookingDecisionAction.PassengerCancel, BookingDecisionAction.PassengerCancelShortfall -> "passenger"
            BookingDecisionAction.NoShow, BookingDecisionAction.Boarded, BookingDecisionAction.DriverDone -> "driver"
            else -> null
        }
        val verified = if (closureRole == "driver" && outcome.state == CommandIntent.State.Applied) {
            verifyDriverStage(owner, decision, outcome).getOrElse { return Result.failure(it) }
        } else outcome
        val status = verified.bookingStatus
        if (closureRole != null && verified.state == CommandIntent.State.Applied &&
            (status == null || status == "done" || status == "cancelled")) {
            val ticket = OfflineTripSnapshots.ticket()?.takeIf { it.owner.generation == owner.generation && it.owner.userId == owner.userId }
            val closed = if (status == null) OfflineTripSnapshots.closeBookingWithPersistence(ticket, decision.bookingId)
            else OfflineTripSnapshots.terminalWithPersistence(ticket, decision.bookingId, status, closureRole)
            if (closed == SnapshotPersistence.NOT_DURABLE || closed == SnapshotPersistence.STALE) {
                return Result.failure(BookingDecisionFailure(CommandIntent.Problem.Storage))
            }
        }
        if (decision.action == BookingDecisionAction.PassengerShortfallJunction && verified.state != CommandIntent.State.Unknown) {
            verifyJunctionAccess(owner, decision, verified).getOrElse { return Result.failure(it) }
        }
        if (decision.action.privateHold != null && verified.state != CommandIntent.State.Unknown &&
            !updatePassportHold(owner, decision, held = false)) {
            return Result.failure(BookingDecisionFailure(CommandIntent.Problem.Storage))
        }
        return use(owner) {
            if (!store.settle(owner.account, decision, verified.state)) throw BookingDecisionFailure(CommandIntent.Problem.Superseded)
            verified
        }
    }

    private suspend fun verifyJunctionAccess(
        owner: BookingCommandApi.CommandOwner, decision: BookingDecision, outcome: BookingDecisionOutcome,
    ): Result<Unit> {
        val id = decision.bookingId
        return request(owner, "GET", "/bookings/$id/details").mapCatching { fresh ->
            require(fresh.getInt("booking_id") == id && fresh.getString("role") == "passenger")
            require(fresh.getString("status") in setOf("pending", "confirmed", "onboard", "done", "cancelled"))
            if (outcome.state == CommandIntent.State.Applied && outcome.bookingStatus in setOf("confirmed", "onboard")) {
                require(fresh.getInt("meeting_version") >= requireNotNull(outcome.meetingVersion))
            }
            Unit
        }.let { result ->
            // An erased or no longer authorized booking cannot restore the previous passport.
            val refusal = result.exceptionOrNull() as? ApiException
            if (refusal?.status in setOf(403, 404)) Result.success(Unit) else result
        }
    }

    private suspend fun verifyDriverStage(
        owner: BookingCommandApi.CommandOwner,
        decision: BookingDecision,
        outcome: BookingDecisionOutcome,
    ): Result<BookingDecisionOutcome> {
        val mutation = if (decision.action == BookingDecisionAction.Boarded) {
            OfflineTripSnapshots.gate.beginMutation(decision.bookingId)?.takeIf {
                it.ticket.owner.generation == owner.generation && it.ticket.owner.userId == owner.userId
            }
        } else null
        val current = request(owner, "GET", "/bookings/${decision.bookingId}/role")
        val unknown = BookingDecisionFailure(CommandIntent.Problem.Unknown)
        if (outcome.bookingStatus == null) {
            return if ((current.exceptionOrNull() as? ApiException)?.status == 404) Result.success(outcome)
            else Result.failure(unknown)
        }
        val actor = current.getOrNull() ?: return Result.failure(unknown)
        if (actor.optString("role") != "driver") return Result.failure(unknown)
        val status = actor.optString("status")
        return when (decision.action) {
            BookingDecisionAction.NoShow -> if (status == "cancelled") Result.success(outcome) else Result.failure(unknown)
            BookingDecisionAction.DriverDone -> if (status == "done") Result.success(outcome.copy(appliedDriverStatus = "done"))
                else Result.failure(unknown)
            BookingDecisionAction.Boarded -> {
                if (status !in setOf("onboard", "done", "cancelled") && !(status == "confirmed" && correctedBoarding(actor))) {
                    return Result.failure(unknown)
                }
                val boarding = parseBoardingResult(actor)
                if (status == "onboard" || status == "confirmed") OfflineTripSnapshots.acknowledge(mutation, "driver", boarding)
                Result.success(outcome.copy(bookingStatus = status, appliedDriverStatus = "boarded", boarding = boarding))
            }
            else -> Result.failure(unknown)
        }
    }

    private fun correctedBoarding(actor: JSONObject): Boolean {
        val terms = parseBoardingUndo(actor)
        return !terms.confirmedId.isNullOrBlank() && !terms.sourceOnboardAt.isNullOrBlank()
    }

    private fun body(
        action: BookingDecisionAction, terms: String?, reason: String? = null, junctionSide: String? = null,
    ): JSONObject? {
        action.driverStatus?.let { return JSONObject().put("status", it) }
        if (action == BookingDecisionAction.ConfirmAssisted) return JSONObject().put("boarding_assistance_seen", true)
        if (!action.needsTerms) return null
        require(terms != null && terms.matches(BookingDecisionStore.hashPattern))
        if (action == BookingDecisionAction.ConfirmBaggage) {
            return JSONObject().put("version", terms).put("capacity_confirmed", true)
        }
        if (action == BookingDecisionAction.PassengerShortfallJunction) {
            require(junctionSide == null || junctionSide in detourKinds)
            return JSONObject().put("terms_key", terms).put("side", junctionSide)
        }
        if (action.privateHold != null) return JSONObject().put("terms_key", terms)
        val reasonCode = if (action == BookingDecisionAction.PassengerCancel) reason else ""
        require(reasonCode in passengerReasons)
        return JSONObject().put("reason", reasonCode).put("expected_terms_key", terms)
    }

    private fun booking(row: JSONObject, decision: BookingDecision, userId: Int): BookingDecisionOutcome {
        val passenger = row.getInt("passenger_id")
        val status = row.getString("status")
        require(row.getInt("id") == decision.bookingId && row.getInt("ride_id") > 0 && passenger > 0 &&
            (passenger == userId) == decision.action.forPassenger)
        require(status in setOf("pending", "confirmed", "onboard", "done", "cancelled"))
        if (decision.action == BookingDecisionAction.ConfirmBaggage) {
            require(status != "pending" && row.opt("baggage_surcharge_requested") == true)
        }
        val noShow = decision.action == BookingDecisionAction.NoShow
        if (noShow) require(status == "cancelled" && row.opt("no_show") == true)
        if (decision.action == BookingDecisionAction.DriverDone) require(status == "done")
        val shortfall = decision.action == BookingDecisionAction.PassengerCancelShortfall
        if (shortfall) require(status == "cancelled" && row.optString("cancel_reason") == "detour_shortfall")
        val junctionVersion = if (decision.action == BookingDecisionAction.PassengerShortfallJunction &&
            status in setOf("confirmed", "onboard")) row.getInt("meeting_version").also { require(it >= 1) } else null
        return BookingDecisionOutcome(CommandIntent.State.Applied, status, row.optBoolean("declined"),
            contactThenCancel = !shortfall && row.optBoolean("contact_then_cancel"), noShow = noShow, meetingVersion = junctionVersion)
    }

    private fun receipt(view: JSONObject, decision: BookingDecision, userId: Int, closing: Boolean): BookingDecisionOutcome {
        val state = view.getString("state")
        if (state == "unseen" && !closing) {
            require(view.isNull("scope") && view.isNull("ref_id") && view.isNull("current"))
            return BookingDecisionOutcome(CommandIntent.State.Unknown)
        }
        require(view.optString("scope") == decision.action.scope)
        if (decision.action == BookingDecisionAction.PassengerShortfallJunction) {
            require(view.getInt("target_id") == decision.bookingId && view.getString("payload_hash") == decision.hash)
        }
        return when (state) {
            "applied" -> {
                require(view.optString("ref_kind") == "booking" && view.getInt("ref_id") == decision.bookingId)
                if (view.isNull("current")) {
                    require(view.optString("result_code") == "idempotency_result_gone")
                    BookingDecisionOutcome(CommandIntent.State.Applied)
                } else booking(view.getJSONObject("current"), decision, userId)
            }
            "rejected", "closed_no_effect" -> {
                require(view.isNull("ref_id") && view.isNull("ref_kind") && view.isNull("current"))
                BookingDecisionOutcome(if (state == "rejected") CommandIntent.State.Rejected else CommandIntent.State.Closed,
                    rejectionCode = view.optString("result_code").takeIf(String::isNotBlank))
            }
            else -> error("Unexpected driver decision receipt")
        }
    }

    private suspend fun request(
        owner: BookingCommandApi.CommandOwner, method: String, path: String, body: String? = null, key: String? = null,
        withoutAuthReplay: Boolean = false,
    ) = ApiClient.bookingCommandRequest(method, path, body, owner.generation, owner.base, key,
        blockDuringDeletion = true, withoutAuthReplay = withoutAuthReplay)

    private suspend fun <T> use(owner: BookingCommandApi.CommandOwner, action: () -> T): Result<T> =
        BookingCommandApi.withCommandOwner(owner) {
            if (!BookingCommandApi.publicationAllowed(owner.generation)) throw BookingDecisionFailure(CommandIntent.Problem.Superseded)
            action()
        }

    private suspend fun <T> authorized(generation: Long, action: suspend (BookingCommandApi.CommandOwner) -> Result<T>): Result<T> {
        val owner = BookingCommandApi.commandOwner(generation).getOrElse { return Result.failure(it) }
        return try { action(owner) } catch (error: kotlinx.coroutines.CancellationException) { throw error }
        catch (error: Exception) { Result.failure(error) }
    }
}
