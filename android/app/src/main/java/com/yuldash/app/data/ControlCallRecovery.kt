package com.yuldash.app.data

import android.content.Context
import android.util.AtomicFile
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.io.FileNotFoundException
import java.security.MessageDigest

internal data class ControlCallRead(val role: String, val status: String, val epoch: Int?, val terms: NoShowTerms) {
    val confirmedDriver get() = role == "driver" && status == "confirmed"
    val driverReviewAfterBoarding get() = role == "driver" && status == "onboard" && terms.controlCall?.reviewPending == true
}
internal data class ControlCallReview(val pending: Boolean, val continued: Boolean)
internal data class ControlCallAttempt(val epoch: Int, val continued: Boolean = false, val resolved: Boolean = false)

internal data class ControlCallRecoveryResult(
    val terms: NoShowTerms? = null,
    val problem: ControlCallProblem? = null,
    val resolved: Boolean = false,
)

internal enum class ControlCallProblem { Storage, Connection, Changed }

/** This journal is local to the device and contains only scoped booking metadata. */
internal class ControlCallRecovery(
    private val context: Context,
    private val bookingId: Int,
    private val owner: Long,
    val server: String,
    accountId: Int,
) {
    private val journalName = MessageDigest.getInstance("SHA-256").digest(
        JSONObject().put("server", server).put("account", accountId).put("booking", bookingId)
            .toString().toByteArray(Charsets.UTF_8),
    ).joinToString("") { "%02x".format(it) }
    private val journal get() = AtomicFile(File(context.noBackupFilesDir, "control-call-$journalName.json"))

    private fun current(isCurrent: () -> Boolean) =
        ApiClient.isCurrentSession(owner) && ApiClient.apiBase() == server && isCurrent()

    suspend fun attempt(): Result<ControlCallAttempt?> = withContext(Dispatchers.IO) {
        synchronized(diskLock) { runCatching { read() } }
    }

    suspend fun confirm(epoch: Int, isCurrent: () -> Boolean): ControlCallRecoveryResult = request(isCurrent) {
        // An existing attempt (including one from another screen) must go through a read first.
        if (attempt().getOrElse { return@request storageFailure() } != null) {
            return@request refresh(null, false, isCurrent)
        }
        if (!change(ControlCallAttempt(epoch))) return@request storageFailure()
        if (!current(isCurrent)) return@request ControlCallRecoveryResult()
        val result = BoardingApi.confirmControlCall(bookingId, epoch, owner)
        if (!current(isCurrent)) return@request ControlCallRecoveryResult()
        result.getOrNull()?.let { return@request finish(it) }
        refresh(null, false, isCurrent)
    }

    suspend fun reconcile(hint: ControlCallTerms?, continueTrip: Boolean, isCurrent: () -> Boolean): ControlCallRecoveryResult =
        request(isCurrent) { refresh(hint, continueTrip, isCurrent) }

    private suspend fun refresh(
        hint: ControlCallTerms?,
        continueTrip: Boolean,
        isCurrent: () -> Boolean,
    ): ControlCallRecoveryResult {
        val local = attempt().getOrElse { return storageFailure() }
        val epoch = local?.epoch ?: hint?.takeIf { it.reviewPending }?.epoch
            ?: return ControlCallRecoveryResult()
        if (!current(isCurrent)) return ControlCallRecoveryResult()
        if (continueTrip && local?.resolved != true && !change(ControlCallAttempt(epoch, continued = true))) return storageFailure()
        val read = BoardingApi.readControlCall(bookingId, owner).getOrElse { failure ->
            if (current(isCurrent) && failure is ApiException && failure.status in setOf(403, 404, 410)) {
                return finish(null, resolved = true, problem = ControlCallProblem.Changed)
            }
            return ControlCallRecoveryResult(problem = ControlCallProblem.Connection)
        }
        if (!current(isCurrent)) return ControlCallRecoveryResult()
        val continued = local?.resolved != true && (continueTrip || local?.continued == true)
        val afterBoarding = continued && read.driverReviewAfterBoarding
        if (!read.confirmedDriver && !afterBoarding) return finish(null, resolved = true, problem = ControlCallProblem.Changed)
        if (read.epoch != null && read.epoch != epoch) {
            return finish(read.terms.takeUnless { afterBoarding }, problem = ControlCallProblem.Changed)
        }
        val serverCall = read.terms.controlCall ?: return ControlCallRecoveryResult(problem = ControlCallProblem.Connection)
        if (read.epoch == null) return ControlCallRecoveryResult(problem = ControlCallProblem.Connection)
        val call = if (afterBoarding) serverCall.copy(started = false, opensAt = null, eligibleAtElapsedMs = null) else serverCall
        val terms = if (afterBoarding) NoShowTerms(noShowAt = null, controlCall = call) else read.terms
        if (!continued && call.started && !call.reviewPending && call.eligibleAtElapsedMs != null) return finish(terms)
        if (local?.resolved == true) return ControlCallRecoveryResult(terms, resolved = true)
        if (call.reviewPending && (!continued || call.reviewContinued)) return ControlCallRecoveryResult(terms)
        val review = BoardingApi.reconcileControlCall(bookingId, epoch, continued, owner).getOrElse {
            return ControlCallRecoveryResult(problem = ControlCallProblem.Connection)
        }
        if (!current(isCurrent)) return ControlCallRecoveryResult()
        if (!review.pending) {
            val latest = BoardingApi.readControlCall(bookingId, owner).getOrElse {
                return ControlCallRecoveryResult(problem = ControlCallProblem.Connection)
            }
            if (!current(isCurrent)) return ControlCallRecoveryResult()
            if (!latest.confirmedDriver) return finish(null, resolved = true, problem = ControlCallProblem.Changed)
            if (latest.epoch != null && latest.epoch != epoch) return finish(latest.terms, problem = ControlCallProblem.Changed)
            val accepted = latest.terms.controlCall?.let {
                it.epoch == epoch && it.started && !it.reviewPending && it.eligibleAtElapsedMs != null
            } == true
            if (accepted) return finish(latest.terms)
            val saved = change(ControlCallAttempt(epoch, resolved = true))
            return ControlCallRecoveryResult(latest.terms, if (saved) null else ControlCallProblem.Storage, resolved = saved)
        }
        return ControlCallRecoveryResult(terms.copy(controlCall = call.copy(
            reviewPending = true, reviewContinued = review.continued,
        )))
    }

    private suspend fun finish(
        terms: NoShowTerms?,
        resolved: Boolean = false,
        problem: ControlCallProblem? = null,
    ): ControlCallRecoveryResult =
        ControlCallRecoveryResult(terms, if (change(null)) problem else ControlCallProblem.Storage, resolved)

    private fun storageFailure() = ControlCallRecoveryResult(problem = ControlCallProblem.Storage)

    private suspend fun request(
        isCurrent: () -> Boolean,
        action: suspend () -> ControlCallRecoveryResult,
    ): ControlCallRecoveryResult {
        if (!current(isCurrent)) return ControlCallRecoveryResult()
        val claimed = synchronized(activeRequests) { activeRequests.add(journalName) }
        if (!claimed) return ControlCallRecoveryResult()
        try {
            return action()
        } finally {
            synchronized(activeRequests) { activeRequests.remove(journalName) }
        }
    }

    private suspend fun change(next: ControlCallAttempt?): Boolean = withContext(Dispatchers.IO) {
        synchronized(diskLock) {
            runCatching {
                if (next != read()) write(next)
            }.isSuccess
        }
    }

    private fun read(): ControlCallAttempt? {
        val file = journal
        val raw = try {
            file.readFully().toString(Charsets.UTF_8)
        } catch (failure: FileNotFoundException) {
            if (file.baseFile.exists()) throw failure
            return null
        }
        if (raw.isEmpty()) return null
        val json = JSONObject(raw)
        return ControlCallAttempt(json.getInt("epoch").also { require(it >= 0) },
            json.get("continued") as Boolean, json.get("resolved") as Boolean)
    }

    private fun write(attempt: ControlCallAttempt?) {
        val file = journal
        val bytes = attempt?.let {
            JSONObject().put("epoch", it.epoch).put("continued", it.continued).put("resolved", it.resolved).toString()
        }.orEmpty().toByteArray(Charsets.UTF_8)
        // Confirm both the data sync and the final atomic replacement before allowing a write on the wire.
        val stream = file.startWrite()
        try {
            stream.write(bytes)
            stream.fd.sync()
            file.finishWrite(stream)
        } catch (failure: Exception) {
            file.failWrite(stream)
            throw failure
        }
        check(file.readFully().contentEquals(bytes))
    }

    companion object {
        private val diskLock = Any()
        private val activeRequests = mutableSetOf<String>()
    }
}
