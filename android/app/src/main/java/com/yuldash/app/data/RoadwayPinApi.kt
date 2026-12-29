package com.yuldash.app.data

import com.yuldash.app.parseIsoUtcMillis
import org.json.JSONArray
import org.json.JSONObject

internal const val ROADWAY_PIN_BOOKING_PATH = "/bookings/with-roadway-pin/commands/v1"
internal const val ROADWAY_PIN_UNAVAILABLE = "roadway_pin_unavailable"

internal enum class RoadwayPinRole(val wire: String) { Pickup("pickup"), Dropoff("dropoff") }

data class RoadwayPoint(
    val id: String, val isStop: Boolean, val nameRu: String, val nameBa: String, val scheduledAt: String?,
)

data class RoadwayPinVersion(val catalog: String, val terms: Long) {
    fun toJson(): JSONObject = JSONObject().put("catalog_version", catalog).put("ride_terms_version", terms)
}

internal data class RoadwayPinOptions(val version: RoadwayPinVersion, val anchors: List<RoadwayPoint>, val stops: List<RoadwayPoint>)

data class RoadwayBookingReceipt(
    val version: RoadwayPinVersion, val pickup: RoadwayPoint, val dropoff: RoadwayPoint,
    val priceRub: Int, val surchargeRub: Int, val extraMeters: String,
)

internal data class RoadwayPinQuote(
    val version: RoadwayPinVersion, val pickup: RoadwayPoint, val dropoff: RoadwayPoint,
    val capacityFrom: RoadwayPoint, val capacityTo: RoadwayPoint, val priceRub: Int, val surchargeRub: Int, val extraMeters: String,
    val availableSeats: Int?,
) {
    fun bookingBody(rideId: Int, seats: Int, payMethod: String, frontSeat: Boolean, mode: String?, codriver: Long?) =
        version.toJson().put("ride_id", rideId).put("seats", seats).put("pickup_id", pickup.id).put("dropoff_id", dropoff.id)
            .put("expected_price_rub", priceRub).put("pay_method", payMethod).apply {
                if (frontSeat) put("front_seat", true)
                if (mode != null) put("expected_booking_mode", mode)
                if (codriver != null) put("expected_codriver_version", codriver)
            }
}

internal object RoadwayPinApi {
    suspend fun available(generation: Long): Boolean =
        request("GET", "/rides/roadway-pin/capabilities", null, generation).getOrNull()?.opt("preview") == true

    suspend fun lookup(rideId: Int, role: RoadwayPinRole, latitude: Double, longitude: Double, generation: Long) =
        request("POST", "/rides/$rideId/roadway-pin/lookup",
            JSONObject().put("role", role.wire).put("latitude", latitude).put("longitude", longitude), generation)
            .mapCatching(::parseRoadwayOptions)

    suspend fun quote(rideId: Int, version: RoadwayPinVersion, pickup: String, dropoff: String, generation: Long) =
        request("POST", "/rides/$rideId/roadway-pin/quote",
            version.toJson().put("pickup_id", pickup).put("dropoff_id", dropoff), generation)
            .mapCatching { raw ->
                parseRoadwayQuote(raw).also { confirmed ->
                    require(confirmed.version == version && confirmed.pickup.id == pickup && confirmed.dropoff.id == dropoff)
                }
            }

    private suspend fun request(method: String, path: String, body: JSONObject?, generation: Long) =
        ApiClient.bookingCommandRequest(method, path, body?.toString(), generation, ApiClient.apiBase(),
            blockDuringDeletion = true, withoutAuthReplay = true)
}

private fun requiredRoadwayNumber(body: JSONObject, name: String): Long = when (val raw = body.get(name)) {
    is Int -> raw.toLong().also { require(it >= 0L) }
    is Long -> raw.also { require(it >= 0L) }
    else -> error("Invalid roadway pin number")
}

private fun roadwayVersion(raw: JSONObject) =
    RoadwayPinVersion(roadwayKey(raw, "catalog_version"), requiredRoadwayNumber(raw, "ride_terms_version"))

private fun roadwayKey(raw: JSONObject, key: String): String = (raw.get(key) as String).also {
    require(it.length in 1..120 && it.isNotBlank() && it == it.trim())
}

internal fun parseRoadwayPoint(raw: JSONObject): RoadwayPoint {
    val kind = raw.get("kind")
    require(kind == "anchor" || kind == "roadway_stop")
    val stop = kind == "roadway_stop"
    val at = if (raw.isNull("scheduled_at")) null else raw.get("scheduled_at") as String
    require(at?.let(::parseIsoUtcMillis) != null || (!stop && at == null))
    return RoadwayPoint(roadwayKey(raw, "id"), stop,
        (raw.get("name_ru") as String).also { require(it.isNotBlank()) },
        (raw.get("name_ba") as String).also { require(it.isNotBlank()) }, at)
}

internal fun parseRoadwayOptions(raw: JSONObject): RoadwayPinOptions {
    fun parsePoints(points: JSONArray, expectStops: Boolean) = (0 until points.length()).map { index ->
        parseRoadwayPoint(points.getJSONObject(index)).also { require(it.isStop == expectStops) }
    }
    val anchors = parsePoints(raw.getJSONArray("anchors"), false)
    val stops = parsePoints(raw.getJSONArray("stops"), true)
    require(stops.isNotEmpty() && (anchors + stops).distinctBy { it.id }.size == anchors.size + stops.size)
    return RoadwayPinOptions(roadwayVersion(raw), anchors, stops)
}

internal fun parseRoadwayReceipt(raw: JSONObject): RoadwayBookingReceipt {
    val pickup = parseRoadwayPoint(raw.getJSONObject("pickup"))
    val dropoff = parseRoadwayPoint(raw.getJSONObject("dropoff"))
    val price = requiredRoadwayNumber(raw, "price_rub")
    val extra = raw.get("extra_m") as String
    val meters = extra.toBigDecimal()
    require(requiredRoadwayNumber(raw, "surcharge_rub") == 0L && price <= Int.MAX_VALUE &&
        meters.signum() >= 0 && meters <= 1000.toBigDecimal() && pickup.id != dropoff.id && (pickup.isStop || dropoff.isStop))
    return RoadwayBookingReceipt(roadwayVersion(raw), pickup, dropoff, price.toInt(), 0, extra)
}

internal fun parseRoadwayQuote(raw: JSONObject): RoadwayPinQuote {
    val receipt = parseRoadwayReceipt(raw)
    val from = parseRoadwayPoint(raw.getJSONObject("capacity_from"))
    val to = parseRoadwayPoint(raw.getJSONObject("capacity_to"))
    require(!from.isStop && !to.isStop && from.id != to.id)
    val available = if (raw.has("available_seats")) {
        requiredRoadwayNumber(raw, "available_seats").also { require(it <= Int.MAX_VALUE) }.toInt()
    } else null
    return RoadwayPinQuote(receipt.version, receipt.pickup, receipt.dropoff, from, to,
        receipt.priceRub, receipt.surchargeRub, receipt.extraMeters, available)
}

internal fun isRoadwayPinBooking(body: JSONObject) = body.has("catalog_version") || body.has("ride_terms_version") ||
    body.has("pickup_id") || body.has("dropoff_id") || body.has("expected_price_rub")

private val roadwayBookingFields = setOf("ride_id", "seats", "catalog_version", "ride_terms_version", "pickup_id",
    "dropoff_id", "expected_price_rub", "expected_booking_mode", "expected_codriver_version", "pay_method", "front_seat")

/** Only the confirmed catalog IDs and scalar booking terms can enter the command store. */
internal fun validRoadwayBookingBody(rideId: Int, body: JSONObject): Boolean = runCatching {
    require(body.keys().asSequence().all { it in roadwayBookingFields } && body.opt("ride_id") == rideId)
    roadwayVersion(body)
    require(roadwayKey(body, "pickup_id") != roadwayKey(body, "dropoff_id"))
    require(requiredRoadwayNumber(body, "seats") in 1L..8L && requiredRoadwayNumber(body, "expected_price_rub") <= Int.MAX_VALUE)
    require(body.opt("pay_method") in setOf("cash", "sbp", "negotiate"))
    require(!body.has("front_seat") || body.opt("front_seat") is Boolean)
    require(!body.has("expected_booking_mode") || body.opt("expected_booking_mode") in setOf("instant", "manual"))
    if (body.has("expected_codriver_version")) requiredRoadwayNumber(body, "expected_codriver_version")
    Unit
}.isSuccess

internal fun restoreRoadwayBookingWire(slot: CommandIntent.Slot, now: Long = System.currentTimeMillis()): String? {
    val terms = slot.bookingTerms?.takeIf { it.roadwayPin } ?: return null
    val wire = terms.publicRoadwayWire ?: return null
    if (slot.state != CommandIntent.State.Unknown || !CommandIntent.canRetry(slot, now)) return null
    return runCatching {
        val body = JSONObject(wire)
        require(validRoadwayBookingBody(slot.rideId, body))
        val snapshot = bookingCommandSnapshot(slot.rideId, body, terms)
        wire.takeIf { snapshot.wireBody == wire && snapshot.payloadHash == slot.hash }
    }.getOrNull()
}

internal fun requireRoadwayBookingMatches(response: JSONObject, expectedBody: String) {
    if (response.getString("status") !in setOf("pending", "confirmed", "onboard")) return
    val receipt = parseRoadwayReceipt(response.getJSONObject("roadway_pin"))
    val expected = JSONObject(expectedBody)
    require(receipt.version == roadwayVersion(expected) && receipt.pickup.id == expected.getString("pickup_id") &&
        receipt.dropoff.id == expected.getString("dropoff_id") && receipt.priceRub == expected.getInt("expected_price_rub"))
}
