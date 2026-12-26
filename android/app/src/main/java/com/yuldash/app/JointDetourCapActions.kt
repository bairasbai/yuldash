package com.yuldash.app

import com.yuldash.app.data.ApiException
import com.yuldash.app.data.FixedDetourContributionRead
import com.yuldash.app.data.JointCapAction
import com.yuldash.app.data.JointCapActor
import com.yuldash.app.data.JointCapCommand
import com.yuldash.app.data.JointCapPending
import com.yuldash.app.data.JointDetourCapApi
import com.yuldash.app.data.JointDetourCapPendingStore
import com.yuldash.app.data.JointDetourCapScope
import com.yuldash.app.data.JointDetourCapState
import com.yuldash.app.data.MeetingPointApi
import java.time.Instant
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

internal sealed interface JointCapView {
    data object Unavailable : JointCapView
    data object LoadFailed : JointCapView
    data object Saved : JointCapView
    data class Current(
        val scope: JointDetourCapScope,
        val state: JointDetourCapState,
        val retry: JointCapPending? = null,
    ) : JointCapView
}

internal fun JointCapView.Current.permits(command: JointCapCommand, now: Instant): Boolean {
    if (command.scope != scope) return false
    return when (command.action) {
        JointCapAction.Quote -> state == JointDetourCapState.Available
        JointCapAction.Accept, JointCapAction.Confirm -> {
            val offer = (state as? JointDetourCapState.Offered)?.offer ?: return false
            !offer.branchPaused && offer.consent == command.consent && offer.expiresAt.isAfter(now) &&
                offer.passengerConfirmed == (command.action == JointCapAction.Confirm)
        }
    }
}

/** The client always reads before writing, and recovery never issues a POST on its own. */
internal class JointDetourCapActions(
    private val bookingId: Int,
    private val owner: Long,
    private val actor: JointCapActor,
) {
    private val store = JointDetourCapPendingStore(owner, bookingId, actor)
    private val flight = owner to bookingId

    private suspend fun current(onContributions: (FixedDetourContributionRead) -> Unit = {}): JointCapView {
        val summary = MeetingPointApi.detour(bookingId, owner)
        val failure = summary.exceptionOrNull()
        if (failure is ApiException && failure.status in setOf(401, 403, 404)) {
            onContributions(FixedDetourContributionRead())
            if (failure.status == 404) return JointCapView.Unavailable
        }
        val detour = summary.getOrThrow()
        onContributions(detour.fixedContributions)
        val scope = detour.jointCapScope ?: return JointCapView.Unavailable
        val result = JointDetourCapApi.read(bookingId, owner, scope)
        val state = result.getOrElse {
            if (it is CancellationException) throw it
            return JointCapView.LoadFailed
        }
        return if (state == JointDetourCapState.Unavailable) JointCapView.Unavailable else JointCapView.Current(scope, state)
    }

    suspend fun read(onContributions: (FixedDetourContributionRead) -> Unit = {}): JointCapView {
        if (!inFlight.add(flight)) return JointCapView.LoadFailed
        try {
            return readPending(onContributions)
        } finally {
            inFlight.remove(flight)
        }
    }

    private suspend fun readPending(onContributions: (FixedDetourContributionRead) -> Unit = {}): JointCapView {
        val pending = withContext(Dispatchers.IO) { store.read() }
        if (pending == null) return current(onContributions)
        return try {
            recover(pending, onContributions)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            JointCapView.LoadFailed
        }
    }

    private suspend fun exactReceipt(pending: JointCapPending): Boolean {
        val command = pending.command
        val consent = command.consent ?: return false
        return JointDetourCapApi.receipt(bookingId, owner, command.scope, consent).getOrThrow() != null
    }

    private suspend fun recover(
        pending: JointCapPending,
        onContributions: (FixedDetourContributionRead) -> Unit = {},
    ): JointCapView {
        if (exactReceipt(pending)) {
            clear(pending)
            return JointCapView.Saved
        }
        val latest = current(onContributions)
        if (latest == JointCapView.LoadFailed) return latest
        if (latest is JointCapView.Current && latest.permits(pending.command, Instant.now())) {
            return latest.copy(retry = pending)
        }
        // The first receipt read could finish immediately before a concurrent confirmation.
        val recorded = exactReceipt(pending)
        clear(pending)
        return if (recorded) JointCapView.Saved else latest
    }

    suspend fun send(command: JointCapCommand, retry: JointCapPending?, canWrite: () -> Boolean): JointCapView {
        if (command.action.actor != actor || !canWrite()) return JointCapView.Unavailable
        if (!inFlight.add(flight)) return JointCapView.LoadFailed
        try {
            val pending = withContext(Dispatchers.IO) { store.read() }
            if (retry != pending || retry?.command?.let { it != command } == true) {
                return if (pending == null) current() else recover(pending)
            }
            val latest = if (pending == null) current() else recover(pending)
            if (latest !is JointCapView.Current || latest.retry != retry || !latest.permits(command, Instant.now()) ||
                !canWrite()
            ) return latest
            val attempt = pending ?: JointCapPending(command, Instant.now())
            if (pending == null && !withContext(Dispatchers.IO) { store.keep(attempt) }) return readPending()
            if (!canWrite()) return JointCapView.Unavailable
            if (!latest.permits(command, Instant.now())) return recover(attempt)
            val result: Result<JointDetourCapState> = when (command.action) {
                JointCapAction.Quote -> JointDetourCapApi.quote(bookingId, owner, command.scope)
                    .map { JointDetourCapState.Offered(it) }
                JointCapAction.Accept -> JointDetourCapApi.accept(bookingId, owner, command.scope, checkNotNull(command.consent))
                    .map { JointDetourCapState.Offered(it) }
                JointCapAction.Confirm -> JointDetourCapApi.confirm(bookingId, owner, command.scope, checkNotNull(command.consent))
                    .map { JointDetourCapState.Confirmed(it) }
            }
            val failure = result.exceptionOrNull()
            if (failure is CancellationException) throw failure
            val observed = result.getOrNull()
            if (observed == null) return recover(attempt)
            clear(attempt)
            return JointCapView.Current(command.scope, observed)
        } finally {
            inFlight.remove(flight)
        }
    }

    private suspend fun clear(pending: JointCapPending) = withContext(Dispatchers.IO) { store.clear(pending) }

    private companion object {
        val inFlight = ConcurrentHashMap.newKeySet<Pair<Long, Int>>()
    }
}
