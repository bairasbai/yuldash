package com.yuldash.app.data

import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

/** JSON schema for persisted trip snapshots and their cold grants. */
internal object OfflineTripSnapshotRecordCodec {
    private fun keys(value: JSONObject, expected: Set<String>) { require(value.keys().asSequence().toSet() == expected) }
    private fun number(value: JSONObject, key: String): Long = value.get(key).let { require(it is Int || it is Long); (it as Number).toLong() }
    private fun integer(value: JSONObject, key: String): Int = Math.toIntExact(number(value, key))
    private fun string(value: JSONObject, key: String): String = value.get(key).let { require(it is String); it }

    fun decodeRoot(owner: SnapshotOwner, raw: String): JSONObject = JSONObject(raw).also { value ->
        keys(value, setOf("schema", "origin", "scope", "owner", "version", "records", "closed_bookings", "closed_rides"))
        require(integer(value, "schema") == 2 && string(value, "origin") == owner.origin &&
            string(value, "scope") == owner.scope && integer(value, "owner") == owner.userId)
        require(number(value, "version") >= 0)
        value.getJSONObject("records"); value.getJSONArray("closed_bookings"); value.getJSONArray("closed_rides")
    }

    fun emptyRoot(owner: SnapshotOwner): JSONObject = JSONObject().put("schema", 2).put("origin", owner.origin).put("scope", owner.scope).put("owner", owner.userId)
        .put("version", 0L).put("records", JSONObject()).put("closed_bookings", JSONArray()).put("closed_rides", JSONArray())

    private fun stamp(value: SnapshotClock) = JSONObject().put("boot", value.boot).put("wall", value.wall)
        .put("before", value.before).put("after", value.after)
    private fun clock(value: JSONObject): SnapshotClock {
        keys(value, setOf("boot", "wall", "before", "after"))
        return SnapshotClock(integer(value, "boot"), number(value, "wall"), number(value, "before"), number(value, "after")).also { require(it.valid) }
    }
    private fun nullable(value: JSONObject, key: String): String? = if (value.get(key) == JSONObject.NULL) null else string(value, key)
    data class SavedRecord(val snapshot: OfflineTripSnapshot, val grant: ColdTripPassportGrant?)

    private fun ticket(value: SnapshotTicket) = JSONObject().put("process", value.process).put("sequence", value.sequence)
    private fun ticket(value: JSONObject, owner: SnapshotOwner): SnapshotTicket {
        keys(value, setOf("process", "sequence"))
        val process = string(value, "process").also { require(UUID.fromString(it).toString() == it) }
        return SnapshotTicket(owner, process, number(value, "sequence")).also { require(it.sequence > 0) }
    }
    private fun encodeGrant(value: ColdTripPassportGrant): JSONObject = JSONObject()
        .put("schema", value.schema).put("owner", value.ownerId).put("origin", value.origin).put("scope", value.scope)
        .put("booking", value.bookingId).put("ride", value.rideId).put("snapshot_candidate", value.snapshotCandidate)
        .put("source_private_fingerprint", value.sourcePrivateFingerprint).put("trippass_sha256", value.tripPassSha256)
        .put("details_ticket", ticket(value.detailsTicket)).put("code_ticket", ticket(value.codeTicket))
        .put("grant_stamp", stamp(value.grantStamp))
    private fun decodeGrant(owner: SnapshotOwner, saved: OfflineTripSnapshot, value: JSONObject): ColdTripPassportGrant {
        keys(value, setOf("schema", "owner", "origin", "scope", "booking", "ride", "snapshot_candidate",
            "source_private_fingerprint", "trippass_sha256", "details_ticket", "code_ticket", "grant_stamp"))
        val grant = ColdTripPassportGrant(integer(value, "owner"), string(value, "origin"), string(value, "scope"),
            integer(value, "booking"), integer(value, "ride"), string(value, "snapshot_candidate"),
            string(value, "source_private_fingerprint"), string(value, "trippass_sha256"),
            ticket(value.getJSONObject("details_ticket"), owner), ticket(value.getJSONObject("code_ticket"), owner),
            clock(value.getJSONObject("grant_stamp")), integer(value, "schema"))
        require(grant.valid && grant.ownerId == owner.userId && grant.origin == owner.origin && grant.scope == owner.scope &&
            grant.bookingId == saved.bookingId && saved.rideId == grant.rideId && grant.snapshotCandidate == offlineSnapshotProof(saved) &&
            (!grant.fromBoardedDetails || saved.state.status == "onboard") &&
            saved.ticketProcess == grant.codeTicket.process && saved.payloadProcess == grant.codeTicket.process &&
            saved.payloadTicket == grant.codeTicket.sequence)
        return grant
    }
    fun encodeRecord(value: OfflineTripSnapshot, grant: ColdTripPassportGrant? = null): JSONObject = JSONObject().put("booking", value.bookingId)
        .put("ride", value.rideId ?: JSONObject.NULL).put("role", value.state.role).put("status", value.state.status)
        .put("phase", value.state.phase).put("onboard", value.state.maxOnboard ?: JSONObject.NULL)
        .put("corrected", value.state.corrected ?: JSONObject.NULL).put("state_stamp", stamp(value.stateStamp))
        .put("payload_stamp", value.payloadStamp?.let(::stamp) ?: JSONObject.NULL)
        .put("process", value.ticketProcess).put("state_ticket", value.stateTicket).put("payload_ticket", value.payloadTicket)
        .put("route", value.route?.let { JSONObject().put("from", it.from).put("to", it.to).put("depart", it.departAt)
            .put("pickup", it.pickup ?: JSONObject.NULL).put("dropoff", it.dropoff ?: JSONObject.NULL).put("stops", it.hasStops) } ?: JSONObject.NULL)
        .apply {
            if (value.payloadProcess != value.ticketProcess) put("payload_process", value.payloadProcess)
            if (grant != null) put("cold_grant", encodeGrant(grant))
        }
    fun decodeRecord(owner: SnapshotOwner, value: JSONObject): SavedRecord {
        val base = setOf("booking", "ride", "role", "status", "phase", "onboard", "corrected", "state_stamp",
            "payload_stamp", "process", "state_ticket", "payload_ticket", "route")
        val optional = setOf("cold_grant", "payload_process").filterTo(mutableSetOf(), value::has)
        keys(value, base + optional)
        val state = SnapshotEpochState(string(value, "role"), string(value, "status"), string(value, "phase"), nullable(value, "onboard"), nullable(value, "corrected"))
        require(state.role in setOf("driver", "passenger") && state.status in setOf("confirmed", "onboard"))
        require(state.phase in setOf("", "departed", "arriving"))
        require(state.maxOnboard == null || snapshotEpoch(state.maxOnboard) != null)
        require(state.corrected == null || snapshotEpoch(state.corrected) != null)
        val max = snapshotEpoch(state.maxOnboard)
        val corrected = snapshotEpoch(state.corrected)
        require(corrected == null || (max != null && corrected <= max))
        require(state.status != "onboard" || (max != null && (corrected == null || max > corrected)))
        require(state.status != "confirmed" || max == corrected)
        val route = if (value.get("route") == JSONObject.NULL) null else value.getJSONObject("route").let {
            keys(it, setOf("from", "to", "depart", "pickup", "dropoff", "stops")); require(it.get("stops") is Boolean)
            SnapshotRoute(string(it, "from"), string(it, "to"), string(it, "depart"), nullable(it, "pickup"), nullable(it, "dropoff"), it.getBoolean("stops"))
        }
        require(route == null || route.valid)
        val stamp = if (value.get("payload_stamp") == JSONObject.NULL) null else clock(value.getJSONObject("payload_stamp"))
        val ride = if (value.get("ride") == JSONObject.NULL) null else integer(value, "ride").also { require(it > 0) }
        val process = string(value, "process").also { require(UUID.fromString(it).toString() == it) }
        val payloadProcess = if (value.has("payload_process")) string(value, "payload_process").also {
            require(route != null && it != process && UUID.fromString(it).toString() == it)
        } else process
        require(integer(value, "booking") > 0 && number(value, "state_ticket") > 0 && number(value, "payload_ticket") >= 0)
        require((route == null) == (stamp == null) && (route == null || (ride != null && number(value, "payload_ticket") > 0)))
        val saved = OfflineTripSnapshot(owner, integer(value, "booking"), ride, state, route, stamp,
            clock(value.getJSONObject("state_stamp")), process, number(value, "state_ticket"), number(value, "payload_ticket"),
            payloadProcess)
        val grant = if (value.has("cold_grant")) decodeGrant(owner, saved, value.getJSONObject("cold_grant")) else null
        return SavedRecord(saved, grant)
    }
}
