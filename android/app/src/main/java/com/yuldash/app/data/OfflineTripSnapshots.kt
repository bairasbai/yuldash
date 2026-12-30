package com.yuldash.app.data

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.cancelChildren
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.util.UUID
import java.util.concurrent.atomic.AtomicReference

/** Application-owned process authority; neither init nor a durable scope grants a trip. */
internal object OfflineTripSnapshots : SnapshotTransportAuthority {
    private val active = AtomicReference<SnapshotOwner?>(null)
    override var gate = SnapshotAuthorityGate(active)
        private set
    private val jobs = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val diskAccess = Mutex()
    @Volatile private var storageEpoch = 0L
    @Volatile private var resetPending = false
    private val owners = MutableStateFlow<SnapshotOwner?>(null)
    val owner = owners.asStateFlow()
    private val revisions = MutableStateFlow(0L)
    val version = revisions.asStateFlow()
    private val writes = MutableStateFlow(SnapshotPersistence.UNCHANGED)
    val persistence = writes.asStateFlow()
    private data class Live(val permit: SnapshotAuthorityPermit, val stamp: SnapshotClock)
    private val live = mutableMapOf<Int, Live>()
    private val details = mutableMapOf<Int, TripPrivateProjection>()
    private val driverCodes = mutableMapOf<Int, DriverBoardingCodeProjection>()
    private val histories = mutableMapOf<Int, Pair<TripReceiptDto, SnapshotOwner>>()
    private val warmFallbacks = mutableMapOf<Int, OfflineTripSnapshot>()
    private val terminals = mutableMapOf<Int, SnapshotTerminal>()
    @Volatile private var app: Context? = null
    @Volatile private var repository: OfflineTripSnapshotRepository? = null
    @Volatile private var durable = false
    private var transientIdentity: Triple<String, Int, Long>? = null
    private var transientScope: String? = null
    private val retiredNamespaces = mutableSetOf<String>()
    @Volatile private var suppliedClock: (() -> SnapshotClock?)? = null

    fun init(context: Context) { app = context.applicationContext }
    private fun changed() { revisions.update { it + 1 } }
    override fun currentOwner(): SnapshotOwner? = active.get()?.takeIf {
        it.valid && ApiClient.isCurrentSession(it.generation) && ApiClient.myUserId() == it.userId &&
            snapshotOrigin(ApiClient.apiBase()) == it.origin
    }
    override fun cacheEnabled(owner: SnapshotOwner): Boolean = durable && !resetPending && currentOwner() == owner
    fun current(value: SnapshotOwner): Boolean = currentOwner() == value
    fun ticket(): SnapshotTicket? = currentOwner()?.let { gate.ticket() }
    @Synchronized fun scopeRetired(scope: String): Boolean {
        val id = ApiClient.myUserId() ?: return false
        val origin = snapshotOrigin(ApiClient.apiBase()) ?: return false
        return SnapshotOwner(id, scope, ApiClient.queueSessionGeneration(), origin).namespace in retiredNamespaces
    }
    /** No ciphertext is opened in process-only mode. Its UUID is stable for this exact identity. */
    @Synchronized fun activate(userId: Int?, durableScope: String?, generation: Long) {
        val origin = snapshotOrigin(ApiClient.apiBase())
        val identity = if (origin != null && userId != null && userId > 0 && ApiClient.isCurrentSession(generation))
            Triple(origin, userId, generation) else null
        val validScope = durableScope?.takeIf { runCatching { UUID.fromString(it).toString() == it }.getOrDefault(false) }
            ?.takeUnless { identity != null && SnapshotOwner(identity.second, it, generation, identity.first).namespace in retiredNamespaces }
        val scope = if (identity == null) null else validScope ?: run {
            val retired = transientScope?.let { SnapshotOwner(identity.second, it, generation, identity.first).namespace in retiredNamespaces } == true
            if (transientIdentity != identity || retired) { transientIdentity = identity; transientScope = UUID.randomUUID().toString() }
            transientScope
        }
        val next = if (identity != null && scope != null) SnapshotOwner(identity.second, scope, generation, identity.first) else null
        val old = active.get()
        val oldDurable = durable
        val nextDurable = next != null && validScope != null
        if (old == next && oldDurable == nextDurable) return
        // Revoke BEFORE publishing another owner or scheduling any disk operation.
        old?.takeIf { it.namespace != next?.namespace }?.let { gate.retire(it); retiredNamespaces += it.namespace }
        active.set(null)
        live.clear(); details.clear(); driverCodes.clear(); histories.clear(); terminals.clear(); warmFallbacks.clear()
        active.set(next); durable = nextDurable; owners.value = next; changed()
        val existing = repository
        // A healthy identity with bad optional scope must perform NO old-cache IO. Explicit
        // logout uses its ordered exact-file cleanup; a new durable session retires its old scope.
        if (old != null && oldDurable && nextDurable && existing != null && old.namespace != next?.namespace) {
            val epoch = storageEpoch
            jobs.launch { publish(epoch) { existing.retire(old) } }
        }
    }
    @Synchronized fun suspendTrust() {
        val value = currentOwner()
        transientIdentity = null; transientScope = null
        activate(value?.userId, null, value?.generation ?: ApiClient.queueSessionGeneration())
    }

    private fun repo(owner: SnapshotOwner): OfflineTripSnapshotRepository? {
        if (!cacheEnabled(owner)) return null
        repository?.let { return it }
        return synchronized(this) {
            repository ?: app?.let { context -> runCatching {
                val cleanup = SnapshotLogoutCleanup(context)
                if (cleanup.pending() != false) {
                    if (cleanup.pending() == true) logoutCleanup()
                    return@runCatching null
                }
                OfflineTripSnapshotRepository(SnapshotPreferencesDisk.open(context), active, ::clock, gate, ::changed)
                    .also { repository = it }
            }.getOrNull() }
        }
    }
    fun clock(): SnapshotClock? {
        suppliedClock?.let { return it() }
        return app?.let(::readBootSnapshotClock)
    }
    /** Memory projections cannot cross a boot/process. No optional BOOT_COUNT read is needed. */
    fun processClock(): SnapshotClock = clockInBoot(0).let { if (it.boot == 0) it else it.copy(boot = 0) }
    fun clockInBoot(boot: Int): SnapshotClock = suppliedClock?.invoke() ?: sampleSnapshotClock(boot)
    private suspend fun publish(epoch: Long = storageEpoch, durableAck: Boolean = false, action: suspend () -> SnapshotPersistence): SnapshotPersistence {
        val write: suspend () -> SnapshotPersistence = {
            diskAccess.withLock {
                if (epoch != storageEpoch) SnapshotPersistence.STALE
                else runCatching { action() }.getOrDefault(SnapshotPersistence.NOT_DURABLE)
            }
        }
        val result = if (durableAck) withContext(NonCancellable) { write() } else write()
        writes.value = result
        changed()
        return result
    }
    suspend fun load(owner: SnapshotOwner, bookingId: Int): OfflineTripSnapshot? = withContext(Dispatchers.IO) {
        val epoch = storageEpoch
        diskAccess.withLock { if (epoch != storageEpoch) null else repo(owner)?.load(owner, bookingId) }
    }
    suspend fun historicalSummaries(): List<HistoricalTripSummary> = withContext(Dispatchers.IO) {
        val owner = currentOwner() ?: return@withContext emptyList()
        if (!cacheEnabled(owner)) return@withContext emptyList()
        val epoch = storageEpoch
        diskAccess.withLock {
            if (epoch != storageEpoch || !cacheEnabled(owner)) emptyList()
            else repo(owner)?.historical(owner).orEmpty().takeIf { cacheEnabled(owner) }.orEmpty()
        }
    }
    fun canDrawHistorical(value: HistoricalTripSummary): Boolean = coldPassport.canDrawHistorical(value) { epoch, summary ->
        publish(epoch, durableAck = true) {
            repo(summary.owner)?.persistObservedExpiry(summary) ?: SnapshotPersistence.STALE
        }
    }
    fun canDrawSnapshot(value: OfflineTripSnapshot): Boolean = cacheEnabled(value.owner) &&
        gate.allowsSnapshot(value.owner, value.bookingId, value.state, value.rideId, value.route)

    internal val coldPassport = ColdTripPassportCoordinator(
        diskAccess, { app }, { storageEpoch }, ::repo, { details[it] }, ::proofCurrent, ::changed, jobs,
        { writes.value = it; changed() }, { owner, booking -> !current(owner) || resetPending ||
            (cacheEnabled(owner) && repository?.privateCommandHeld(owner, booking) == true) },
    ) { revocation, store -> publish(durableAck = true) { store.revokeCold(revocation) } }

    suspend fun saveColdPassport(context: Context, pass: TripPass, retryMigration: Boolean = false,
        expectedGeneration: Long? = null, shouldContinue: () -> Boolean = { true }): SnapshotPersistence =
        coldPassport.saveColdPassport(context, pass, retryMigration, expectedGeneration, shouldContinue)

    suspend fun updateColdBoardingCode(
        context: Context,
        bookingId: Int,
        code: String,
        expectedGeneration: Long? = null,
        retryMigration: Boolean = false,
    ): SnapshotPersistence {
        if (code.isBlank() || (expectedGeneration != null && expectedGeneration != ApiClient.queueSessionGeneration())) {
            return SnapshotPersistence.STALE
        }
        val current = privatePass(bookingId) ?: return SnapshotPersistence.STALE
        return saveColdPassport(context, current.copy(boardingCode = code), retryMigration, expectedGeneration)
    }

    suspend fun loadColdPassport(owner: SnapshotOwner, bookingId: Int,
        navigation: TripNavigationReadGate? = null): ColdTripPassport? =
        coldPassport.loadColdPassport(owner, bookingId, navigation)

    fun canDrawCold(value: ColdTripPassport): Boolean = coldPassport.canDrawCold(value)

    private fun timeCurrent(owner: SnapshotOwner, bookingId: Int, stamp: SnapshotClock, candidate: String): Boolean {
        if (!current(owner)) return false
        if (stamp.remaining(processClock()) != null) return true
        if (gate.expireCandidate(owner, bookingId, "blocked:" + snapshotHash(candidate))) changed()
        return false
    }
    @Synchronized fun allowsLive(bookingId: Int): Boolean {
        val value = live[bookingId] ?: return false
        val permit = value.permit
        return timeCurrent(permit.owner, bookingId, value.stamp, permit.ticket.toString()) &&
            permit.input?.let { gate.canObserve(permit, permit.ticket, bookingId, it, permit.inputRide, permit.inputRoute) } == true
    }
    @Synchronized fun freshDetails(value: BookingDetailsDto): Boolean {
        val projection = details[value.bookingId] ?: return false
        return projection.details === value && projection.proof.verified() &&
            timeCurrent(projection.owner, value.bookingId, projection.stamp, projection.fingerprint)
    }
    @Synchronized fun currentAcceptedDetails(value: BookingDetailsDto): Boolean =
        details[value.bookingId]?.matchesCurrentDetails(value, ::freshDetails, ::proofCurrent) == true
    @Synchronized fun currentPendingPassengerDetails(value: BookingDetailsDto): Boolean =
        details[value.bookingId]?.matchesPendingPassengerDetails(value, gate, ::freshDetails) == true

    @Synchronized fun privateDetails(value: BookingDetailsDto?): Boolean {
        value ?: return false
        val projection = details[value.bookingId] ?: return false
        return freshDetails(value) && !coldPassport.privateCommandHeld(projection.owner, value.bookingId) &&
            gate.allowsPrivate(projection.owner, value.bookingId, projection.fingerprint)
    }
    @Synchronized fun privatePass(bookingId: Int): TripPass? {
        val value = details[bookingId] ?: return null
        return value.pass.takeIf { value.details.role == "passenger" && privateDetails(value.details) }
    }
    @Synchronized fun matchesPass(pass: TripPass): Boolean = details[pass.bookingId]?.let {
        it.details.role == "passenger" && privateDetails(it.details) && (pass === it.pass || privateTripFingerprint(it.details, pass) == it.fingerprint)
    } == true
    @Synchronized fun currentBoardingCode(bookingId: Int): String? {
        val current = details[bookingId] ?: return null
        if (current.details.role == "passenger") return privatePass(bookingId)?.boardingCode?.takeIf { current.details.status == "confirmed" }
        val code = driverCodes[bookingId] ?: return null
        return code.code.takeIf {
            current.details.role == "driver" && !current.driverCodeBlocked && code.projection === current &&
                code.proof.verified() && code.proof.owner == current.owner && privateDetails(current.details)
        }
    }
    @Synchronized fun projection(bookingId: Int): TripPrivateProjection? = details[bookingId]?.takeIf { freshDetails(it.details) }

    @Synchronized fun cachedPassengerPauseKinds(bookingId: Int): List<String> {
        val value = details[bookingId]?.takeIf { current(it.owner) && it.details.role == "passenger" }?.details
            ?: return emptyList()
        val proposalKind = value.meetingProposal?.takeIf { it.branchPaused }?.kind
        return (value.pausedMeetingPoints + listOfNotNull(proposalKind)).distinct()
    }

    @Synchronized fun forgetDetails(bookingId: Int) { details.remove(bookingId); driverCodes.remove(bookingId); changed() }
    suspend fun privateChanged(owner: SnapshotOwner, bookingId: Int, invalidateLiveReads: Boolean = false): SnapshotPersistence {
        val revocation = synchronized(this) {
            val ticket = gate.ticket()?.takeIf { current(owner) } ?: return SnapshotPersistence.STALE
            val revoked = gate.revokeCold(ticket, bookingId, invalidateLiveReads) ?: return SnapshotPersistence.STALE
            if (invalidateLiveReads) { warmFallbacks.remove(bookingId); forgetLive(owner, bookingId) } else forgetDetails(bookingId)
            revoked
        }
        val store = repo(owner) ?: return SnapshotPersistence.NOT_DURABLE
        return publish(durableAck = true) { store.revokeCold(revocation) }
    }
    suspend fun revokeColdDurably(owner: SnapshotOwner, bookingId: Int): SnapshotPersistence =
        coldPassport.revokeColdDurably(owner, bookingId)
    fun retryRemovedPassports(bookingIds: Set<Int>) = coldPassport.retryRemovedPassports(bookingIds)

    @Synchronized override fun denied(request: SnapshotReadTicket, status: Int) {
        gate.denied(request, status)
        revoked(request.ticket.owner, request.bookingId)
    }
    @Synchronized fun revoked(owner: SnapshotOwner, bookingId: Int) {
        if (current(owner)) { live.remove(bookingId); details.remove(bookingId); driverCodes.remove(bookingId); histories.remove(bookingId); terminals.remove(bookingId); warmFallbacks.remove(bookingId); changed() }
    }
    override suspend fun coldDenied(ticket: SnapshotTicket, bookingId: Int): SnapshotPersistence =
        privateChanged(ticket.owner, bookingId)
    @Synchronized fun forgetLive(owner: SnapshotOwner, bookingId: Int) {
        if (current(owner)) { live.remove(bookingId); driverCodes.remove(bookingId); if (details[bookingId]?.details?.status !in setOf("done", "cancelled")) details.remove(bookingId); changed() }
    }
    @Synchronized fun failedDetails(proof: SnapshotNetworkProof) =
        gate.withCurrentRejectedDetails(proof) { failedDetails(proof.request.ticket, proof.request.bookingId, false) }

    @Synchronized fun failedDetails(ticket: SnapshotTicket?, bookingId: Int, fallbackAllowed: Boolean) {
        ticket ?: return
        if (!current(ticket.owner)) return
        val value = details[bookingId]
        if (value != null && value.details.role == "driver" && value.owner == ticket.owner &&
            ticket.sequence >= value.proof.request.ticket.sequence && !value.driverCodeBlocked) {
            // Keep permitted warm fields/public fallback, but require another actual DETAILS
            // before any code GET can authorize this driver's code again.
            details[bookingId] = value.copy(driverCodeBlocked = true)
            driverCodes.remove(bookingId)
            changed()
        }
        failedRead(ticket, bookingId, fallbackAllowed)
    }
    @Synchronized fun failedRead(ticket: SnapshotTicket?, bookingId: Int, fallbackAllowed: Boolean) {
        ticket ?: return
        if (fallbackAllowed || !current(ticket.owner)) return
        val newest = maxOf(live[bookingId]?.permit?.ticket?.sequence ?: 0L,
            details[bookingId]?.proof?.request?.ticket?.sequence ?: 0L)
        if (ticket.sequence < newest) return
        gate.expireCandidate(ticket.owner, bookingId, "blocked:" + snapshotHash("invalid-read:${ticket.process}:${ticket.sequence}"))
        forgetLive(ticket.owner, bookingId)
        if (!fallbackAllowed) {
            val revocation = gate.revokeCold(ticket, bookingId)
            val store = repo(ticket.owner)
            if (revocation != null && store != null) {
                jobs.launch { publish(durableAck = true) { store.revokeCold(revocation) } }
            }
        }
    }
    @Synchronized private fun olderThanPublished(proof: SnapshotNetworkProof): Boolean = proof.request.ticket.sequence < maxOf(
        live[proof.request.bookingId]?.permit?.ticket?.sequence ?: 0L,
        details[proof.request.bookingId]?.proof?.request?.ticket?.sequence ?: 0L,
    )
    @Synchronized fun warmFallback(bookingId: Int): OfflineTripSnapshot? = warmFallbacks[bookingId]?.takeIf { current(it.owner) }
    @Synchronized fun dismissFallback(bookingId: Int) { warmFallbacks.remove(bookingId); changed() }
    suspend fun offerFallback(ticket: SnapshotTicket?, bookingId: Int) {
        ticket ?: return
        val saved = load(ticket.owner, bookingId) ?: return
        synchronized(this) {
            if (current(saved.owner) && ticket.sequence >= (live[bookingId]?.permit?.ticket?.sequence ?: 0L)) {
                warmFallbacks[bookingId] = saved; changed()
            }
        }
    }
    suspend fun acceptRole(proof: SnapshotNetworkProof, value: TripStateDto): Boolean {
        val id = proof.request.bookingId
        if (value.status in setOf("done", "cancelled")) {
            return acceptTerminalRead(proof, value.status, value.role, value.cancelledInTransit)
        }
        if (value.status == "pending") {
            val accepted = synchronized(this) { if (olderThanPublished(proof) || !proofCurrent(proof)) false else {
                gate.invalidate(proof.request.ticket, id); revoked(proof.owner, id); true
            } }
            if (accepted && value.role == "passenger") revokeColdDurably(proof.owner, id)
            return accepted && matchesReadEpoch(proof, proof.request.epoch + 1)
        }
        val state = snapshotState(value.role, value.status, value.driverPhase, value.boardingUndo)
        val permit = synchronized(this) {
            gate.acceptRead(proof, state)?.also { live[id] = Live(it, processClock()); warmFallbacks.remove(id); changed() }
        } ?: return false
        repo(proof.owner)?.let { store -> publish(durableAck = true) { store.observe(permit.ticket, id, state, permit = permit) } }
        if (state.role == "passenger" && state.status == "onboard") coldPassport.clearConsumedBoardingCode(proof.owner, id) {
            gate.canObserve(permit, permit.ticket, id, state)
        }
        return gate.canObserve(permit, permit.ticket, id, state)
    }
    suspend fun acceptDetails(proof: SnapshotNetworkProof, value: BookingDetailsDto): Boolean {
        if (!proof.verified() || !current(proof.owner) || proof.request.bookingId != value.bookingId) return false
        if (value.status in setOf("done", "cancelled")) {
            return acceptTerminalRead(proof, value.status, value.role, value.cancelledInTransit, value)
        }
        val state = snapshotState(value.role, value.status, null, value.boardingUndo)
        val route = SnapshotRoute(value.fromCity, value.toCity, value.departAt, value.pickupStop, value.dropoffStop, value.rideHasStops)
        val pass = tripPassFromDetails(value)
        var permit: SnapshotAuthorityPermit? = null
        synchronized(this) {
            if (value.status == "pending") {
                if (olderThanPublished(proof) || !proofCurrent(proof)) return false
                gate.invalidate(proof.request.ticket, value.bookingId); revoked(proof.owner, value.bookingId)
            }
            if (hasNewerDetails(proof.request)) return false
            permit = gate.acceptRead(proof, state, value.rideId, route.takeIf { it.valid }, value.contactUnlocked,
                privateTripFingerprint(value, pass).takeIf { value.contactUnlocked })
            // pending grants only current own-details UI; no live/private/cache permission.
            if (value.status != "pending" && permit == null) return false
            driverCodes.remove(value.bookingId)
            details[value.bookingId] = TripPrivateProjection(proof.owner, value, pass, proof, permit, processClock())
            warmFallbacks.remove(value.bookingId)
            permit?.let { live[value.bookingId] = Live(it, processClock()) }
            changed()
        }
        val accepted = permit
        if (accepted != null) repo(proof.owner)?.let { store -> publish(durableAck = true) {
            store.observe(accepted.ticket, value.bookingId, state, value.rideId, route.takeIf { it.valid }, permit = accepted)
        } }
        if (accepted != null && state.role == "passenger" && state.status == "onboard") {
            coldPassport.clearConsumedBoardingCode(proof.owner, value.bookingId) { freshDetails(value) }
        }
        if (value.status == "pending") revokeColdDurably(proof.owner, value.bookingId)
        return synchronized(this) { details[value.bookingId]?.details === value && freshDetails(value) }
    }
    suspend fun denyBlankCode(expected: TripPrivateProjection, proof: SnapshotNetworkProof): SnapshotPersistence {
        val id = expected.details.bookingId
        val revocation = synchronized(this) {
            val actual = details[id] ?: return@synchronized null
            val state = expected.permit?.state ?: return@synchronized null
            if (!proof.verified() || proof.owner != expected.owner || actual.owner != expected.owner ||
                !current(expected.owner) || proof.request.bookingId != id || proof.request.kind != SnapshotAuthorityKind.DETAILS ||
                actual.fingerprint != expected.fingerprint || actual.permit?.state != state || !privateDetails(actual.details)) {
                return@synchronized null
            }
            val accepted = gate.denyBlankCode(proof, expected.fingerprint, state) ?: return@synchronized null
            live.remove(id); details.remove(id); driverCodes.remove(id); warmFallbacks.remove(id)
            changed()
            accepted
        } ?: return SnapshotPersistence.STALE
        val store = repo(expected.owner) ?: return SnapshotPersistence.NOT_DURABLE
        return publish(durableAck = true) { store.revokeCold(revocation) }
    }

    @Synchronized fun attachCode(expected: TripPrivateProjection, code: String, proof: SnapshotNetworkProof): Boolean {
        if (code.isBlank() || details[expected.details.bookingId] !== expected || !privateDetails(expected.details)) return false
        if (!proof.verified() || proof.owner != expected.owner || proof.request.bookingId != expected.details.bookingId ||
            proof.request.kind != SnapshotAuthorityKind.DETAILS || !gate.current(proof.request.ticket) ||
            proof.request.epoch != expected.proof.request.epoch) return false
        if (expected.details.role == "driver") {
            if (expected.driverCodeBlocked || proof.request.ticket.sequence < expected.proof.request.ticket.sequence) return false
            val previous = driverCodes[expected.details.bookingId]
            if (previous != null && previous.projection === expected && previous.proof.request.ticket.sequence > proof.request.ticket.sequence) return false
            if (!gate.recordDriverCodeSuccess(proof)) return false
            driverCodes[expected.details.bookingId] = DriverBoardingCodeProjection(expected, code, proof)
            changed()
            return true
        }
        if (expected.details.role != "passenger") return false
        val pass = expected.pass.copy(boardingCode = code)
        val base = expected.permit ?: return false
        val permit = gate.acceptPassengerCode(proof, base, privateTripFingerprint(expected.details, pass)) ?: return false
        details[pass.bookingId] = expected.copy(pass = pass, permit = permit, codeProof = proof)
        if (permit.ticket.sequence >= (live[pass.bookingId]?.permit?.ticket?.sequence ?: 0L)) {
            live[pass.bookingId] = Live(permit, expected.stamp)
        }
        changed(); return true
    }
    suspend fun acknowledge(request: SnapshotMutationTicket?, role: String, result: BoardingResult) {
        acknowledgeState(request, snapshotState(role, result.status, null, result.undo))
    }
    suspend fun acknowledgePhase(request: SnapshotMutationTicket?, phase: String, status: String) {
        request ?: return
        val known = synchronized(this) { live[request.bookingId]?.permit?.state }
        val actualStatus = status.takeIf { it in setOf("confirmed", "onboard") } ?: known?.status.orEmpty()
        acknowledgeState(request, SnapshotState("driver", actualStatus, phase, known?.maxOnboard,
            known?.corrected, actualStatus == "confirmed" && known?.corrected != null))
    }
    private suspend fun acknowledgeState(request: SnapshotMutationTicket?, state: SnapshotState) {
        request ?: return
        if (state.status in setOf("done", "cancelled")) { terminal(request.ticket, request.bookingId, state.status, state.role); return }
        val probe = gate.beginMutation(request.bookingId) ?: return
        if (probe.ticket.owner != request.ticket.owner || probe.epoch != request.epoch) return
        val warm = allowsLive(request.bookingId)
        val known = synchronized(this) { live[request.bookingId]?.permit?.state }
        val nextEpoch = snapshotEpoch(state.onboardAt)
        val correction = snapshotEpoch(state.receiptSource)
        val knownEpoch = snapshotEpoch(known?.maxOnboard)
        if (known != null && known.merge(state) == null &&
            ((nextEpoch != null && knownEpoch != null && nextEpoch < knownEpoch) ||
                (correction != null && knownEpoch != null && correction < knownEpoch))) return
        val permit = synchronized(this) { gate.acknowledge(request, state) }
        if (permit == null) {
            // No delayed repository.block(oldTicket): it could invalidate a newer DETAILS while waiting.
            if (gate.beginMutation(request.bookingId)?.epoch == request.epoch + 1) {
                synchronized(this) {
                    if (!allowsLive(request.bookingId)) { live.remove(request.bookingId); details.remove(request.bookingId); driverCodes.remove(request.bookingId) }
                    writes.value = SnapshotPersistence.NOT_DURABLE; changed()
                }
                if (known?.role == "passenger") {
                    val revocation = gate.revokeCold(request.ticket, request.bookingId)
                    val store = repo(request.ticket.owner)
                    if (revocation != null && store != null) {
                        publish(durableAck = true) {
                            val persisted = store.revokeCold(revocation)
                            if (persisted == SnapshotPersistence.COMMITTED) SnapshotPersistence.NOT_DURABLE else persisted
                        }
                    }
                }
            }
            return
        }
        synchronized(this) {
            if (gate.canObserve(permit, permit.ticket, request.bookingId, state)) {
                details.remove(request.bookingId)
                driverCodes.remove(request.bookingId)
                if (warm) live[request.bookingId] = Live(permit, processClock()) else live.remove(request.bookingId)
                changed()
            }
        }
        repo(request.ticket.owner)?.let { store -> publish(durableAck = true) {
            store.observe(permit.ticket, request.bookingId, state, acknowledgement = true, permit = permit)
        } }
    }
    suspend fun acceptHistory(proof: SnapshotNetworkProof, value: TripReceiptDto): Boolean {
        val permit = synchronized(this) {
            gate.acceptHistory(proof, receiptFingerprint(value))?.also {
                live.remove(value.bookingId); details.remove(value.bookingId); driverCodes.remove(value.bookingId); warmFallbacks.remove(value.bookingId)
                histories[value.bookingId] = value to it.owner
                terminals[value.bookingId] = SnapshotTerminal(it.owner, value.role, "done", false, processClock(), it.ticket.sequence); changed()
            }
        } ?: return false
        repo(permit.owner)?.let { store -> publish(durableAck = true) { store.close(permit.ticket, value.bookingId) } }
        return true
    }
    @Synchronized fun allowsHistory(value: TripReceiptDto): Boolean = histories[value.bookingId]?.let {
        it.first === value && gate.allowsHistory(it.second, value.bookingId, receiptFingerprint(value))
    } == true
    private fun proofCurrent(proof: SnapshotNetworkProof): Boolean = matchesReadEpoch(proof, proof.request.epoch)

    private fun matchesReadEpoch(proof: SnapshotNetworkProof, epoch: Long): Boolean =
        proof.verified() && current(proof.owner) && gate.current(proof.request.ticket) &&
            gate.beginRead(proof.request.bookingId, proof.request.kind)?.takeIf { it.ticket.owner == proof.owner }?.epoch == epoch

    private fun hasNewerDetails(request: SnapshotReadTicket): Boolean =
        (details[request.bookingId]?.proof?.request?.ticket?.sequence ?: 0L) > request.ticket.sequence

    private suspend fun acceptTerminalRead(
        proof: SnapshotNetworkProof, status: String, role: String, inTransit: Boolean,
        terminalDetails: BookingDetailsDto? = null,
    ): Boolean {
        val request = proof.request
        val id = request.bookingId
        val epoch = synchronized(this) {
            if (!proofCurrent(proof) || (terminalDetails != null && hasNewerDetails(request))) return false
            if (!recordTerminal(request.ticket, id, status, role, inTransit)) return false
            // Our first terminal read can advance the epoch itself. A later denial still supersedes it.
            gate.beginRead(id, request.kind)?.epoch ?: return false
        }
        closeWithPersistence(request.ticket, id, false)
        return synchronized(this) {
            if (!matchesReadEpoch(proof, epoch)) return false
            terminalDetails?.let {
                if (hasNewerDetails(request)) return false
                details[id] = TripPrivateProjection(proof.owner, it, tripPassFromDetails(it), proof, null, processClock())
                changed()
            }
            true
        }
    }
    @Synchronized fun terminal(bookingId: Int): SnapshotTerminal? = terminals[bookingId]?.takeIf {
        timeCurrent(it.owner, bookingId, it.stamp, "terminal:$bookingId:${it.stamp}")
    }
    suspend fun terminal(ticket: SnapshotTicket?, bookingId: Int, status: String, role: String? = null, inTransit: Boolean = false) {
        terminalWithPersistence(ticket, bookingId, status, role, inTransit)
    }
    suspend fun terminalWithPersistence(ticket: SnapshotTicket?, bookingId: Int, status: String, role: String?, inTransit: Boolean = false): SnapshotPersistence {
        ticket ?: return SnapshotPersistence.STALE
        if (!synchronized(this) { recordTerminal(ticket, bookingId, status, role, inTransit) }) return SnapshotPersistence.STALE
        return closeWithPersistence(ticket, bookingId, false)
    }

    /** Caller holds the same monitor as the header-time access denial. */
    private fun recordTerminal(ticket: SnapshotTicket, bookingId: Int, status: String, role: String?, inTransit: Boolean): Boolean {
        if (!gate.current(ticket) || status !in setOf("done", "cancelled")) return false
        val actualRole = role ?: live[bookingId]?.permit?.state?.role
        if (!gate.close(ticket, bookingId)) return false
        if (current(ticket.owner) && actualRole in setOf("driver", "passenger")) {
            terminals[bookingId] = SnapshotTerminal(
                ticket.owner, requireNotNull(actualRole), status, inTransit, processClock(), ticket.sequence,
                gate.beginRead(bookingId, SnapshotAuthorityKind.ROLE)?.epoch,
            )
            changed()
        }
        return true
    }
    /** The passenger list can close a known terminal booking. It cannot grant trip authority. */
    suspend fun closeListedTerminalBookings(ticket: SnapshotTicket?, bookingIds: Set<Int>) {
        if (ticket == null || bookingIds.isEmpty()) return
        val memoryIds = synchronized(this) {
            if (!gate.current(ticket) || !current(ticket.owner)) return
            val known = bookingIds.filter { it in live || it in details || it in warmFallbacks || it in driverCodes }
            bookingIds.forEach { gate.close(ticket, it) }
            changed()
            known
        }
        withContext(NonCancellable + Dispatchers.IO) {
            val storedIds = diskAccess.withLock {
                val store = repo(ticket.owner) ?: return@withLock emptySet()
                store.storedBookings(ticket, bookingIds) ?: bookingIds
            }
            for (id in storedIds + memoryIds) closeBookingWithPersistence(ticket, id)
        }
    }

    override suspend fun persistDenial(ticket: SnapshotTicket?, bookingId: Int) {
        ticket ?: return
        if (closeWithPersistence(ticket, bookingId, false, revokeStoredPass = true) != SnapshotPersistence.NOT_DURABLE) return
        // If both closure writes fail, retain the independent cold barrier without reopening live authority.
        val revocation = gate.revokeCold(ticket, bookingId) ?: return
        val store = repo(ticket.owner) ?: return
        publish(durableAck = true) { store.revokeCold(revocation) }
    }
    suspend fun close(ticket: SnapshotTicket?, bookingId: Int) { close(ticket, bookingId, false) }
    suspend fun closeBookingWithPersistence(ticket: SnapshotTicket?, bookingId: Int): SnapshotPersistence =
        closeWithPersistence(ticket, bookingId, false)
    suspend fun close(ticket: SnapshotTicket?, id: Int, ride: Boolean) { closeWithPersistence(ticket, id, ride) }
    private suspend fun closeWithPersistence(
        ticket: SnapshotTicket?, id: Int, ride: Boolean, revokeStoredPass: Boolean = false,
    ): SnapshotPersistence {
        ticket ?: return SnapshotPersistence.STALE
        synchronized(this) {
            if (!current(ticket.owner) || !gate.close(ticket, id, ride)) return SnapshotPersistence.STALE
            if (ride) {
                driverCodes.entries.removeAll { it.value.projection.owner == ticket.owner && it.value.projection.details.rideId == id }
                details.filterValues { it.owner == ticket.owner && it.details.rideId == id }.keys.toList().forEach { details.remove(it) }
                warmFallbacks.entries.removeAll { it.value.owner == ticket.owner && it.value.rideId == id }
                live.entries.removeAll { it.value.permit.owner == ticket.owner && !allowsLive(it.key) }
            } else { live.remove(id); driverCodes.remove(id); warmFallbacks.remove(id); if (details[id]?.details?.status !in setOf("done", "cancelled")) details.remove(id) }
            changed()
        }
        val store = repo(ticket.owner)
        val noStore = when {
            !current(ticket.owner) || resetPending -> SnapshotPersistence.STALE
            durable -> SnapshotPersistence.NOT_DURABLE
            else -> SnapshotPersistence.UNCHANGED
        }
        if (store == null && !revokeStoredPass) return noStore
        return publish(durableAck = true) {
            val saved = store?.close(ticket, id, ride) ?: noStore
            if (revokeStoredPass && saved != SnapshotPersistence.STALE) {
                ApiClient.runIfCurrentSession(ticket.owner.generation) {
                    if (cacheEnabled(ticket.owner) && gate.current(ticket)) TripPassStore.revokeStoredCopy(id)
                }
            }
            saved
        }
    }
    /** Explicit logout/auth-reset only. No encrypted preferences/key is opened or inspected. */
    fun logoutCleanup() {
        val context = app ?: return
        val epoch = synchronized(this) {
            active.get()?.let { gate.retire(it); retiredNamespaces += it.namespace }
            live.clear(); details.clear(); driverCodes.clear(); histories.clear(); terminals.clear(); warmFallbacks.clear()
            active.set(null); owners.value = null; durable = false
            resetPending = true; storageEpoch++; changed()
            storageEpoch
        }
        jobs.launch {
            diskAccess.withLock {
                if (epoch != storageEpoch) return@withLock
                writes.value = SnapshotLogoutCleanup(context).run()
                repository = null
                if (epoch == storageEpoch) resetPending = writes.value != SnapshotPersistence.COMMITTED
                changed()
            }
        }
    }
    fun ensureResetCommitted(): Boolean {
        if (resetPending) return false
        val context = app ?: return true
        val cleanup = SnapshotLogoutCleanup(context)
        return when (cleanup.pending()) {
            false -> true
            true -> {
                val result = cleanup.run(); writes.value = result
                result == SnapshotPersistence.COMMITTED
            }
            null -> false
        }
    }
    internal fun resetForTest() {
        jobs.coroutineContext.cancelChildren()
        synchronized(this) {
            active.set(null); gate = SnapshotAuthorityGate(active); durable = false; repository = null; app = null
            resetPending = false; storageEpoch++
            transientIdentity = null; transientScope = null; suppliedClock = null; retiredNamespaces.clear()
            live.clear(); details.clear(); driverCodes.clear(); histories.clear(); terminals.clear(); warmFallbacks.clear(); owners.value = null; writes.value = SnapshotPersistence.UNCHANGED; changed()
        }
    }
    internal fun installForTest(disk: SnapshotDisk, clock: () -> SnapshotClock?) {
        resetForTest(); suppliedClock = clock
        repository = OfflineTripSnapshotRepository(disk, active, { this.clock() }, gate, ::changed)
    }
}
