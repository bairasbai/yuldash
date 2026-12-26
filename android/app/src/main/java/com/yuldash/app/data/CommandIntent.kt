package com.yuldash.app.data

import java.security.MessageDigest
import java.util.UUID
import org.json.JSONArray
import org.json.JSONObject

/** Only recovery metadata reaches disk. The caller serializes operations with the session lock. */
internal class CommandIntent(
    private val read: (String) -> String?,
    private val write: (String, String?) -> Boolean,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private val failedAccounts = mutableSetOf<String>()
    companion object {
        const val PREF_KEY = "rideshare_command_intents"
        fun prefKey(account: String) = "$PREF_KEY:$account"
        private const val MAX_SLOTS = 64
        private const val RETRY_MS = 24 * 60 * 60 * 1000L

        fun canRetry(slot: Slot, now: Long = System.currentTimeMillis()) = now - slot.createdAt in 0L until RETRY_MS

        fun accountPrefix(base: String, userId: Int) = digest("$base\n$userId") + ":"
        fun account(base: String, userId: Int, createdAt: String) = accountPrefix(base, userId) + digest(createdAt)
        private fun digest(value: String) = MessageDigest.getInstance("SHA-256")
            .digest(value.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
    }

    enum class State { Unknown, Applied, Rejected, Closed }
    enum class Problem { Storage, Full, Unknown, Changed, Expired, Superseded, Gone, Closed, Rejected }
    data class BookingTerms(
        val version: Long?,
        val forAnother: Boolean = false,
        val boardingAssistance: Boolean = false,
        val hasComposition: Boolean = false,
        val publicCompositionWire: String? = null,
        val expectedMode: String? = null,
        val expectedCodriverVersion: Long? = null,
        val baggageSurcharge: Boolean = false,
        val childRestraintMode: BookingChildRestraintMode? = null,
        val roadwayPin: Boolean = false,
        val publicRoadwayWire: String? = null,
    )
    data class DetourOwnerTerms(val outcome: DetourOwnerOutcome, val replyVersion: Int)
    data class Slot(
        val rideId: Int, val key: String, val hash: String, val createdAt: Long, val state: State,
        val bookingTerms: BookingTerms? = null,
        val detourOwnerTerms: DetourOwnerTerms? = null,
        val detourCoverTermsKey: String? = null,
    )
    class Failure(val problem: Problem, val slot: Slot? = null, val rejectionCode: String? = null,
                  val existingBooking: BookingCreatedDto? = null) :
        IllegalStateException(problem.name)

    fun list(account: String): List<Slot> = storage {
        check(account !in failedAccounts)
        read(account)?.let { rows(JSONArray(it)) }.orEmpty()
    }

    fun prepare(
        account: String, rideId: Int, hash: String, previousKey: String?, retry: Boolean,
        bookingTerms: BookingTerms? = null,
        detourOwnerTerms: DetourOwnerTerms? = null,
        detourCoverTermsKey: String? = null,
    ): Slot {
        val rows = list(account).toMutableList()
        val prior = rows.firstOrNull { it.rideId == rideId }
        if (retry) {
            if (prior == null || prior.key != previousKey || prior.state != State.Unknown) {
                throw Failure(Problem.Superseded, prior)
            }
            if (prior.hash != hash || (prior.bookingTerms?.forAnother == true) != (bookingTerms?.forAnother == true) ||
                (prior.bookingTerms?.boardingAssistance == true) != (bookingTerms?.boardingAssistance == true) ||
                (prior.bookingTerms?.hasComposition == true) != (bookingTerms?.hasComposition == true) ||
                prior.bookingTerms?.childRestraintMode != bookingTerms?.childRestraintMode ||
                (prior.bookingTerms?.roadwayPin == true) != (bookingTerms?.roadwayPin == true) ||
                prior.detourOwnerTerms != detourOwnerTerms || prior.detourCoverTermsKey != detourCoverTermsKey) {
                throw Failure(Problem.Changed, prior)
            }
            if (!canRetry(prior, clock())) throw Failure(Problem.Expired, prior)
            return prior
        }
        if (prior != null && (prior.state == State.Unknown || prior.key != previousKey)) {
            throw Failure(Problem.Unknown, prior)
        }
        if (prior != null) rows.remove(prior)
        if (rows.size >= MAX_SLOTS) {
            val terminal = rows.indexOfFirst { it.state != State.Unknown }
            if (terminal < 0) throw Failure(Problem.Full)
            rows.removeAt(terminal)
        }
        require(detourOwnerTerms == null || (bookingTerms == null && detourOwnerTerms.replyVersion > 0))
        require(detourCoverTermsKey == null ||
            (bookingTerms == null && detourOwnerTerms == null && isShortfallCoverKey(detourCoverTermsKey)))
        val slot = Slot(rideId, CommandFingerprint.KEY_PREFIX + UUID.randomUUID(), hash, clock(), State.Unknown,
            bookingTerms, detourOwnerTerms, detourCoverTermsKey)
        rows.add(slot)
        save(account, rows)
        return slot
    }

    fun settle(account: String, slot: Slot, state: State): Boolean {
        require(state != State.Unknown)
        val rows = list(account).toMutableList()
        val index = rows.indexOfFirst { it.rideId == slot.rideId && it.key == slot.key }
        if (index < 0) return false
        val current = rows[index]
        if (current.state != State.Unknown) return current.state == state
        rows[index] = current.copy(state = state,
            bookingTerms = current.bookingTerms?.copy(publicCompositionWire = null, publicRoadwayWire = null))
        save(account, rows)
        return true
    }

    fun purge(account: String) {
        persist(account, null)
        failedAccounts.remove(account)
    }

    private fun rows(rows: JSONArray): List<Slot> {
        require(rows.length() <= MAX_SLOTS)
        return (0 until rows.length()).map { index ->
            val item = rows.getJSONObject(index)
            val terms = if (item.has("terms_version")) {
                BookingTerms(if (item.isNull("terms_version")) null else item.getLong("terms_version"),
                    item.optBoolean("for_another"), item.optBoolean("boarding_assistance"),
                    item.opt("has_composition") == true, item.opt("public_composition_wire") as? String,
                    expectedMode = item.opt("expected_booking_mode") as? String,
                    expectedCodriverVersion = item.readExpectedCodriverVersion(),
                    baggageSurcharge = item.opt("baggage_surcharge") == true,
                    childRestraintMode = if (item.has("child_restraint_mode")) {
                        checkNotNull(BookingChildRestraintMode.fromWire(item.opt("child_restraint_mode")))
                    } else null,
                    roadwayPin = item.opt("roadway_pin") == true,
                    publicRoadwayWire = item.opt("public_roadway_wire") as? String)
            } else null
            val detourOwnerTerms = if (item.has("detour_owner_outcome") || item.has("detour_owner_reply_version")) {
                val outcome = DetourOwnerOutcome.entries.single { it.wire == item.get("detour_owner_outcome") }
                val version = item.get("detour_owner_reply_version") as Int
                require(terms == null && version > 0)
                DetourOwnerTerms(outcome, version)
            } else null
            val detourCoverTermsKey = if (item.has("detour_cover_terms_key")) {
                (item.get("detour_cover_terms_key") as String).also {
                    require(terms == null && detourOwnerTerms == null && isShortfallCoverKey(it))
                }
            } else null
            Slot(item.getInt("ride_id"), item.getString("key"), item.getString("hash"), item.getLong("created"),
                State.valueOf(item.getString("state")), terms, detourOwnerTerms, detourCoverTermsKey).also {
                require(it.rideId > 0 && it.key.matches(Regex("cmd1_[a-f0-9-]{36}")) &&
                    it.hash.matches(Regex("[a-f0-9]{64}")) && it.createdAt >= 0L)
            }
        }.also { require(it.map(Slot::rideId).distinct().size == it.size) }
    }

    private fun save(account: String, rows: List<Slot>) {
        val array = JSONArray()
        for (slot in rows) {
            val item = JSONObject().put("ride_id", slot.rideId).put("key", slot.key).put("hash", slot.hash)
                .put("created", slot.createdAt).put("state", slot.state.name)
            slot.bookingTerms?.let {
                item.put("terms_version", it.version ?: JSONObject.NULL)
                if (it.forAnother) item.put("for_another", true)
                if (it.boardingAssistance) item.put("boarding_assistance", true)
                if (it.hasComposition) item.put("has_composition", true)
                if (it.baggageSurcharge) item.put("baggage_surcharge", true)
                it.childRestraintMode?.let { mode -> item.put("child_restraint_mode", mode.wire) }
                it.publicCompositionWire?.let { wire -> item.put("public_composition_wire", wire) }
                if (it.roadwayPin) item.put("roadway_pin", true)
                it.publicRoadwayWire?.let { wire -> item.put("public_roadway_wire", wire) }
                it.expectedMode?.let { mode -> item.put("expected_booking_mode", mode) }
                it.expectedCodriverVersion?.let { version -> item.put("expected_codriver_version", version) }
            }
            slot.detourOwnerTerms?.let { terms ->
                item.put("detour_owner_outcome", terms.outcome.wire).put("detour_owner_reply_version", terms.replyVersion)
            }
            slot.detourCoverTermsKey?.let { item.put("detour_cover_terms_key", it) }
            array.put(item)
        }
        persist(account, array.toString())
    }

    private fun persist(account: String, value: String?) = storage {
        try {
            check(write(account, value))
        } catch (error: Exception) {
            failedAccounts.add(account)
            throw error
        }
    }

    private inline fun <T> storage(block: () -> T): T = try {
        block()
    } catch (_: Exception) {
        throw Failure(Problem.Storage)
    }
}
