package com.yuldash.app.data

import android.content.SharedPreferences
import org.json.JSONObject

internal enum class BookingDecisionAction(val scope: String, val endpoint: String, val driverStatus: String? = null) {
    Confirm("booking.confirm", "confirm"), ConfirmAssisted("booking.confirm", "confirm-boarding-assistance"),
    ConfirmBaggage("booking.confirm", "confirm-baggage-surcharge"),
    ConfirmChildRestraint("booking.confirm", "confirm-child-restraint"),
    ChildRestraintRefusal("booking.cancel", "cancel"),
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
    val promisedRestraintMeetingVersion: Int? = null,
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

internal const val PROMISED_RESTRAINT_REFUSAL_REASON = "child_restraint_missing"
internal val passengerReasons = setOf("", "plans_changed", "found_other", "driver_no_response", PROMISED_RESTRAINT_REFUSAL_REASON)

internal data class BookingDecision(
    val bookingId: Int, val action: BookingDecisionAction, val key: String, val hash: String,
    val createdAt: Long, val state: CommandIntent.State, val termsKey: String? = null, val reason: String? = null,
    val junctionSide: String? = null,
    val restraintMeetingVersion: Int? = null,
    val childRestraint: ChildRestraintConfirmation? = null,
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
    val childRestraintRefusal: Boolean = false,
)

internal class BookingDecisionFailure(
    val problem: CommandIntent.Problem, val original: ApiException? = null, val rejectionCode: String? = null,
) :
    IllegalStateException(problem.name)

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
        childRestraint: ChildRestraintConfirmation? = null,
    ): Result<BookingDecisionOutcome> =
        authorized(generation) { owner ->
            require(id > 0 && !action.forPassenger)
            require(if (action == BookingDecisionAction.ConfirmBaggage)
                baggageVersion?.matches(baggageFareVersion) == true else baggageVersion == null)
            require((action == BookingDecisionAction.ConfirmChildRestraint) == (childRestraint != null))
            require(childRestraint == null || childRestraint.version >= 0)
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
            val meetingVersion = if (action == BookingDecisionAction.ChildRestraintRefusal) {
                val actor = request(owner, "GET", "/bookings/$id/role").getOrElse { return@authorized Result.failure(it) }
                if (actor.optString("role") != "driver" || actor.optString("status") != "confirmed" ||
                    actor.opt("child_restraint_refusal_available") != true) {
                    return@authorized Result.failure(BookingDecisionFailure(CommandIntent.Problem.Changed))
                }
                val preview = request(owner, "GET", "/bookings/$id/cancel-preview").getOrElse { return@authorized Result.failure(it) }
                (preview.opt("meeting_version") as? Int)?.takeIf {
                    it >= 0 && preview.optString("booking_status") == "confirmed" &&
                        preview.opt("child_restraint_refusal_available") == true
                } ?: return@authorized Result.failure(BookingDecisionFailure(CommandIntent.Problem.Changed))
            } else null
            val payload = body(action, terms, restraintMeetingVersion = meetingVersion, childRestraint = childRestraint)
            val snapshot = CommandFingerprint.create(action.scope, id.toLong(), payload)
            val decision = use(owner) {
                store.reserve(owner.account, id, action, snapshot.payloadHash, prior?.key, terms,
                    restraintMeetingVersion = meetingVersion, childRestraint = childRestraint)
            }
                .getOrElse { return@authorized Result.failure(it) }
            send(owner, decision)
        }

    private suspend fun newStageAllowed(
        owner: BookingCommandApi.CommandOwner,
        prior: BookingDecision,
        action: BookingDecisionAction,
    ): Boolean = when (prior.action) {
        BookingDecisionAction.Confirm, BookingDecisionAction.ConfirmAssisted, BookingDecisionAction.ConfirmBaggage,
        BookingDecisionAction.ConfirmChildRestraint -> action == BookingDecisionAction.NoShow ||
            action == BookingDecisionAction.ChildRestraintRefusal || action.driverStatus != null
        BookingDecisionAction.Boarded -> when (action) {
            BookingDecisionAction.DriverDone -> true
            BookingDecisionAction.Boarded, BookingDecisionAction.NoShow, BookingDecisionAction.ChildRestraintRefusal -> {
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
                val restraintMeetingVersion = (preview.opt("meeting_version") as? Int)?.takeIf {
                    !shortfall && it >= 0 && status == "confirmed" && actor.optString("status") == status &&
                        preview.opt("promised_child_restraint_refusal_available") == true
                }
                PassengerCancellationTerms(owner, id, status, consequence, terms, action, restraintMeetingVersion)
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
            val meetingVersion = if (reason == PROMISED_RESTRAINT_REFUSAL_REASON) {
                terms.promisedRestraintMeetingVersion?.takeIf { it >= 0 && terms.status == "confirmed" && action == BookingDecisionAction.PassengerCancel }
                    ?: return@authorized Result.failure(BookingDecisionFailure(CommandIntent.Problem.Changed))
            } else null
            val payload = body(action, terms.termsKey, storedReason, restraintMeetingVersion = meetingVersion)
            val snapshot = CommandFingerprint.create(action.scope, id.toLong(), payload)
            val decision = use(owner) {
                store.reserve(owner.account, id, action, snapshot.payloadHash, prior?.key, terms.termsKey, storedReason,
                    restraintMeetingVersion = meetingVersion)
            }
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
            body(decision.action, decision.termsKey, decision.reason, decision.junctionSide,
                decision.restraintMeetingVersion, decision.childRestraint),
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
            BookingDecisionAction.NoShow, BookingDecisionAction.Boarded, BookingDecisionAction.DriverDone,
            BookingDecisionAction.ChildRestraintRefusal -> "driver"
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
            BookingDecisionAction.NoShow, BookingDecisionAction.ChildRestraintRefusal ->
                if (status == "cancelled") Result.success(outcome) else Result.failure(unknown)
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
        restraintMeetingVersion: Int? = null, childRestraint: ChildRestraintConfirmation? = null,
    ): JSONObject? {
        if (action == BookingDecisionAction.ConfirmChildRestraint) return requireNotNull(childRestraint).toJson()
        if (action == BookingDecisionAction.ChildRestraintRefusal) {
            require(restraintMeetingVersion != null && restraintMeetingVersion >= 0)
            return JSONObject().put("reason", PROMISED_RESTRAINT_REFUSAL_REASON).put("expected_meet_version", restraintMeetingVersion)
        }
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
        return JSONObject().put("reason", reasonCode).put("expected_terms_key", terms).apply {
            if (reasonCode == PROMISED_RESTRAINT_REFUSAL_REASON) {
                require(restraintMeetingVersion != null && restraintMeetingVersion >= 0)
                put("expected_meet_version", restraintMeetingVersion)
            }
        }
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
        if (decision.action == BookingDecisionAction.ConfirmChildRestraint) {
            require(status != "pending")
            if (status in setOf("confirmed", "onboard")) require(readDriverChildRestraint(row, status, "driver")?.confirmed == true)
        }
        val noShow = decision.action == BookingDecisionAction.NoShow
        if (noShow) require(status == "cancelled" && row.opt("no_show") == true)
        if (decision.action == BookingDecisionAction.DriverDone) require(status == "done")
        val shortfall = decision.action == BookingDecisionAction.PassengerCancelShortfall
        if (shortfall) require(status == "cancelled" && row.optString("cancel_reason") == "detour_shortfall")
        val junctionVersion = if (decision.action == BookingDecisionAction.PassengerShortfallJunction &&
            status in setOf("confirmed", "onboard")) row.getInt("meeting_version").also { require(it >= 1) } else null
        val restraintRefusal = decision.action == BookingDecisionAction.ChildRestraintRefusal ||
            decision.reason == PROMISED_RESTRAINT_REFUSAL_REASON
        if (restraintRefusal) require(status == "cancelled" && row.optString("cancel_reason") == PROMISED_RESTRAINT_REFUSAL_REASON && row.opt("no_show") != true)
        return BookingDecisionOutcome(CommandIntent.State.Applied, status, row.optBoolean("declined"),
            contactThenCancel = !shortfall && !restraintRefusal && row.optBoolean("contact_then_cancel"), noShow = noShow,
            meetingVersion = junctionVersion, childRestraintRefusal = restraintRefusal)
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
