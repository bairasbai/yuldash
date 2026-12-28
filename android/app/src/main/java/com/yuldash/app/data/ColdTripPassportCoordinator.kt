package com.yuldash.app.data

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

/** The list receives only a lifetime for the exact public summary it displays. */
internal suspend fun savedPassportRemaining(summary: HistoricalTripSummary): Long? = withContext(Dispatchers.IO) {
    if (!OfflineTripSnapshots.canDrawHistorical(summary)) return@withContext null
    val passport = OfflineTripSnapshots.loadColdPassport(summary.owner, summary.bookingId) ?: return@withContext null
    if (passport.grant.snapshotCandidate != summary.candidate || !OfflineTripSnapshots.canDrawHistorical(summary) ||
        !OfflineTripSnapshots.canDrawCold(passport)) return@withContext null
    passport.remaining(OfflineTripSnapshots.clockInBoot(summary.stateStamp.boot))
}

/** Coordinates the secure passport and its separate authority in the snapshot repository. */
internal enum class TripPrivateCommandKind(val barrier: String) {
    ShortfallCancellation("shortfall-cancel"),
    ShortfallJunction("shortfall-junction"),
}

internal class ColdTripPassportCoordinator(
    private val diskAccess: Mutex,
    private val app: () -> Context?,
    private val storageEpoch: () -> Long,
    private val repo: (SnapshotOwner) -> OfflineTripSnapshotRepository?,
    private val readProjection: (Int) -> TripPrivateProjection?,
    private val proofCurrent: (SnapshotNetworkProof) -> Boolean,
    private val changed: () -> Unit,
    private val jobs: CoroutineScope,
    private val reportSave: (SnapshotPersistence) -> Unit,
    val privateCommandHeld: (SnapshotOwner, Int) -> Boolean = { _, _ -> false },
    private val persistRevocation: suspend (SnapshotColdRevocation, OfflineTripSnapshotRepository) -> SnapshotPersistence,
) {
    private data class ColdSavePreparation(
        val owner: SnapshotOwner,
        val projection: TripPrivateProjection,
        val permit: SnapshotAuthorityPermit,
        val state: SnapshotState,
        val rideId: Int,
        val route: SnapshotRoute,
        val detailsTicket: SnapshotTicket,
        val barrier: String,
    )

    private fun prepareColdSave(pass: TripPass, expectedGeneration: Long?): ColdSavePreparation? = synchronized(OfflineTripSnapshots) {
        if (expectedGeneration != null && expectedGeneration != ApiClient.queueSessionGeneration()) return null
        val projection = readProjection(pass.bookingId) ?: return null
        val owner = projection.owner
        val permit = projection.permit ?: return null
        val boarded = projection.details.status == "onboard"
        val authorityProof = if (boarded) projection.proof else projection.codeProof ?: return null
        val detailsTicket = projection.proof.request.ticket
        val authorityTicket = authorityProof.request.ticket
        val route = SnapshotRoute(projection.details.fromCity, projection.details.toCity, projection.details.departAt,
            projection.details.pickupStop, projection.details.dropoffStop, projection.details.rideHasStops)
        if (!OfflineTripSnapshots.cacheEnabled(owner) || OfflineTripSnapshots.coldPassport.privateCommandHeld(owner, pass.bookingId) ||
            projection.details.role != "passenger" ||
            !passportBoardingCodeMatches(projection.details.status, pass.boardingCode) ||
            privateTripFingerprint(projection.details, pass) != projection.fingerprint ||
            !OfflineTripSnapshots.privateDetails(projection.details) || !proofCurrent(projection.proof) || !proofCurrent(authorityProof) ||
            projection.proof.request.kind != SnapshotAuthorityKind.DETAILS ||
            authorityProof.request.kind != SnapshotAuthorityKind.DETAILS || authorityProof.owner != owner ||
            authorityProof.request.bookingId != pass.bookingId || authorityProof.request.epoch != projection.proof.request.epoch ||
            permit.kind != SnapshotAuthorityKind.DETAILS || permit.ticket != authorityTicket ||
            permit.fingerprint != projection.fingerprint || detailsTicket.process != authorityTicket.process ||
            (!boarded && detailsTicket.sequence >= authorityTicket.sequence) || permit.inputRide != projection.details.rideId ||
            permit.inputRoute != route || !route.valid) return null
        val state = permit.input ?: return null
        val rideId = projection.details.rideId.takeIf { it > 0 } ?: return null
        val rawHash = snapshotHash(pass.toJson().toString())
        val barrier = "blocked:" + snapshotHash("cold-save\n$detailsTicket\n$authorityTicket\n${projection.fingerprint}\n$rawHash")
        return ColdSavePreparation(owner, projection, permit, state, rideId, route, detailsTicket, barrier)
    }

    suspend fun saveColdPassport(
        context: Context,
        pass: TripPass,
        retryMigration: Boolean = false,
        expectedGeneration: Long? = null,
        shouldContinue: () -> Boolean = { true },
    ): SnapshotPersistence = withContext(Dispatchers.IO) {
        val epoch = storageEpoch()
        val result = diskAccess.withLock {
            if (epoch != storageEpoch() || !shouldContinue()) return@withLock SnapshotPersistence.STALE
            val preparation = prepareColdSave(pass, expectedGeneration) ?: return@withLock SnapshotPersistence.STALE
            val owner = preparation.owner
            val store = repo(owner) ?: return@withLock SnapshotPersistence.NOT_DURABLE
            val permit = preparation.permit
            val state = preparation.state
            val rideId = preparation.rideId
            val route = preparation.route
            val bookingId = pass.bookingId
            val began = store.beginColdSave(permit, state, rideId, route, preparation.barrier)
            if (began != SnapshotPersistence.COMMITTED) return@withLock began
            if (!shouldContinue() || prepareColdSave(pass, expectedGeneration) == null) {
                return@withLock SnapshotPersistence.STALE
            }
            val receipt = TripPassStore.commitSecure(context, pass, preparation.projection.fingerprint,
                retryMigration, expectedGeneration) ?: return@withLock SnapshotPersistence.DURABLY_BLOCKED
            if (!shouldContinue() || prepareColdSave(pass, expectedGeneration) == null) {
                return@withLock SnapshotPersistence.STALE
            }
            val observed = store.observe(permit.ticket, bookingId, state, rideId, route,
                permit = permit, coldSave = true)
            if (observed != SnapshotPersistence.COMMITTED) return@withLock observed
            if (!shouldContinue() || prepareColdSave(pass, expectedGeneration) == null) {
                return@withLock SnapshotPersistence.STALE
            }
            store.commitColdGrant(permit, preparation.detailsTicket, receipt, state, rideId, route)
        }
        // Publish a completed disk write even if the requesting screen leaves while IO returns.
        reportSave(result)
        result
    }

    suspend fun loadColdPassport(owner: SnapshotOwner, bookingId: Int, navigation: TripNavigationReadGate?): ColdTripPassport? = withContext(Dispatchers.IO) {
        val context = app() ?: return@withContext null
        val epoch = storageEpoch()
        diskAccess.withLock {
            if (epoch != storageEpoch() || !OfflineTripSnapshots.cacheEnabled(owner) || navigation?.isOpen == false) return@withLock null
            val store = repo(owner) ?: return@withLock null
            val restore = OfflineTripSnapshots.gate.beginColdRestore(owner, bookingId) ?: return@withLock null
            val candidate = TripPassStore.readSecureCandidate(context, owner, bookingId) ?: return@withLock null
            store.loadCold(owner, bookingId, candidate, restore) {
                TripPassStore.scrubUsedBoardingCode(context, owner, it)
            }?.takeIf { navigation?.isOpen != false }
        }
    }

    suspend fun observePassengerBookings(ticket: SnapshotTicket?, bookings: List<BookingMineDto>) {
        if (ticket == null || bookings.none { it.status == "onboard" && it.id > 0 && it.rideId > 0 }) return
        withContext(Dispatchers.IO + NonCancellable) {
            val gates = OfflineTripSnapshots.gate
            val owner = ticket.owner
            for (booking in bookings) {
                if (booking.status != "onboard" || booking.id <= 0 || booking.rideId <= 0) continue
                val boarding = SnapshotState("passenger", "onboard", onboardAt = snapshotEpoch(booking.onboardAt)?.toString())
                diskAccess.withLock {
                    if (!gates.current(ticket)) return@withLock
                    val store = repo(owner)
                    val persisted = store?.observe(ticket, booking.id, boarding, booking.rideId, fromPassengerList = true)
                    if (store == null && !OfflineTripSnapshots.cacheEnabled(owner)) {
                        gates.acceptListedBoarding(ticket, booking.id, booking.rideId, boarding, stored = null)
                    }
                    fun stillCurrent() = gates.listedBoardingCurrent(ticket, booking.id) ||
                        (persisted == SnapshotPersistence.UNCHANGED && boarding.onboardAt != null &&
                            gates.sameListedBoardingCurrent(ticket, booking.id, booking.rideId, boarding))
                    if (stillCurrent()) {
                        if (gates.listedBoardingCurrent(ticket, booking.id)) changed()
                        scrubConsumedBoardingCode(owner, booking.id, ::stillCurrent)
                    }
                }
            }
        }
    }

    suspend fun clearConsumedBoardingCode(
        owner: SnapshotOwner, bookingId: Int, stillCurrent: () -> Boolean,
    ): Unit = withContext(Dispatchers.IO + NonCancellable) {
        diskAccess.withLock { scrubConsumedBoardingCode(owner, bookingId, stillCurrent) }
    }

    private suspend fun scrubConsumedBoardingCode(
        owner: SnapshotOwner, bookingId: Int, stillCurrent: () -> Boolean,
    ) {
        if (!OfflineTripSnapshots.cacheEnabled(owner) || !stillCurrent()) return
        val context = app() ?: return
        val candidate = TripPassStore.readSecureCandidate(context, owner, bookingId) ?: return
        if (candidate.pass.boardingCode.isEmpty()) return
        val restore = OfflineTripSnapshots.gate.beginColdRestore(owner, bookingId)
        val migrated = restore?.let { request ->
            repo(owner)?.loadCold(owner, bookingId, candidate, request) {
                if (stillCurrent()) TripPassStore.scrubUsedBoardingCode(context, owner, it) else null
            }
        }
        if (migrated?.snapshot?.state?.status != "onboard" && stillCurrent()) {
            // Without an onboard grant to rebind, a fresh details read is required for the cold copy.
            TripPassStore.scrubUsedBoardingCode(context, owner, candidate)
        }
    }

    fun canDrawHistorical(
        value: HistoricalTripSummary,
        persistExpiry: suspend (Long, HistoricalTripSummary) -> SnapshotPersistence,
    ): Boolean {
        val gate = OfflineTripSnapshots.gate
        if (!OfflineTripSnapshots.cacheEnabled(value.owner) ||
            !gate.allowsHistorical(value.owner, value.bookingId, value.rideId, value.candidate)) return false
        val now = OfflineTripSnapshots.clock() ?: return false
        if (value.remaining(now) != null) return true
        if (gate.expireCandidate(value.owner, value.bookingId, value.candidate)) {
            val epoch = storageEpoch()
            changed()
            jobs.launch { persistExpiry(epoch, value) }
        }
        return false
    }

    fun canDrawCold(value: ColdTripPassport): Boolean {
        val owner = value.snapshot.owner
        val grant = value.grant
        if (!OfflineTripSnapshots.cacheEnabled(owner) || OfflineTripSnapshots.coldPassport.privateCommandHeld(owner, value.snapshot.bookingId) ||
            !grant.valid || grant.ownerId != owner.userId ||
            grant.origin != owner.origin || grant.scope != owner.scope ||
            grant.bookingId != value.snapshot.bookingId || grant.rideId != value.snapshot.rideId ||
            value.snapshot.state.role != "passenger" || value.pass.bookingId != value.snapshot.bookingId ||
            !passportBoardingCodeMatches(value.snapshot.state.status, value.pass.boardingCode) ||
            grant.tripPassSha256 != snapshotHash(value.pass.toJson().toString())) {
            return false
        }
        val now = OfflineTripSnapshots.clock()
        if (now == null || value.remaining(now) == null) {
            val gate = OfflineTripSnapshots.gate
            if (gate.expireCandidate(owner, value.snapshot.bookingId, grant.snapshotCandidate)) changed()
            val revocation = gate.ticket()?.takeIf { it.owner == owner }
                ?.let { gate.revokeCold(it, value.snapshot.bookingId) }
            val store = repo(owner)
            if (revocation != null && store != null) {
                jobs.launch { persistRevocation(revocation, store) }
            }
            return false
        }
        return OfflineTripSnapshots.gate.allowsCold(value)
    }

    suspend fun setPrivateCommandHold(
        ticket: SnapshotTicket, bookingId: Int, commandKey: String, held: Boolean,
        kind: TripPrivateCommandKind = TripPrivateCommandKind.ShortfallCancellation,
    ): Boolean = withContext(Dispatchers.IO) {
        val store = repo(ticket.owner) ?: return@withContext false
        store.setPrivateCommandHold(ticket, bookingId, commandKey, held, kind)
    }

    private val revocations = Mutex()

    suspend fun revokeColdDurably(owner: SnapshotOwner, bookingId: Int): SnapshotPersistence = revocations.withLock {
        // A migration retry and an explicit removal must not invalidate each other's durable attempt.
        if (!OfflineTripSnapshots.current(owner)) return@withLock SnapshotPersistence.STALE
        val gate = OfflineTripSnapshots.gate
        val ticket = gate.ticket()?.takeIf { it.owner == owner } ?: return@withLock SnapshotPersistence.STALE
        val revocation = gate.revokeCold(ticket, bookingId) ?: return@withLock SnapshotPersistence.STALE
        val store = repo(owner) ?: return@withLock SnapshotPersistence.NOT_DURABLE
        persistRevocation(revocation, store)
    }

    fun retryRemovedPassports(bookingIds: Set<Int>) {
        if (bookingIds.isEmpty()) return
        val owner = OfflineTripSnapshots.currentOwner()?.takeIf(OfflineTripSnapshots::cacheEnabled) ?: return
        // Pass-store initialization can already hold its monitor and the auth lock.
        jobs.launch {
            for (bookingId in bookingIds) revokeColdDurably(owner, bookingId)
        }
    }
}
