package com.yuldash.app.data

import android.content.SharedPreferences
import com.yuldash.app.existingBookingIdOf
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject

internal object BookingCommandApi {
    private var prefs: SharedPreferences? = null
    private var confirmedOwner: CommandOwner? = null
    private var deletingGeneration: Long? = null
    private val store = CommandIntent(
        read = { account -> checkNotNull(prefs).getString(CommandIntent.prefKey(account), null) },
        write = { account, value -> checkNotNull(prefs).edit().putString(CommandIntent.prefKey(account), value).commit() },
    )

    internal data class CommandOwner(val generation: Long, val base: String, val userId: Int, val account: String)

    fun init(storage: SharedPreferences) {
        prefs = storage
        RidePublicationApi.init(storage)
        BookingDecisionApi.init(storage)
        PassengerTripStatusApi.init(storage)
        DetourOwnerResponseApi.init(storage)
        ShortfallCoverApi.init(storage)
        DriverRefusalApi.init(storage)
        RideshareCardCheckoutApi.init(storage)
    }

    suspend fun book(rideId: Int, body: JSONObject, expectedGeneration: Long,
                     previousKey: String?, retry: Boolean,
                     onPrepared: ((String, String) -> Unit)? = null,
                     publishedRoute: List<String>? = null,
                     canSend: (() -> Boolean)? = null): Result<BookingCreatedDto> {
        val owner = commandOwner(expectedGeneration).getOrElse { return Result.failure(it) }
        val forAnother = body.has("traveler_name")
        val boardingAssistance = body.opt("boarding_assistance") == true
        val hasComposition = body.has("traveler_count") || body.has("baggage_seats")
        val baggageSurcharge = isBaggageSurchargeBody(body)
        val childRestraint = BookingChildRestraintMode.fromWire(body.opt("child_restraint_mode"))
        if ((body.has("child_restraint_mode") && (childRestraint == null || !validChildRestraintTermsVersion(body) || baggageSurcharge)) ||
            !validChildRestraintRequest(body, childRestraint)) {
            return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Rejected, rejectionCode = BOOKING_CHILD_RESTRAINT_UNAVAILABLE))
        }
        val roadwayPin = isRoadwayPinBooking(body)
        if (roadwayPin && !validRoadwayBookingBody(rideId, body)) {
            return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Changed))
        }
        if (baggageSurcharge && !validBaggageSurchargeBody(body)) {
            return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Changed))
        }
        if ((forAnother || boardingAssistance || hasComposition || baggageSurcharge || childRestraint != null) && !retry) {
            val capability = ApiClient.bookingCommandRequest("GET", "/bookings/capabilities", null,
                owner.generation, owner.base)
            val error = capability.exceptionOrNull()
            if (error != null && (error !is ApiException || error.status !in setOf(404, 405))) {
                return Result.failure(error)
            }
            val flags = capability.getOrNull()
            if ((childRestraint != null && flags?.opt("child_restraint") != true) ||
                (childRestraint == BookingChildRestraintMode.Driver && flags?.opt("driver_child_restraint") != true)) {
                return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Rejected,
                    rejectionCode = BOOKING_CHILD_RESTRAINT_UNAVAILABLE))
            }
            if (forAnother && capability.getOrNull()?.opt("traveler_name") != true) {
                return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Rejected,
                    rejectionCode = "booking_traveler_unsupported"))
            }
            if (baggageSurcharge && capability.getOrNull()?.opt("baggage_surcharge") != true) {
                return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Rejected,
                    rejectionCode = BOOKING_BAGGAGE_UNAVAILABLE))
            }
            if (hasComposition && !baggageSurcharge && capability.getOrNull()?.opt("traveler_count") != true) {
                return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Rejected,
                    rejectionCode = BOOKING_COMPOSITION_UNAVAILABLE))
            }
            if (boardingAssistance && capability.getOrNull()?.opt("boarding_assistance") != true) {
                return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Rejected,
                    rejectionCode = "booking_boarding_assistance_unavailable"))
            }
        }
        if (canSend?.invoke() == false) return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Changed))
        val (snapshot, slot) = withBookingCommands(owner) {
            if (deletingGeneration == owner.generation) throw stale()
            // Reserving or returning a seat advances the public version of the ride.
            // Replaying the original command must keep its precondition and still match the entire body.
            val originalTerms = if (retry) list(owner.account)
                .firstOrNull { it.rideId == rideId && it.key == previousKey }?.bookingTerms else null
            val snapshot = bookingCommandSnapshot(rideId, body, originalTerms)
            val publicWire = if ((hasComposition || childRestraint != null) && !retry && !forAnother && publishedRoute != null) {
                keepPublicCompositionWire(rideId, checkNotNull(snapshot.wireBody), publishedRoute)
            } else null
            val currentTerms = CommandIntent.BookingTerms(
                if (body.isNull("expected_terms_version")) null else body.getLong("expected_terms_version"),
                forAnother, boardingAssistance, hasComposition, publicWire,
                expectedMode = body.opt("expected_booking_mode") as? String,
                expectedCodriverVersion = body.readExpectedCodriverVersion(),
                baggageSurcharge = baggageSurcharge,
                childRestraintMode = childRestraint,
                roadwayPin = roadwayPin,
                publicRoadwayWire = snapshot.wireBody.takeIf { roadwayPin && !retry },
            )
            snapshot to prepare(owner.account, rideId, snapshot.payloadHash, previousKey, retry, currentTerms)
        }.getOrElse { return Result.failure(it) }
        val wireBody = checkNotNull(snapshot.wireBody)
        onPrepared?.invoke(slot.key, wireBody)
        val path = when {
            slot.bookingTerms?.roadwayPin == true -> ROADWAY_PIN_BOOKING_PATH
            slot.bookingTerms?.baggageSurcharge == true -> BOOKING_BAGGAGE_PATH
            slot.bookingTerms?.childRestraintMode != null -> BOOKING_CHILD_RESTRAINT_PATH
            slot.bookingTerms?.hasComposition == true && slot.bookingTerms.boardingAssistance -> ASSISTED_BOOKING_COMPOSITION_PATH
            slot.bookingTerms?.hasComposition == true -> BOOKING_COMPOSITION_PATH
            slot.bookingTerms?.boardingAssistance == true -> BookingCommandOutcome.BOARDING_ASSISTANCE_PATH
            slot.bookingTerms?.forAnother == true -> BookingCommandOutcome.FOR_ANOTHER_PATH
            else -> BookingCommandOutcome.PATH
        }
        val response = ApiClient.bookingCommandRequest("POST", path, wireBody,
            owner.generation, owner.base, slot.key, blockDuringDeletion = baggageSurcharge || roadwayPin,
            withoutAuthReplay = baggageSurcharge || roadwayPin, canSend = canSend)
            .mapCatching {
                if (roadwayPin) requireRoadwayBookingMatches(it, wireBody)
                BookingCommandOutcome.booking(it, rideId, owner.userId, baggageSurcharge, roadwayPin)
            }
        val booking = response.getOrNull()
        if (booking != null) {
            val accepted = withBookingCommands(owner) { settle(owner.account, slot, CommandIntent.State.Applied) }
            if (accepted.getOrNull() == true) {
                Analytics.log("booking")
                return Result.success(booking)
            }
            return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Unknown, slot))
        }
        val refusal = response.exceptionOrNull() as? ApiException
        val knownRoadwayDisabled = roadwayPin && (refusal?.detail?.opt("code") == ROADWAY_PIN_UNAVAILABLE)
        if ((forAnother || boardingAssistance || hasComposition || baggageSurcharge || childRestraint != null || roadwayPin) &&
            refusal?.status in setOf(404, 405) && !knownRoadwayDisabled) {
            val code = when {
                roadwayPin -> ROADWAY_PIN_UNAVAILABLE
                baggageSurcharge -> BOOKING_BAGGAGE_UNAVAILABLE
                childRestraint != null -> BOOKING_CHILD_RESTRAINT_UNAVAILABLE
                hasComposition -> BOOKING_COMPOSITION_UNAVAILABLE
                boardingAssistance -> "booking_boarding_assistance_unavailable"
                else -> "booking_traveler_unsupported"
            }
            return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Unknown, slot, rejectionCode = code))
        }
        if (refusal != null && refusal.status in 400..499 && (knownRoadwayDisabled || refusal.status !in setOf(401, 404, 405, 408, 429))) {
            val receipt = reconcileBookingCommand(owner, slot, close = false).getOrNull()
            if (receipt != null) {
                val terminalSlot = slot.copy(state = receipt.state)
                when (receipt.state) {
                    CommandIntent.State.Applied -> return receipt.booking?.let { Result.success(it) }
                        ?: Result.failure(CommandIntent.Failure(CommandIntent.Problem.Gone, terminalSlot))
                    CommandIntent.State.Rejected -> return Result.failure(CommandIntent.Failure(
                        CommandIntent.Problem.Rejected, terminalSlot, receipt.rejectionCode, receipt.existingBooking))
                    CommandIntent.State.Closed -> return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Closed, terminalSlot))
                    CommandIntent.State.Unknown -> existingBookingIdOf(refusal)?.let { id ->
                        val existing = ApiClient.bookingCommandRequest("GET", "/bookings/$id/details", null,
                            owner.generation, owner.base).mapCatching {
                            require(it.getString("role") == "passenger" && it.getInt("ride_id") == rideId)
                            val status = it.getString("status")
                            require(status in setOf("pending", "confirmed", "onboard", "cancelled", "done"))
                            BookingCreatedDto(id, status)
                        }.getOrNull()
                        if (existing != null) return Result.failure(CommandIntent.Failure(
                            CommandIntent.Problem.Unknown, slot, existingBooking = existing))
                    }
                }
            }
        }
        return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Unknown, slot))
    }

    suspend fun repeatPrepared(
        rideId: Int, wireBody: String, generation: Long, key: String,
    ): Result<BookingCreatedDto> {
        val body = runCatching { JSONObject(wireBody) }.getOrElse {
            return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Storage))
        }
        return book(rideId, body, generation, key, retry = true)
    }

    internal suspend fun commandOwner(generation: Long): Result<CommandOwner> {
        val (base, userId) = withGeneration(generation) {
            ApiClient.apiBase() to (ApiClient.myUserId()?.takeIf { it > 0 } ?: throw stale())
        }.getOrElse { return Result.failure(it) }
        val cached = withGeneration(generation) {
            confirmedOwner?.takeIf { it.generation == generation && it.base == base && it.userId == userId }
        }.getOrElse { return Result.failure(it) }
        if (cached != null) return Result.success(cached)
        val profile = ApiClient.bookingCommandRequest("GET", "/me", null, generation, base)
            .getOrElse { return Result.failure(it) }
        return withGeneration(generation) {
            if (ApiClient.apiBase() != base || ApiClient.myUserId() != userId) throw stale()
            require(profile.getInt("id") == userId)
            val created = (profile.opt("created_at") as? String)?.takeIf(String::isNotBlank)
                ?: throw CommandIntent.Failure(CommandIntent.Problem.Storage)
            CommandOwner(generation, base, userId, CommandIntent.account(base, userId, created))
                .also { confirmedOwner = it }
        }
    }

    private fun stale() = CommandIntent.Failure(CommandIntent.Problem.Superseded)

    private inline fun <T> withGeneration(generation: Long, crossinline action: () -> T): Result<T> {
        var result: Result<T>? = null
        ApiClient.runIfCurrentSession(generation) { result = runCatching { action() } }
        return result ?: Result.failure(stale())
    }

    private suspend fun <T> withBookingCommands(owner: CommandOwner, action: CommandIntent.() -> T): Result<T> =
        withCommandOwner(owner) { store.action() }

    internal suspend fun <T> withCommandOwner(owner: CommandOwner, action: () -> T): Result<T> =
        withContext(Dispatchers.IO) {
            withGeneration(owner.generation) {
                if (ApiClient.myUserId() != owner.userId || ApiClient.apiBase() != owner.base) throw stale()
                action()
            }
        }

    internal fun publicationAllowed(generation: Long): Boolean =
        withGeneration(generation) { deletingGeneration != generation }.getOrDefault(false)

    suspend fun <T> withDeletionBarrier(generation: Long, delete: suspend (List<String>) -> Result<T>): Result<T> {
        var acquired = false
        try {
            val accounts = withContext(Dispatchers.IO) {
                withGeneration(generation) {
                    if (deletingGeneration == generation) throw stale()
                    deletingGeneration = generation
                    acquired = true
                    val id = ApiClient.myUserId() ?: return@withGeneration emptyList()
                    val base = ApiClient.apiBase()
                    confirmedOwner?.takeIf { it.generation == generation && it.userId == id && it.base == base }
                        ?.let { return@withGeneration listOf(it.account) }
                    // Capture only keys present before DELETE. A later account may reuse the numeric ID.
                    val accountPrefix = CommandIntent.accountPrefix(base, id)
                    val storagePrefixes = listOf(CommandIntent.prefKey(""), RidePublicationIntent.prefKey(""),
                        RideSeriesStore.prefKey(""), BookingDecisionStore.prefKey(""), PassengerTripStatusApi.prefKey(""),
                        RideshareCardCheckoutApi.prefKey(""), ShortfallCoverApi.prefKey(""), DriverRefusalApi.prefKey("")) +
                        detourKinds.map { DetourOwnerResponseApi.prefKey(it, "") }
                    runCatching {
                        prefs?.all?.keys.orEmpty().mapNotNull { key ->
                            storagePrefixes.firstOrNull { key.startsWith(it + accountPrefix) }?.let(key::removePrefix)
                        }.distinct()
                    }.getOrDefault(emptyList())
                }
            }.getOrElse { return Result.failure(it) }
            return delete(accounts)
        } finally {
            if (acquired) ApiClient.runIfUnchangedSession(generation) {
                if (deletingGeneration == generation) deletingGeneration = null
            }
        }
    }

    /** The caller holds the session lock even when the successful response outlives its generation. */
    fun purge(accounts: List<String>) {
        accounts.forEach {
            runCatching { store.purge(it) }
            RidePublicationApi.purge(it)
            BookingDecisionApi.purge(it)
            PassengerTripStatusApi.purge(it)
            DetourOwnerResponseApi.purge(it)
            ShortfallCoverApi.purge(it)
            DriverRefusalApi.purge(it)
            RideshareCardCheckoutApi.purge(it)
        }
    }

    internal suspend fun savedBookingCommands(generation: Long): Result<List<CommandIntent.Slot>> {
        val owner = commandOwner(generation).getOrElse { return Result.failure(it) }
        return withBookingCommands(owner) { list(owner.account) }
    }

    internal suspend fun findActiveBooking(rideId: Int, generation: Long): Result<BookingCreatedDto?> {
        val owner = commandOwner(generation).getOrElse { return Result.failure(it) }
        val response = ApiClient.authorized("GET", "/bookings/mine", null, owner.generation,
            arrayResponse = true, freshRead = true)
            .getOrElse { return Result.failure(it) }
        return withBookingCommands(owner) {
            val slot = list(owner.account).firstOrNull { it.rideId == rideId }
            if (slot != null) throw CommandIntent.Failure(CommandIntent.Problem.Superseded, slot)
            require(!response.optBoolean("_partial"))
            val rows = response.getJSONArray("items")
            var booking: BookingCreatedDto? = null
            for (index in 0 until rows.length()) {
                val row = rows.getJSONObject(index)
                val bookingId = row.get("id") as Int
                val rowRideId = row.get("ride_id") as Int
                require(bookingId > 0 && rowRideId > 0)
                when (val status = row.getString("status")) {
                    "pending", "confirmed", "onboard" ->
                        if (rowRideId == rideId && booking == null) booking = BookingCreatedDto(bookingId, status)
                    "done", "cancelled" -> Unit
                    else -> error("Unexpected booking status")
                }
            }
            booking
        }
    }

    internal suspend fun reconcileBookingCommand(
        generation: Long, slot: CommandIntent.Slot, close: Boolean,
    ): Result<BookingCommandOutcome> {
        val owner = commandOwner(generation).getOrElse { return Result.failure(it) }
        return reconcileBookingCommand(owner, slot, close)
    }

    private suspend fun reconcileBookingCommand(
        owner: CommandOwner, slot: CommandIntent.Slot, close: Boolean,
    ): Result<BookingCommandOutcome> {
        val current = withBookingCommands(owner) { list(owner.account).firstOrNull { it.rideId == slot.rideId } }
            .getOrElse { return Result.failure(it) }
        if (current?.key != slot.key || (close && current.state != CommandIntent.State.Unknown)) {
            return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Superseded, current))
        }
        val body = if (close) JSONObject().put("scope", BookingCommandOutcome.SCOPE)
            .put("target_id", slot.rideId).put("payload_hash", slot.hash) else null
        val response = ApiClient.bookingCommandRequest(if (close) "POST" else "GET", "/command-intents/${slot.key}" + if (close) "/close" else "",
            body?.toString(), owner.generation, owner.base,
            withoutAuthReplay = close && slot.bookingTerms?.let { it.baggageSurcharge || it.roadwayPin } == true)
            .getOrElse { return Result.failure(it) }
        val parsed = runCatching {
            slot.bookingTerms?.publicRoadwayWire?.let { wire ->
                response.optJSONObject("current")?.let { requireRoadwayBookingMatches(it, wire) }
            }
            BookingCommandOutcome.fromReceipt(response, slot.rideId, owner.userId, close,
                slot.bookingTerms?.baggageSurcharge == true, slot.bookingTerms?.roadwayPin == true)
        }
            .getOrElse { return Result.failure(it) }
        val conflictId = response.optInt("booking_id").takeIf { it > 0 &&
            parsed.rejectionCode in setOf("booking_traveler_conflict", "roadway_pin_booking_conflict") }
        val existing = conflictId?.let { id ->
            ApiClient.bookingCommandRequest("GET", "/bookings/$id/details", null, owner.generation, owner.base)
                .mapCatching {
                    require(it.getInt("booking_id") == id && it.getInt("ride_id") == slot.rideId &&
                        it.getString("role") == "passenger")
                    val status = it.getString("status")
                    require(status in setOf("pending", "confirmed", "onboard"))
                    BookingCreatedDto(id, status)
                }.getOrNull()
        }
        val outcome = parsed.copy(existingBooking = existing)
        return withBookingCommands(owner) {
            val latest = list(owner.account).firstOrNull { it.rideId == slot.rideId }
            val accepted = if (outcome.state == CommandIntent.State.Unknown) {
                latest?.key == slot.key && latest.state == CommandIntent.State.Unknown
            } else settle(owner.account, slot, outcome.state)
            if (!accepted) throw CommandIntent.Failure(CommandIntent.Problem.Superseded, latest)
            outcome
        }
    }
}

internal fun bookingCommandSnapshot(
    rideId: Int, body: JSONObject, originalTerms: CommandIntent.BookingTerms?,
): CommandFingerprint.Snapshot = try {
    // Child restraint retries must carry the version from the original public or in-memory wire.
    val outgoing = if (originalTerms == null || originalTerms.childRestraintMode != null) body else JSONObject(body, body.keys().asSequence().toList().toTypedArray()).apply {
        if (originalTerms.version == null) remove("expected_terms_version")
        else put("expected_terms_version", originalTerms.version)
        if (originalTerms.expectedMode == null) remove("expected_booking_mode")
        else put("expected_booking_mode", originalTerms.expectedMode)
        if (originalTerms.expectedCodriverVersion == null) remove("expected_codriver_version")
        else put("expected_codriver_version", originalTerms.expectedCodriverVersion)
    }
    CommandFingerprint.create(BookingCommandOutcome.SCOPE, rideId.toLong(), outgoing)
} catch (_: Exception) {
    throw CommandIntent.Failure(CommandIntent.Problem.Storage)
}

internal suspend fun ApiClient.bookWithStatus(
    rideId: Int, seats: Int, payMethod: String = "negotiate", payAmount: Int? = null,
    minorPassenger: Boolean = false, guardianName: String = "", guardianPhone: String = "", frontSeat: Boolean = false, pickupStop: String? = null, dropoffStop: String? = null,
    expectedPrice: Int? = null, expectedTermsVersion: Long? = null,
    meeting: MeetingPointInput? = null, alighting: MeetingPointInput? = null,
    expectedGeneration: Long = queueSessionGeneration(),
    previousKey: String? = null, retry: Boolean = false,
    onPrepared: ((String, String) -> Unit)? = null,
    travelerName: String? = null,
    largeBaggage: Boolean = false, routeDetour: Boolean = false, boardingAssistance: Boolean = false,
    baggageSeats: Int? = null, publishedRoute: List<String>? = null, expectedBookingMode: String? = null,
    expectedCodriverVersion: Long? = null,
    childRestraintMode: BookingChildRestraintMode? = null, childRestraintRequest: ChildRestraintCount? = null,
): Result<BookingCreatedDto> = BookingCommandApi.book(rideId,
    bookingPayload(rideId, seats, payMethod, payAmount, minorPassenger, guardianName, guardianPhone,
        frontSeat, pickupStop, dropoffStop, expectedPrice, expectedTermsVersion, meeting, alighting, travelerName,
        largeBaggage, routeDetour, boardingAssistance, baggageSeats, expectedBookingMode, expectedCodriverVersion,
        childRestraintMode, childRestraintRequest),
    expectedGeneration, previousKey, retry, onPrepared, publishedRoute)

internal fun bookingPayload(
    rideId: Int, seats: Int, payMethod: String, payAmount: Int?, minorPassenger: Boolean,
    guardianName: String, guardianPhone: String, frontSeat: Boolean, pickupStop: String?, dropoffStop: String?,
    expectedPrice: Int?, expectedTermsVersion: Long?, meeting: MeetingPointInput?, alighting: MeetingPointInput?,
    travelerName: String? = null,
    largeBaggage: Boolean = false, routeDetour: Boolean = false, boardingAssistance: Boolean = false,
    baggageSeats: Int? = null, expectedBookingMode: String? = null,
    expectedCodriverVersion: Long? = null,
    childRestraintMode: BookingChildRestraintMode? = null,
    childRestraintRequest: ChildRestraintCount? = null,
): JSONObject = JSONObject().put("ride_id", rideId).put("seats", seats)
        .put("pay_method", payMethod)
        .put("pay_amount", payAmount ?: JSONObject.NULL)
        .apply {
            if (frontSeat) put("front_seat", true)
            if (largeBaggage) put("large_baggage", true)
            if (routeDetour) put("route_detour", true)
            if (boardingAssistance) put("boarding_assistance", true)
            if (travelerName != null) put("traveler_name", travelerName)
            if (childRestraintMode != null) put("child_restraint_mode", childRestraintMode.wire)
            if (childRestraintRequest != null) put("child_restraint_request", childRestraintRequest.toJson())
            if (travelerName == null && baggageSeats != null) {
                put("traveler_count", seats - baggageSeats)
                put("baggage_seats", baggageSeats)
            }
            if (pickupStop != null) put("pickup_stop", pickupStop)
            if (dropoffStop != null) put("dropoff_stop", dropoffStop)
            if (expectedPrice != null) put("expected_price", expectedPrice)
            if (expectedTermsVersion != null) put("expected_terms_version", expectedTermsVersion)
            if (expectedBookingMode != null) put("expected_booking_mode", expectedBookingMode)
            if (expectedCodriverVersion != null) put("expected_codriver_version", expectedCodriverVersion)
            if (meeting != null && !meeting.isEmpty) put("meeting", meeting.toJson())
            if (alighting != null && !alighting.isEmpty) put("alighting", alighting.toJson())
            if (minorPassenger) {
                put("minor_passenger", true)
                put("minor_guardian_name", guardianName)
                put("minor_guardian_phone", guardianPhone)
            }
        }
