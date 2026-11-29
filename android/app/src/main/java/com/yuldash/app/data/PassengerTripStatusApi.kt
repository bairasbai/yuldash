package com.yuldash.app.data

import android.content.SharedPreferences
import kotlinx.coroutines.CancellationException
import org.json.JSONObject

internal enum class PassengerTripStage(val wireValue: String) {
    Arrived("arrived"), Done("done"),
}

internal data class PassengerTripStatusOutcome(
    val state: CommandIntent.State,
    val bookingStatus: String? = null,
    val gone: Boolean = false,
    val refusal: ApiException? = null,
)

internal data class LegacyPassengerStatusObservation(val bookingStatus: String, val arrivalReported: Boolean)

internal object PassengerTripStatusApi {
    private const val SCOPE = "booking.trip_status"
    private var prefs: SharedPreferences? = null
    private val store = CommandIntent(
        read = { account -> checkNotNull(prefs).getString(prefKey(account), null) },
        write = { account, value -> checkNotNull(prefs).edit().putString(prefKey(account), value).commit() },
    )

    fun prefKey(account: String) = "rideshare_passenger_trip_status:$account"

    fun init(storage: SharedPreferences) { prefs = storage }

    fun purge(account: String) { runCatching { store.purge(account) } }

    fun stage(slot: CommandIntent.Slot): PassengerTripStage = PassengerTripStage.entries.firstOrNull {
        snapshot(slot.rideId, it).payloadHash == slot.hash
    } ?: throw CommandIntent.Failure(CommandIntent.Problem.Storage)

    suspend fun saved(bookingId: Int, generation: Long): Result<CommandIntent.Slot?> =
        authorized(generation) { owner -> use(owner) { current(owner, bookingId)?.also { stage(it) } } }

    suspend fun submit(bookingId: Int, stage: PassengerTripStage, generation: Long): Result<PassengerTripStatusOutcome> =
        authorized(generation) { owner ->
            require(bookingId > 0)
            val request = snapshot(bookingId, stage)
            val prior = use(owner) { current(owner, bookingId) }.getOrElse { return@authorized Result.failure(it) }
            if (prior?.state == CommandIntent.State.Unknown ||
                (prior?.state == CommandIntent.State.Applied && prior.hash == request.payloadHash)) {
                return@authorized check(owner, prior, false)
            }
            val slot = use(owner) {
                store.prepare(owner.account, bookingId, request.payloadHash, prior?.key, retry = false)
            }.getOrElse { return@authorized Result.failure(it) }
            send(owner, slot)
        }

    suspend fun repeat(slot: CommandIntent.Slot, generation: Long): Result<PassengerTripStatusOutcome> =
        authorized(generation) { owner ->
            val saved = use(owner) {
                store.prepare(owner.account, slot.rideId, slot.hash, slot.key, retry = true)
            }.getOrElse { return@authorized Result.failure(it) }
            send(owner, saved)
        }

    suspend fun check(slot: CommandIntent.Slot, generation: Long, close: Boolean): Result<PassengerTripStatusOutcome> =
        authorized(generation) { owner -> check(owner, slot, close) }

    suspend fun observeLegacy(bookingId: Int, generation: Long, includesArrival: Boolean): Result<LegacyPassengerStatusObservation> =
        authorized(generation) { owner ->
            val trip = request(owner, "GET", "/bookings/$bookingId/role", null, denialBookingId = bookingId)
                .getOrElse { return@authorized Result.failure(it) }
            require(trip.getString("role") == "passenger")
            val status = trip.getString("status")
            require(status in setOf("pending", "confirmed", "onboard", "done", "cancelled"))
            val reported = if (includesArrival) {
                val shares = request(owner, "GET", "/bookings/$bookingId/shares", null, denialBookingId = bookingId)
                    .getOrElse { return@authorized Result.failure(it) }.getJSONArray("items")
                shares.length() > 0 && (0 until shares.length()).all {
                    shares.getJSONObject(it).getString("last_status") in setOf("arrived", "done")
                }
            } else false
            if (status in setOf("done", "cancelled") && !projectTerminal(owner, bookingId, status, trip.optBoolean("cancelled_in_transit"))) {
                return@authorized Result.failure(CommandIntent.Failure(CommandIntent.Problem.Storage))
            }
            use(owner) { LegacyPassengerStatusObservation(status, reported) }
        }

    private suspend fun send(
        owner: BookingCommandApi.CommandOwner, slot: CommandIntent.Slot,
    ): Result<PassengerTripStatusOutcome> {
        val request = snapshot(slot.rideId, stage(slot))
        val response = request(owner, "POST", "/bookings/${slot.rideId}/commands/v1/trip-status", request.wireBody, slot.key)
        val booking = response.getOrNull()
        if (booking != null) {
            val result = runCatching { parseBooking(owner, slot, booking) }.getOrNull()
                ?: return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Unknown, slot))
            return settle(owner, slot, result)
        }
        val refusal = response.exceptionOrNull() as? ApiException
        if (refusal?.status in setOf(400, 403, 409, 410, 422)) {
            val result = check(owner, slot, false).getOrNull()
            if (result != null && result.state != CommandIntent.State.Unknown) {
                val accepted = if (result.state == CommandIntent.State.Rejected) result.copy(refusal = refusal) else result
                return Result.success(accepted)
            }
        }
        return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Unknown, slot))
    }

    private suspend fun check(
        owner: BookingCommandApi.CommandOwner, slot: CommandIntent.Slot, close: Boolean,
    ): Result<PassengerTripStatusOutcome> {
        val saved = use(owner) { current(owner, slot.rideId) }.getOrElse { return Result.failure(it) }
        if (saved?.key != slot.key || (close && saved.state != CommandIntent.State.Unknown)) {
            return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Superseded, saved))
        }
        val path = "/command-intents/${saved.key}" + if (close) "/close" else ""
        val body = if (close) JSONObject().put("scope", SCOPE).put("target_id", saved.rideId).put("payload_hash", saved.hash) else null
        val result = request(owner, if (close) "POST" else "GET", path, body?.toString(), denialBookingId = saved.rideId)
            .mapCatching { parseReceipt(owner, saved, it, close) }.getOrElse { return Result.failure(it) }
        return settle(owner, saved, result)
    }

    private suspend fun settle(
        owner: BookingCommandApi.CommandOwner, slot: CommandIntent.Slot, result: PassengerTripStatusOutcome,
    ): Result<PassengerTripStatusOutcome> {
        val terminal = result.bookingStatus?.takeIf { it == "done" || it == "cancelled" }
        val inTransit = if (terminal == "cancelled") {
            // The command receipt omits the reason to keep the passenger's help screen.
            val trip = request(owner, "GET", "/bookings/${slot.rideId}/role", null, denialBookingId = slot.rideId).getOrNull()
            val confirmed = trip?.takeIf { it.optString("role") == "passenger" && it.optString("status") == terminal }
                ?.opt("cancelled_in_transit") as? Boolean
            confirmed ?: return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Unknown, slot))
        } else false
        if ((terminal != null || result.gone) && !projectTerminal(owner, slot.rideId, terminal, inTransit)) {
            return Result.failure(CommandIntent.Failure(CommandIntent.Problem.Storage, slot))
        }
        return use(owner) {
            val accepted = if (result.state == CommandIntent.State.Unknown) {
                current(owner, slot.rideId)?.let { it.key == slot.key && it.state == CommandIntent.State.Unknown } == true
            } else store.settle(owner.account, slot, result.state)
            if (!accepted) throw CommandIntent.Failure(CommandIntent.Problem.Superseded, slot)
            result
        }
    }

    private suspend fun projectTerminal(
        owner: BookingCommandApi.CommandOwner, bookingId: Int, status: String?, inTransit: Boolean,
    ): Boolean {
        val ticket = OfflineTripSnapshots.ticket()?.takeIf { it.owner.generation == owner.generation && it.owner.userId == owner.userId }
        val outcome = if (status != null) OfflineTripSnapshots.terminalWithPersistence(ticket, bookingId, status, "passenger", inTransit)
        else OfflineTripSnapshots.closeBookingWithPersistence(ticket, bookingId)
        return outcome != SnapshotPersistence.NOT_DURABLE && outcome != SnapshotPersistence.STALE
    }

    private fun parseBooking(owner: BookingCommandApi.CommandOwner, slot: CommandIntent.Slot, value: JSONObject): PassengerTripStatusOutcome {
        val status = value.getString("status")
        require(value.getInt("id") == slot.rideId && value.getInt("ride_id") > 0 && value.getInt("passenger_id") == owner.userId)
        require(status in setOf("pending", "confirmed", "onboard", "done", "cancelled"))
        return PassengerTripStatusOutcome(CommandIntent.State.Applied, status)
    }

    private fun parseReceipt(
        owner: BookingCommandApi.CommandOwner, slot: CommandIntent.Slot, value: JSONObject, closing: Boolean,
    ): PassengerTripStatusOutcome {
        val state = value.getString("state")
        require(listOf("scope", "ref_id", "ref_kind", "current", "result_code").all(value::has))
        val unreferenced = value.isNull("ref_id") && value.isNull("ref_kind") && value.isNull("current")
        if (state == "unseen" && !closing) {
            require(unreferenced && value.isNull("scope") && value.isNull("result_code"))
            return PassengerTripStatusOutcome(CommandIntent.State.Unknown)
        }
        require(value.getString("scope") == SCOPE)
        return when (state) {
            "applied" -> {
                require(value.getInt("ref_id") == slot.rideId && value.getString("ref_kind") == "booking")
                if (value.isNull("current")) {
                    require(value.optString("result_code") == "idempotency_result_gone")
                    PassengerTripStatusOutcome(CommandIntent.State.Applied, gone = true)
                } else {
                    require(value.isNull("result_code"))
                    parseBooking(owner, slot, value.getJSONObject("current"))
                }
            }
            "rejected", "closed_no_effect" -> {
                require(unreferenced)
                PassengerTripStatusOutcome(if (state == "rejected") CommandIntent.State.Rejected else CommandIntent.State.Closed)
            }
            else -> error("Unexpected passenger trip status receipt")
        }
    }

    private fun snapshot(bookingId: Int, stage: PassengerTripStage) =
        CommandFingerprint.create(SCOPE, bookingId.toLong(), JSONObject().put("status", stage.wireValue))

    private fun current(owner: BookingCommandApi.CommandOwner, bookingId: Int) =
        store.list(owner.account).firstOrNull { it.rideId == bookingId }

    private suspend fun request(
        owner: BookingCommandApi.CommandOwner, method: String, path: String, body: String?, key: String? = null,
        denialBookingId: Int? = null,
    ) = ApiClient.bookingCommandRequest(method, path, body, owner.generation, owner.base, key,
        blockDuringDeletion = true, denialBookingId = denialBookingId)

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
