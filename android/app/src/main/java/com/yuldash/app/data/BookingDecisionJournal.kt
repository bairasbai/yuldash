package com.yuldash.app.data

import java.util.UUID
import org.json.JSONArray
import org.json.JSONObject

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
                row.opt("reason") as? String, if (row.has("junction_side")) row.get("junction_side") as String else null,
                if (row.has("meeting_version")) (row.get("meeting_version") as Int).also { require(it >= 0) } else null,
                ChildRestraintConfirmation.fromJournal(row)).also {
                require(it.bookingId > 0 && it.createdAt >= 0 && it.key.matches(keyPattern) && it.hash.matches(hashPattern))
                require(if (it.action.needsTerms) it.termsKey?.matches(hashPattern) == true else it.termsKey == null)
                require(if (it.action == BookingDecisionAction.PassengerCancel) it.reason in passengerReasons else it.reason == null)
                require(it.junctionSide == null ||
                    (it.action == BookingDecisionAction.PassengerShortfallJunction && it.junctionSide in detourKinds))
                val restraintRefusal = it.action == BookingDecisionAction.ChildRestraintRefusal ||
                    it.reason == PROMISED_RESTRAINT_REFUSAL_REASON
                require(restraintRefusal == (it.restraintMeetingVersion != null))
                require((it.action == BookingDecisionAction.ConfirmChildRestraint) == (it.childRestraint != null))
            }
        }.also { require(it.map(BookingDecision::bookingId).distinct().size == it.size) }
    }

    fun reserve(
        account: String, bookingId: Int, action: BookingDecisionAction, hash: String,
        previousKey: String?, termsKey: String?, reason: String? = null, junctionSide: String? = null,
        restraintMeetingVersion: Int? = null, childRestraint: ChildRestraintConfirmation? = null,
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
            hash, clock(), CommandIntent.State.Unknown, termsKey, reason, junctionSide, restraintMeetingVersion, childRestraint)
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
                .put("terms_key", it.termsKey).put("reason", it.reason).put("junction_side", it.junctionSide)
                .put("meeting_version", it.restraintMeetingVersion)
                .put("restraint_version", it.childRestraint?.version).put("restraint_assisted", it.childRestraint?.assisted))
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
