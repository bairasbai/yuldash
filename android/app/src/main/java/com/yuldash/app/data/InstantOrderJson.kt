package com.yuldash.app.data

import com.yuldash.app.parseIsoUtcMillis
import java.io.IOException
import org.json.JSONObject

/** Мои предзаказы: ожидающие, активированные и закрытые по сроку. */
data class ScheduledOrdersDto(
    val scheduled: List<InstantOrderDto>,
    val activated: List<InstantOrderDto>,
    val closed: List<InstantOrderDto> = emptyList(),
)

private val passengerRecoveryStatuses = setOf(
    "scheduled", "created", "searching", "offered", "accepted", "arriving", "onboard", "done", "cancelled", "expired",
)

internal fun JSONObject.toScheduledActionResult(orderId: Int, ownerId: Int?): InstantOrderDto {
    require(orderId > 0 && opt("id") == orderId && opt("role") == "passenger")
    require(isNull("passenger_id") || (ownerId != null && opt("passenger_id") == ownerId))
    return toInstantOrderDto()
}

internal fun JSONObject.toMyInstantOrders(activeFirst: Boolean, ownerId: Int?): List<InstantOrderDto> {
    val rows = optJSONArray("items") ?: run {
        if (activeFirst) throw IOException("Missing taxi recovery list")
        return emptyList()
    }
    return List(rows.length()) { index ->
        val row = if (activeFirst) {
            rows.optJSONObject(index)?.takeIf { it.isPassengerRecoverySnapshot(ownerId) }
                ?: throw IOException("Invalid taxi recovery order")
        } else rows.getJSONObject(index)
        row.toInstantOrderDto()
    }
}

private fun JSONObject.isPassengerRecoverySnapshot(ownerId: Int?): Boolean {
    val id = opt("id") as? Int ?: return false
    val status = opt("status") as? String ?: return false
    if (id <= 0 || opt("role") != "passenger" || status !in passengerRecoveryStatuses) return false
    if (!isNull("passenger_id") && opt("passenger_id") != ownerId) return false
    if (!hasValidRoutePoints()) return false
    return status != "expired" || validQueueDeadline()
}

private fun JSONObject.validQueueDeadline(): Boolean {
    if (!has("wait_until")) return false
    return isNull("wait_until") || (opt("wait_until") as? String)?.let(::parseIsoUtcMillis) != null
}

// Не превращать пропущенную сумму в подтверждённый ноль через optInt.
private fun JSONObject.validQueueResult(): Boolean {
    if (opt("role") != "passenger" || (!isNull("passenger_id") && opt("passenger_id") !is Int)) return false
    return when (opt("status")) {
        "cancelled" -> has("wait_until") && isNull("wait_until") &&
            (opt("cancel_fee_kop") as? Int)?.let { it >= 0 } == true &&
            opt("no_show") is Boolean && hasValidRoutePoints()
        "expired" -> validQueueDeadline()
        "created", "searching", "offered", "accepted", "arriving", "onboard", "done" -> true
        else -> false
    }
}

internal fun JSONObject.toInstantOrderSnapshot(): InstantOrderDto {
    val id = opt("id") as? Int ?: throw IOException("Invalid taxi order ID")
    val driverId = opt("driver_id") as? Int
    if (id <= 0 || (!isNull("driver_id") && (driverId == null || driverId <= 0)) || !hasValidRoutePoints()) {
        throw IOException("Invalid taxi order details")
    }
    return toInstantOrderDto()
}

private fun JSONObject.hasValidRoutePoints(): Boolean =
    hasValidPoint("from_lat", "from_lng") && hasValidPoint("to_lat", "to_lng")

// Старый ответ мог не содержать точку целиком. Одну ось нельзя достраивать нулём.
private fun JSONObject.hasValidPoint(lat: String, lng: String): Boolean =
    (!has(lat) && !has(lng)) || readRoutePoint(lat, lng) != null

private fun JSONObject.readRoutePoint(lat: String, lng: String): Pair<Double, Double>? {
    val latitude = (opt(lat) as? Number)?.toDouble() ?: return null
    val longitude = (opt(lng) as? Number)?.toDouble() ?: return null
    if (latitude !in -90.0..90.0 || longitude !in -180.0..180.0) return null
    return latitude to longitude
}

private fun JSONObject.pendingVersion() =
    (optJSONObject("pending_destination")?.opt("asked_at") as? String)?.ifBlank { null }

// Старый ответ без явного for_other=false не разрешает водителю оценивать заказчика.
internal fun JSONObject.allowsInstantRating(): Boolean =
    opt("can_rate") == true && when (opt("role")) {
        "driver" -> opt("for_other") == false
        "passenger" -> true
        else -> false
    }

// Лишь старый чек пассажира без поля допускает оценку. null и строки не разрешают её.
internal fun JSONObject.allowsInstantReceiptRating(): Boolean =
    (opt("role") == "passenger" && !has("can_rate")) || allowsInstantRating()

internal fun JSONObject.toInstantOrderDto(): InstantOrderDto {
    val driverReleased = has("driver_released")
    if (driverReleased) {
        require(length() == 6 && opt("driver_released") == true && opt("role") == "driver" &&
            opt("status") == "cancelled" && opt("from_text") == "" && opt("to_text") == "")
    }
    val from = readRoutePoint("from_lat", "from_lng")
    val to = readRoutePoint("to_lat", "to_lng")
    return InstantOrderDto(
        id = (opt("id") as? Int)?.takeIf { it > 0 } ?: 0,
        status = optString("status"),
        role = optString("role"),
        driverReleased = driverReleased,
        validQueueResult = validQueueResult(),
        priceConsent = if (opt("role") == "passenger") optJSONObject("price_consent")?.toTaxiConsent() else null,
        priceConsentWaiting = opt("price_consent_waiting") == true,
        priceConsentApprovedKop = (opt("price_consent_approved_kop") as? Int)
            ?.takeIf { it >= 0 && opt("role") == "passenger" },
        fromLat = from?.first ?: 0.0,
        fromLng = from?.second ?: 0.0,
        toLat = to?.first ?: 0.0,
        toLng = to?.second ?: 0.0,
        fromText = optString("from_text"),
        toText = optString("to_text"),
        category = optString("category"),
        paymentMethod = optString("payment_method").ifBlank { "negotiate" },
        paymentChanged = optBoolean("payment_changed", false),
        paymentAckOverdue = optBoolean("payment_ack_overdue", false),
        womenOnly = optBoolean("women_only", false),
        priceEstimate = optInt("price_estimate"),
        priceFinal = if (isNull("price_final")) null else optInt("price_final"),
        // Старый сервер этих полей не шлёт: «поездка» = весь чек, подачи нет — прежний вид экрана.
        ridePrice = optInt("ride_price", optInt("price_estimate")),
        pickupFeeKop = optInt("pickup_fee_kop"),
        pickupKm = optDouble("pickup_km", 0.0),
        offerPickupKm = if (isNull("offer_pickup_km")) null else optDouble("offer_pickup_km"),
        offerPickupEtaMin = if (isNull("offer_pickup_eta_min")) null else optInt("offer_pickup_eta_min"),
        pickupPending = optBoolean("pickup_pending", false),
        pickupEnroute = optBoolean("pickup_enroute", false),
        optionsFeeKop = optInt("options_fee_kop"),
        weatherFeeKop = optInt("weather_fee_kop"),
        weatherKind = optString("weather_kind"),
        distanceKm = optDouble("distance_km", 0.0),
        etaMin = optDouble("eta_min", 0.0),
        driverId = (opt("driver_id") as? Int)?.takeIf { it > 0 },
        passengerId = if (isNull("passenger_id")) null else optInt("passenger_id"),
        offerExpiresAt = if (isNull("offer_expires_at")) null else optString("offer_expires_at").ifBlank { null },
        cancelBy = optString("cancel_by"),
        reassigns = optInt("reassigns"),
        passengerCanClose = optBoolean("passenger_can_close"),
        myStars = optInt("my_stars"),
        canRate = opt("status") == "done" && optInt("id") > 0 && allowsInstantRating(),
        cancelReason = optString("cancel_reason"),
        contactThenCancel = optBoolean("contact_then_cancel"),
        surgeK = optDouble("surge_k", 1.0),
        arrivingAt = (opt("arriving_at") as? String)?.takeIf { it.isNotBlank() },
        waitingStartedAt = (opt("waiting_started_at") as? String)?.takeIf { it.isNotBlank() },
        waitingFeeKop = optInt("waiting_fee_kop"),
        cancelFeeKop = optInt("cancel_fee_kop"),
        noShow = optBoolean("no_show"),
        waitFreeMin = optInt("wait_free_min", 5),
        waitFeeRubPerMin = optInt("wait_fee_rub_per_min", 5),
        noShowAt = if (isNull("no_show_at")) null else optString("no_show_at").ifBlank { null },
        cancelFeeNowKop = optInt("cancel_fee_now_kop"),
        cancelFeeParts = taxiCancelFeeParts(),
        passengerRating = if (isNull("passenger_rating")) null else optDouble("passenger_rating"),
        passengerTrips = optInt("passenger_trips"),
        driverName = optString("driver_name"),
        driverCar = optString("driver_car"),
        driverCarColor = optString("driver_car_color"),
        driverVerified = optBoolean("driver_verified"),
        driverRating = optDouble("driver_rating", 0.0),
        driverPhone = optString("driver_phone"),
        passengerName = optString("passenger_name"),
        passengerPhone = optString("passenger_phone"),
        scheduledAt = if (isNull("scheduled_at")) null else optString("scheduled_at").ifBlank { null },
        scheduledPickupDeadline = (opt("scheduled_pickup_deadline") as? String)?.takeIf { it.isNotBlank() },
        driverPlate = optString("driver_plate"),
        driverAvatar = optString("driver_avatar"),
        driverTrips = optInt("driver_trips"),
        driverSince = optString("driver_since"),
        driverFrom = optString("driver_from"),
        comment = optString("comment"),
        entrance = optString("entrance"),
        forOther = optBoolean("for_other"),
        contactIsCustomer = optBoolean("contact_is_customer"),
        lostItemUntil = if (isNull("lost_item_until")) null else optString("lost_item_until").ifBlank { null },
        thanked = optBoolean("thanked"),
        waitUntil = if (isNull("wait_until")) null else optString("wait_until").ifBlank { null },
        driverGrossKop = optInt("driver_gross_kop"),
        driverFeeKop = optInt("driver_fee_kop"),
        driverNetKop = optInt("driver_net_kop"),
        driverFeePercent = optDouble("driver_fee_percent", 0.0),
        createdAt = if (isNull("created_at")) null else optString("created_at").ifBlank { null },
        searchingAt = if (isNull("searching_at")) null else optString("searching_at").ifBlank { null },
        promoDiscountKop = optInt("promo_discount_kop"),
        passengerPriceKop = optInt("passenger_price_kop"),
        // --- смена адреса ---
        destinationChanges = optInt("destination_changes"),
        destinationAck = optBoolean("destination_ack", false),
        destinationAckOverdue = optBoolean("destination_ack_overdue", false),
        pendingToText = optJSONObject("pending_destination")?.optString("to_text") ?: "",
        pendingPrice = optJSONObject("pending_destination")?.optInt("price") ?: 0,
        pendingReason = optJSONObject("pending_destination")?.optString("reason") ?: "",
        pendingAskedAt = pendingVersion(),
        pendingWithoutVersion = !isNull("pending_destination") && pendingVersion() == null,
        earlyFinishReason = optString("early_finish_reason"),
        earlyExit = optJSONObject("early_exit")?.toTaxiEarlyExit(),
        breakdownStop = optJSONObject("breakdown_stop")?.takeIf {
            opt("role") == "passenger" && opt("status") == "done" && opt("early_finish_reason") == TaxiBreakdownReason
        }?.toTaxiBreakdownStop(),
        stops = optJSONArray("stops")?.let { arr ->
            (0 until arr.length()).mapNotNull { i ->
                arr.optJSONObject(i)?.let {
                    TaxiStop(it.optDouble("lat"), it.optDouble("lng"),
                             it.optString("text"), it.optBoolean("done", false))
                }
            }
        } ?: emptyList(),
        standing = optBoolean("standing", false),
        stopRevision = (opt("stop_revision") as? Int)?.takeIf { it >= 0 },
        boardingRevision = (opt("boarding_revision") as? Int)?.takeIf { it >= 0 } ?: 0,
        boardingDisputeId = (opt("boarding_dispute_id") as? Int)?.takeIf { it > 0 },
        boardingReviewed = opt("boarding_reviewed") == true,
    )
}

internal fun JSONObject.toUpdatedInstantStop(
    orderId: Int,
    driverId: Int,
    standing: Boolean,
    expectedStopRevision: Int,
): InstantOrderDto {
    require(opt("ok") == true && opt("standing") == standing)
    val order = getJSONObject("order")
    require(order.opt("id") == orderId && order.opt("driver_id") == driverId)
    require(order.opt("status") == "onboard" && order.opt("standing") == standing)
    require(order.opt("stop_revision") == expectedStopRevision + 1)
    return order.toInstantOrderDto()
}

internal fun JSONObject.toDriverTaxiRide(): DriverTaxiRideDto = DriverTaxiRideDto(
    orderId = optInt("order_id"),
    doneAt = optString("done_at"),
    from = optString("from"),
    to = optString("to"),
    priceRub = optInt("price"),
    feeKop = optInt("fee_kop"),
    netKop = optInt("net_kop"),
    promoDiscountKop = (opt("promo_discount_kop") as? Int) ?: 0,
    promoCompKop = (opt("promo_comp_kop") as? Int) ?: 0,
    paid = optBoolean("paid"),
    unpaidConfirmed = optBoolean("unpaid_confirmed"),
    paymentMethod = optString("payment_method"),
    feeStatus = optString("fee_status"),
    earlyFinishReason = opt("early_finish_reason") as? String ?: "",
)
