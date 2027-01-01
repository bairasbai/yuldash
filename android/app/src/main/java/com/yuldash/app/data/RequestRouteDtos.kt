package com.yuldash.app.data

import org.json.JSONObject

enum class RequestWheelchairType(val wireValue: String) {
    Folded("folded"),
    Seated("seated");
}

private fun JSONObject.requestWheelchairType(): RequestWheelchairType? =
    RequestWheelchairType.entries.firstOrNull { it.wireValue == opt("wheelchair_type") }

internal fun isPassengerRequestCategory(category: String): Boolean = category != "parcel" && category != "cargo"

/** Заявка пассажира с сервера. */
data class RequestDto(
    val id: Int,
    val fromCity: String,
    val toCity: String,
    val seats: Int,
    val category: String,
    val withKids: Boolean,
    val maxPrice: Int,
    val comment: String,
    val forRelativeName: String?,
    val status: String,
    val desiredAt: String? = null,   // ISO желаемого выезда (может быть null у старых заявок)
    val canRequestChildRestraint: Boolean = false,
    val childSeat: Boolean = false,
    val childRestraintRequest: ChildRestraintCount? = null,
    val wheelchairType: RequestWheelchairType? = null,
    val wheelchair: Boolean = false,
) {
    val wheelchairVehicleUnconfirmed: Boolean
        get() = isPassengerRequestCategory(category) && (wheelchair || wheelchairType != null)
}

/** Заявка пассажира «ищу попутку». */
internal fun parseRequestDto(o: JSONObject): RequestDto {
    return RequestDto(
        id = o.optInt("id"),
        fromCity = o.optString("from_city"),
        toCity = o.optString("to_city"),
        seats = o.optInt("seats"),
        category = o.optString("category"),
        withKids = o.optBoolean("with_kids"),
        maxPrice = o.optInt("max_price"),
        comment = o.optString("comment"),
        forRelativeName = o.optString("for_relative_name").ifBlank { null },
        status = o.optString("status"),
        desiredAt = if (o.isNull("desired_at")) null else o.optString("desired_at").ifBlank { null },
        canRequestChildRestraint = o.opt("can_request_child_restraint") == true,
        childSeat = o.opt("child_seat") == true || o.has("child_restraint_request") && !o.isNull("child_restraint_request"),
        childRestraintRequest = readChildRestraintCount(o.optJSONObject("child_restraint_request"))
            ?.takeIf { it.total in 1..o.optInt("seats") },
        wheelchairType = o.requestWheelchairType(),
        wheelchair = o.opt("wheelchair") == true,
    )
}

data class RequestFeedDto(val id: Int, val passengerName: String, val from: String, val to: String, val seats: Int, val comment: String, val responded: Boolean, val passengerAvatar: String = "", val prefs: List<String> = emptyList(), val myResponseId: Int? = null,
    // На сколько км заявка уводит с собственного маршрута. null = у водителя нет активных
    // поездок или где-то нет координат — тогда числа не показываем, а не выдумываем.
    val detourKm: Int? = null,
    val desiredAt: String = "",
    val maxPrice: Int? = null,
    val distanceKm: Double? = null,
    val category: String = "regular",
    val passengerRating: Double? = null,
    val passengerRatingCount: Int = 0,
    val passengerVerified: Boolean = false,
    val matchedRideId: Int? = null, val matchedRideFromCity: String = "", val matchedRideToCity: String = "",
    val matchedRideDepartAt: String = "", val matchedPickupStop: String? = null, val matchedDropoffStop: String? = null,
    val matchedSegmentPrice: Int? = null,   // RS-02 Б: цена участка заявки на своём рейсе (рубли, D7)
    val childSeat: Boolean = false,
    val childRestraintRequest: ChildRestraintCount? = null,
    val wheelchairType: RequestWheelchairType? = null,
    val wheelchair: Boolean = false,
    val wheelchairVehicleUnconfirmed: Boolean =
        isPassengerRequestCategory(category) && (wheelchair || wheelchairType != null || "wheelchair" in prefs),
)
data class ResponseDto(
    val id: Int, val driverId: Int, val driverName: String, val driverRating: Double?,
    val price: Int,                    // первая цена водителя (историческая)
    val comment: String, val status: String, val driverAvatar: String = "",
    // --- Торг о цене (второй круг). Раньше отклик был «бери или уходи». ---
    val currentPrice: Int = 0,         // цена, которая сейчас НА СТОЛЕ
    val lastOfferBy: String = "driver",// чей ход был последним: driver | passenger
    val bargainRounds: Int = 0,        // сколько встречных сделано
    val canCounter: Boolean = false,   // я могу предложить свою цену
    val canAccept: Boolean = false,    // я могу принять то, что на столе
    val canConfirmTraveler: Boolean = false,
    val travelerWaitingForOwner: Boolean = false,
    val bargainHistory: String = "",   // «d:500,p:400,d:450»
    // Публичное доверие + контекст заявки для премиального экрана откликов.
    // Дефолты сохраняют совместимость со старым сервером и существующими тестами.
    val driverVerified: Boolean = false,
    val driverTripsCount: Int = 0,
    val driverCar: String = "",
    val requestFromCity: String = "",
    val requestToCity: String = "",
    val requestSeats: Int = 0,
    val requestMaxPrice: Int = 0,
    val requestDesiredAt: String? = null,
    val rideId: Int? = null, val rideFromCity: String = "", val rideToCity: String = "", val rideDepartAt: String = "",
    val pickupStop: String? = null, val dropoffStop: String? = null,
    val acceptedBookingId: Int? = null, val requestId: Int? = null, val offerVersion: String? = null,
    val childSeat: Boolean = false,
    val childRestraintRequest: ChildRestraintCount? = null,
    val childRestraintConfirmed: Boolean = false,
    val wheelchairVehicleUnconfirmed: Boolean = false,
) {
    /** Что показывать как цену: пока торга не было — первое предложение водителя. */
    val onTable: Int get() = if (currentPrice > 0) currentPrice else price
    val haggled: Boolean get() = bargainRounds > 0
    val canAcceptChildRestraint: Boolean get() = !childSeat && childRestraintRequest == null ||
        childRestraintRequest != null && childRestraintConfirmed && rideId != null && lastOfferBy == "driver" &&
            !offerVersion.isNullOrBlank()
}

internal fun parseRequestsFeed(body: JSONObject): ScannedFeed<RequestFeedDto> {
    val items = body.getJSONArray("items")
    val requests = (0 until items.length()).map { index -> parseRequestFeedDto(items.getJSONObject(index)) }
    return ScannedFeed(requests, partial = body.optBoolean("_partial", false))
}

/** Заявка в ленте водителя. */
internal fun parseRequestFeedDto(o: JSONObject): RequestFeedDto {
    val pa = o.optJSONArray("prefs")
    val prefs = if (pa != null) (0 until pa.length()).map { pa.optString(it) } else emptyList()
    val category = o.optString("category", "regular")
    val wheelchairType = o.requestWheelchairType()
    val wheelchair = o.opt("wheelchair") == true || "wheelchair" in prefs
    return RequestFeedDto(
        id = o.positiveIntId("id") ?: 0, passengerName = o.optString("passenger_name"),
        from = o.optString("from_city"), to = o.optString("to_city"),
        seats = o.optInt("seats"), comment = o.optString("comment"),
        responded = o.opt("responded") == true, passengerAvatar = o.optString("passenger_avatar"),
        prefs = prefs, myResponseId = o.positiveIntId("my_response_id"),
        detourKm = if (o.isNull("detour_km")) null else o.optInt("detour_km"),
        desiredAt = if (o.isNull("desired_at")) "" else o.optString("desired_at"),
        maxPrice = if (o.isNull("max_price")) null else o.optInt("max_price"),
        distanceKm = if (o.isNull("distance_km")) null else o.optDouble("distance_km"),
        category = category,
        passengerRating = if (o.isNull("passenger_rating")) null else o.optDouble("passenger_rating"),
        passengerRatingCount = o.optInt("passenger_rating_count"),
        passengerVerified = o.optBoolean("passenger_verified"),
        matchedRideId = if (o.isNull("matched_ride_id")) null else o.optInt("matched_ride_id").takeIf { it > 0 },
        matchedRideFromCity = o.opt("matched_ride_from_city") as? String ?: "",
        matchedRideToCity = o.opt("matched_ride_to_city") as? String ?: "",
        matchedRideDepartAt = o.opt("matched_ride_depart_at") as? String ?: "",
        matchedPickupStop = if (o.isNull("matched_pickup_stop")) null else o.optString("matched_pickup_stop"),
        matchedDropoffStop = if (o.isNull("matched_dropoff_stop")) null else o.optString("matched_dropoff_stop"),
        matchedSegmentPrice = if (o.isNull("matched_segment_price")) null else o.optInt("matched_segment_price"),
        childSeat = "child" in prefs || o.opt("child_seat") == true ||
            o.has("child_restraint_request") && !o.isNull("child_restraint_request"),
        childRestraintRequest = readChildRestraintCount(o.optJSONObject("child_restraint_request"))
            ?.takeIf { it.total in 1..o.optInt("seats") },
        wheelchairType = wheelchairType,
        wheelchair = wheelchair,
        wheelchairVehicleUnconfirmed = o.optBoolean("wheelchair_vehicle_unconfirmed") ||
            isPassengerRequestCategory(category) && (wheelchair || wheelchairType != null),
    )
}

internal fun JSONObject.positiveIntId(key: String): Int? {
    val value = opt(key) as? Number ?: return null
    val id = value.toInt()
    return id.takeIf { it > 0 && it.toDouble() == value.toDouble() }
}

internal fun JSONObject.toResponseDto(): ResponseDto {
    val status = optString("status")
    val wheelchairBlocked = status != "accepted" && optBoolean("wheelchair_vehicle_unconfirmed")
    return ResponseDto(
        id = positiveIntId("id") ?: 0, requestId = positiveIntId("request_id"), driverId = optInt("driver_id"), driverName = optString("driver_name"),
        driverRating = if (isNull("driver_rating")) null else optDouble("driver_rating"),
        price = optInt("price"), comment = optString("comment"), status = status,
        driverAvatar = optString("driver_avatar"),
        acceptedBookingId = if (status == "accepted") positiveIntId("accepted_booking_id") else null,
        currentPrice = optInt("current_price"),
        lastOfferBy = optString("last_offer_by").ifBlank { "driver" },
        bargainRounds = optInt("bargain_rounds"),
        canCounter = !wheelchairBlocked && optBoolean("can_counter"),
        canAccept = !wheelchairBlocked && optBoolean("can_accept"),
        canConfirmTraveler = !wheelchairBlocked && optBoolean("can_confirm_traveler"),
        travelerWaitingForOwner = !wheelchairBlocked && optBoolean("traveler_waiting_for_owner"),
        wheelchairVehicleUnconfirmed = wheelchairBlocked,
        bargainHistory = optString("bargain_history"), offerVersion = opt("offer_version") as? String,
        driverVerified = optBoolean("driver_verified"),
        driverTripsCount = optInt("driver_trips_count"),
        driverCar = optString("driver_car"),
        requestFromCity = optString("request_from_city"),
        requestToCity = optString("request_to_city"),
        requestSeats = optInt("request_seats"),
        requestMaxPrice = optInt("request_max_price"),
        requestDesiredAt = if (isNull("request_desired_at")) null else optString("request_desired_at").ifBlank { null },
        rideId = if (isNull("ride_id")) null else optInt("ride_id").takeIf { it > 0 },
        rideFromCity = opt("ride_from_city") as? String ?: "", rideToCity = opt("ride_to_city") as? String ?: "",
        rideDepartAt = opt("ride_depart_at") as? String ?: "",
        pickupStop = if (isNull("pickup_stop")) null else optString("pickup_stop"),
        dropoffStop = if (isNull("dropoff_stop")) null else optString("dropoff_stop"),
        childSeat = opt("child_seat") == true || has("child_restraint_request") && !isNull("child_restraint_request"),
        childRestraintRequest = readChildRestraintCount(optJSONObject("child_restraint_request"))
            ?.takeIf { it.total in 1..optInt("request_seats") },
        childRestraintConfirmed = opt("child_restraint_confirmed") == true,
    )
}

internal fun parseResponseDto(o: JSONObject): ResponseDto = o.toResponseDto()

internal fun parseResponseList(body: JSONObject): List<ResponseDto> {
    val rows = body.optJSONArray("items") ?: return emptyList()
    return (0 until rows.length()).map { rows.getJSONObject(it).toResponseDto() }
}
