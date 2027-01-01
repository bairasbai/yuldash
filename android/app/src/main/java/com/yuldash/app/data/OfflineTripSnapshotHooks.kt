package com.yuldash.app.data

import android.content.SharedPreferences
import android.os.SystemClock
import org.json.JSONObject
import java.util.UUID

/** Domain projections of real HTTP results. Never treats an arbitrary cached DTO as a network read. */
internal object OfflineTripSnapshotHooks {
    private var scope: String? = null
    private var rejected = false
    private var incompleteAuthWrite = false
    fun selected(value: AuthStorePolicy.Selection?) { rejected = value?.snapshotScopeRejected == true }
    fun restore(prefs: SharedPreferences?, loggedIn: Boolean, userId: Int?, generation: Long) {
        scope = if (loggedIn && !rejected && !incompleteAuthWrite) resolveScope(prefs) else null
        OfflineTripSnapshots.activate(userId.takeIf { loggedIn }, scope, generation)
    }
    private fun resolveScope(prefs: SharedPreferences?): String? {
        prefs ?: return null
        val read = runCatching { prefs.getString(SNAPSHOT_AUTH_SCOPE, null) }
        if (read.isFailure) return null
        val saved = read.getOrNull()
        if (saved != null && !runCatching { UUID.fromString(saved).toString() == saved }.getOrDefault(false)) return null
        val candidate = saved?.takeUnless(OfflineTripSnapshots::scopeRetired) ?: UUID.randomUUID().toString()
        // Confirm durability even after a previous commit(false) changed SharedPreferences memory.
        return candidate.takeIf { runCatching { prefs.edit().putString(SNAPSHOT_AUTH_SCOPE, candidate).commit() }.getOrDefault(false) }
    }
    fun newSession(userId: Int?, value: String, generation: Long) {
        scope = value; rejected = false; incompleteAuthWrite = false
        OfflineTripSnapshots.activate(userId, value, generation)
    }
    fun clearSession(generation: Long) { scope = null; OfflineTripSnapshots.activate(null, null, generation) }
    fun refreshed(userId: Int?, generation: Long) {
        OfflineTripSnapshots.activate(userId, scope.takeUnless { incompleteAuthWrite }, generation)
    }
    fun authWriteResult(saved: Boolean): Boolean {
        if (!saved) { incompleteAuthWrite = true; OfflineTripSnapshots.suspendTrust() }
        return saved
    }
    fun authFailure(failure: Throwable): Result<Unit> {
        OfflineTripSnapshots.suspendTrust()
        return Result.failure(failure)
    }
    fun resetForTest() { scope = null; rejected = false; incompleteAuthWrite = false; OfflineTripSnapshots.resetForTest() }
    private fun prepareRead() { OfflineTripSnapshots.activate(ApiClient.myUserId(), scope.takeUnless { incompleteAuthWrite }, ApiClient.queueSessionGeneration()) }
    suspend fun acceptedPrivateChange(path: String, owner: SnapshotOwner?): SnapshotPersistence {
        if (owner == null || !OfflineTripSnapshots.current(owner)) return SnapshotPersistence.STALE
        val match = Regex("^/bookings/([1-9][0-9]*)/(meeting-point(?:/(?:answer|withdraw))?|confirm)$").matchEntire(path)
            ?: return SnapshotPersistence.UNCHANGED
        val bookingId = match.groupValues[1].toIntOrNull() ?: return SnapshotPersistence.UNCHANGED
        return OfflineTripSnapshots.privateChanged(owner, bookingId)
    }

    suspend fun details(bookingId: Int, expectedGeneration: Long? = null,
        navigation: TripNavigationReadGate? = null,
        shouldObserve: (BookingDetailsDto) -> Boolean = { true },
    ): Result<BookingDetailsDto> {
        navigation?.checkOpen()
        prepareRead()
        val started = android.os.SystemClock.elapsedRealtime()
        val generation = expectedGeneration ?: ApiClient.queueSessionGeneration()
        val read = SnapshotTransportRead(bookingId, SnapshotAuthorityKind.DETAILS, generation, OfflineTripSnapshots, navigation)
        val result = ApiClient.readTripSnapshotJson("/bookings/$bookingId/details", read).mapCatching {
            require(!it.has("contact_unlocked") || it.get("contact_unlocked") is Boolean)
            parseBookingDetailsDto(it, started).also { value ->
                require(value.bookingId == bookingId && value.rideId > 0 && value.role in setOf("driver", "passenger") &&
                    value.status in setOf("pending", "confirmed", "onboard", "done", "cancelled"))
            }
        }
        if (result.isFailure && result.exceptionOrNull() !is java.io.IOException && result.exceptionOrNull() !is ApiException) read.invalid()
        navigation?.checkOpen()
        // An explicit access closure has already revoked this booking and handled its disk barrier.
        if (result.isFailure && !read.terminalDenial) OfflineTripSnapshots.failedDetails(read.ticket, bookingId, read.fallbackAllowed)
        result.getOrNull()?.takeIf(shouldObserve)?.let { value -> read.proof()?.let {
            if (!OfflineTripSnapshots.acceptDetails(it, value)) {
                OfflineTripSnapshots.failedDetails(it)
                return Result.failure(ApiException(409, "", "snapshot_superseded"))
            }
        } }
        return result
    }
    suspend fun state(bookingId: Int, navigation: TripNavigationReadGate? = null): SnapshotReadResult<TripStateDto> {
        navigation?.checkOpen()
        prepareRead()
        val read = SnapshotTransportRead(bookingId, SnapshotAuthorityKind.ROLE, ApiClient.queueSessionGeneration(), OfflineTripSnapshots, navigation)
        val result = ApiClient.readTripSnapshotJson("/bookings/$bookingId/role", read).mapCatching { parseState(it) }
        if (result.isFailure && result.exceptionOrNull() !is java.io.IOException && result.exceptionOrNull() !is ApiException) read.invalid()
        navigation?.checkOpen()
        if (result.isFailure && !read.terminalDenial) OfflineTripSnapshots.failedRead(read.ticket, bookingId, read.fallbackAllowed)
        val value = result.getOrNull()
        val proof = value?.let { read.proof() }
        val accepted = if (proof != null && value != null) AcceptedRoleRead.accept(proof, value) else null
        val delivered = if (proof != null && accepted == null) Result.failure(ApiException(409, "", "snapshot_superseded")) else result
        if (result.isFailure && read.fallbackAllowed) OfflineTripSnapshots.offerFallback(read.ticket, bookingId)
        return SnapshotReadResult(delivered, result.isFailure && read.fallbackAllowed, read.ticket, accepted)
    }
    private fun parseState(value: JSONObject): TripStateDto {
        require(value.optString("role") in setOf("driver", "passenger") &&
            value.optString("status") in setOf("pending", "confirmed", "onboard", "done", "cancelled"))
        require(value.optString("driver_phase") in setOf("", "departed", "arriving"))
        require(value.optString("status") != "onboard" || snapshotEpoch(parseBoardingUndo(value).onboardAt) != null)
        return TripStateDto(value.optString("role"), value.optString("status"), value.optString("driver_phase"),
            value.optBoolean("arrival_verified", false), value.optBoolean("alone_with_driver", false), value.optInt("peer_id"),
            value.optInt("boarding_undo_sec"), value.optInt("problem_report_sec"), value.optBoolean("cancelled_in_transit", false),
            parseBoardingUndo(value), parseNoShowTerms(value).takeIf { it.controlCall != null }, parseDetourReportOptions(value),
            childRestraintRefusalAvailable = value.opt("child_restraint_refusal_available") == true)
    }
    suspend fun code(bookingId: Int): Result<String> {
        prepareRead()
        val owner = OfflineTripSnapshots.currentOwner() ?: return ApiClient.staleSession()
        repeat(2) { attempt ->
            if (!OfflineTripSnapshots.current(owner)) return ApiClient.staleSession()
            var expected = OfflineTripSnapshots.projection(bookingId)
            val permit = expected?.permit
            if (attempt > 0 || expected == null || expected.driverCodeBlocked || permit?.input?.let {
                    OfflineTripSnapshots.gate.canObserve(permit, permit.ticket, bookingId, it, permit.inputRide, permit.inputRoute)
                } != true) {
                details(bookingId); expected = OfflineTripSnapshots.projection(bookingId)
            }
            if (!OfflineTripSnapshots.current(owner)) return ApiClient.staleSession()
            val projection = expected?.takeIf { (it.details.role == "driver" ||
                it.details.role == "passenger" && it.details.status == "confirmed") &&
                !it.driverCodeBlocked && OfflineTripSnapshots.privateDetails(it.details) }
                ?: return Result.failure(IllegalStateException("Current participant details required"))
            val read = SnapshotTransportRead(bookingId, SnapshotAuthorityKind.DETAILS, owner.generation, OfflineTripSnapshots)
            var semanticBlank = false
            val result = ApiClient.readTripSnapshotJson("/bookings/$bookingId/boarding-code", read).mapCatching {
                it.getString("code").also { code ->
                    semanticBlank = it.opt("code") is String && code.isBlank()
                    require(code.isNotBlank())
                }
            }
            val code = result.getOrNull()
            val proof = read.proof()
            if (semanticBlank) {
                proof?.let { OfflineTripSnapshots.denyBlankCode(projection, it) }
                return result
            }
            if (code != null && proof != null && OfflineTripSnapshots.attachCode(projection, code, proof)) return result
            if (result.isFailure) {
                if (!read.terminalDenial) OfflineTripSnapshots.failedRead(read.ticket, bookingId, read.fallbackAllowed)
                return result
            }
            // Refresh/revision change needs another actual DETAILS+code GET, never an old blob.
        }
        return Result.failure(IllegalStateException("Participant details changed during code read"))
    }
    suspend fun receipt(bookingId: Int, generation: Long?): Result<TripReceiptDto> {
        prepareRead()
        val read = SnapshotTransportRead(bookingId, SnapshotAuthorityKind.HISTORY, generation ?: ApiClient.queueSessionGeneration(), OfflineTripSnapshots)
        // Начало чтения даёт консервативную границу даже при задержке ответа.
        val startedElapsedMs = SystemClock.elapsedRealtime()
        return ApiClient.readTripSnapshotJson("/trips/$bookingId/receipt", read).mapCatching {
            parseTripReceiptDto(it, startedElapsedMs).also { value ->
                require(value.bookingId == bookingId && value.rideId > 0 && value.role in setOf("driver", "passenger"))
            }
        }.onSuccess { value -> read.proof()?.let { OfflineTripSnapshots.acceptHistory(it, value) } }
    }
    suspend fun boarding(bookingId: Int, role: String, generation: Long, request: suspend () -> Result<JSONObject>): Result<BoardingResult> {
        val ticket = OfflineTripSnapshots.gate.beginMutation(bookingId)?.takeIf { it.ticket.owner.generation == generation }
        return request().map(::parseBoardingResult).onSuccess { OfflineTripSnapshots.acknowledge(ticket, role, it) }
    }
    suspend fun driverStatus(bookingId: Int, status: String, generation: Long, request: suspend (Long) -> Result<JSONObject>): Result<Unit> {
        val ticket = OfflineTripSnapshots.gate.beginMutation(bookingId)?.takeIf { it.ticket.owner.generation == generation }
        return request(generation).map { body ->
            when {
                body.optString("status") in setOf("done", "cancelled") -> OfflineTripSnapshots.terminal(ticket?.ticket, bookingId, body.optString("status"), "driver")
                status == "boarded" -> OfflineTripSnapshots.acknowledge(ticket, "driver", parseBoardingResult(body))
                status in setOf("departed", "arriving") -> acknowledgeDriverPhase(ticket, status, body)
                else -> if (ticket != null && OfflineTripSnapshots.current(ticket.ticket.owner)) {
                    OfflineTripSnapshots.privateChanged(ticket.ticket.owner, bookingId)
                }
            }
        }
    }
    suspend fun arriving(bookingId: Int, generation: Long, request: suspend () -> Result<JSONObject>): Result<NoShowTerms> {
        val ticket = OfflineTripSnapshots.gate.beginMutation(bookingId)?.takeIf { it.ticket.owner.generation == generation }
        return request().map { body ->
            acknowledgeDriverPhase(ticket, "arriving", body)
            parseNoShowTerms(body)
        }
    }
    private suspend fun acknowledgeDriverPhase(ticket: SnapshotMutationTicket?, requested: String, body: JSONObject) {
        // Точный повтор может вернуть уже сброшенную фазу после смены места.
        val phase = body.opt("driver_phase") as? String ?: requested
        OfflineTripSnapshots.acknowledgePhase(ticket, phase, body.optString("status"))
    }
    suspend fun rideTerminal(rideId: Int, request: suspend (Long) -> Result<JSONObject>): Result<Unit> {
        val generation = ApiClient.queueSessionGeneration()
        val ticket = OfflineTripSnapshots.ticket()?.takeIf { it.owner.generation == generation }
        return request(generation).map { if (it.optString("status") in setOf("done", "cancelled")) OfflineTripSnapshots.close(ticket, rideId, true) }
    }
}

internal fun parseDetourReportOptions(value: JSONObject): List<DetourReportReference> {
    if (value.optString("role") != "passenger" || value.optInt("peer_id") <= 0) return emptyList()
    val options = value.optJSONArray("detour_report_options") ?: return emptyList()
    if (options.length() > 2) return emptyList()
    return (0 until options.length()).mapNotNull { index ->
        val option = options.optJSONObject(index) ?: return@mapNotNull null
        val kind = option.optString("kind")
        val id = option.opt("proposal_id") as? String ?: return@mapNotNull null
        val version = option.opt("proposal_version") as? Int ?: return@mapNotNull null
        if (kind !in setOf("pickup", "dropoff") || id.isEmpty() || id.length > 40 || version < 1) return@mapNotNull null
        DetourReportReference(kind, id, version)
    }.distinct()
}

/** Acceptance of one exact ROLE payload; never a LIVE/private permit or a reusable terminal flag. */
internal class AcceptedRoleRead private constructor(
    private val proof: SnapshotNetworkProof, private val value: TripStateDto,
) {
    private fun currentEpoch(bookingId: Int, owner: SnapshotOwner?, delivered: TripStateDto): Long? {
        val request = proof.request
        if (owner == null || value !== delivered || request.bookingId != bookingId ||
            request.kind != SnapshotAuthorityKind.ROLE || proof.owner != owner ||
            !OfflineTripSnapshots.current(owner) || !proof.verified() ||
            !OfflineTripSnapshots.gate.current(request.ticket)) return null
        return OfflineTripSnapshots.gate.beginRead(bookingId, SnapshotAuthorityKind.ROLE)
            ?.takeIf { it.ticket.owner == owner }?.epoch
    }

    fun matches(bookingId: Int, owner: SnapshotOwner?, delivered: TripStateDto): Boolean {
        if (currentEpoch(bookingId, owner, delivered) != proof.request.epoch) return false
        val terminal = OfflineTripSnapshots.terminal(bookingId) ?: return false
        return terminal.owner == owner && terminal.role == "passenger" && terminal.status == "cancelled" &&
            value.role == "passenger" && value.status == "cancelled"
    }

    fun detourReportAccess(bookingId: Int, owner: SnapshotOwner?, delivered: TripStateDto): DetourReportAccess? {
        val epoch = currentEpoch(bookingId, owner, delivered) ?: return null
        if (value.status in setOf("done", "cancelled")) {
            // An accepted terminal read closes the live epoch. Only its exact terminal fact can be used here.
            val terminal = OfflineTripSnapshots.terminal(bookingId) ?: return null
            if (terminal.owner != owner || terminal.sequence != proof.request.ticket.sequence || terminal.roleEpoch != epoch) return null
        } else if (epoch != proof.request.epoch) return null
        return if (value.role == "passenger" && value.peerId > 0) {
            DetourReportAccess(proof.request.ticket.sequence, value.peerId, value.detourReportOptions)
        } else DetourReportAccess(proof.request.ticket.sequence, 0, emptyList())
    }

    companion object {
        suspend fun accept(proof: SnapshotNetworkProof, value: TripStateDto): AcceptedRoleRead? =
            if (proof.request.kind == SnapshotAuthorityKind.ROLE && OfflineTripSnapshots.acceptRole(proof, value))
                AcceptedRoleRead(proof, value) else null
    }
}
