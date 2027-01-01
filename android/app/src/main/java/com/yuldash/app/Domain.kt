package com.yuldash.app

// Доменные UI-модели (Фаза 0 разрезки). Чистые данные без Compose.
// Тот же пакет com.yuldash.app → импортов не нужно; видимость internal (виден экранам в своих файлах).

/** Цена до одной остановки в целых рублях (RS-02 Б, D7), в порядке маршрута. */
internal data class StopPrice(val stop: String, val price: Int)

internal data class Ride(
    val id: String,
    val from: String,
    val to: String,
    val time: String,
    val timeBa: String? = null,
    val driverId: Int = 0,          // id водителя на сервере → открыть публичный профиль (0 = демо/неизвестно)
    val driver: String,
    val driverAvatar: String = "",
    val driverOnline: Boolean = false,
    val driverTrips: Int = 0,        // F8: завершённых поездок водителя (бейдж «N поездок»)
    val driverSince: String = "",    // F8: месяц регистрации "YYYY-MM" (бейдж «С нами с …»)
    val driverIsWoman: Boolean = false,   // F9: водитель — женщина (opt-in) → бейдж «Водитель-женщина»
    val car: String,
    val carBa: String? = null,
    val price: Int,
    val seats: Int,
    // Мест ВСЕГО (seats выше — сколько ещё свободно). Разница = сколько людей уже
    // забронировали. Без этого числа диалог отмены рейса говорил «все брони будут
    // отменены», не называя, скольких человек это касается (аудит сценариев 30.08).
    val seatsTotal: Int = 0,
    val rating: Double,
    val verified: Boolean,
    val boosted: Boolean,
    val petsAllowed: Boolean = false,
    val childSeat: Boolean = false,
    val womenOnly: Boolean = false,
    val smoking: Boolean = false,
    val baggage: Boolean = false,
    val airConditioner: Boolean = false,
    val quiet: Boolean = false,
    val noMinors: Boolean = false,   // водитель не берёт пассажиров младше 18 без взрослого
    // Опции мест: «сзади максимум двое», переднее предлагается / уже обещано другому.
    val backMaxTwo: Boolean = false,
    val frontSeatAvailable: Boolean = true,
    val frontSeatTaken: Boolean = false,
    val waypoints: List<String> = emptyList(),   // остановки по пути (A→точки→B)
    val matchedStop: String? = null,   // подсказка сервера из найденной карточки, не из строки поиска
    val matchedFromStart: Boolean = false,
    val matchedDropoffStop: String? = null, val matchedToEnd: Boolean = false,
    val pickup: String = "",
    val pickupLat: Double? = null,
    val pickupLng: Double? = null,
    val receiverName: String = "",   // посылка: кому отдать
    val parcelSize: String = "",     // посылка: габарит/вес
    // С кем переписка, когда поездку открыли из вкладки «Чат» (там сервер отдаёт имя
    // собеседника). Пусто — шапка чата берёт водителя брони или роль.
    val chatPeer: String = "",
    val category: String = "regular",
    // RS-02 А/Б: версия условий рейса (шлём обратно при брони — stale даёт 409), свободные
    // места по участкам (без имён) и на участке своего запроса, цены до остановок и цена
    // участка в рублях; seatsBooked — только свои рейсы водителя.
    val termsVersion: Long = 0,
    val seatsByLeg: List<Int> = emptyList(),
    val seatsOnSegment: Int? = null,
    val seatsBooked: Int? = null,
    val stopPrices: List<StopPrice> = emptyList(),
    val segmentPrice: Int? = null,
    val driverPayMethods: List<String> = emptyList(),
    val departAtIso: String = "",
    val stopBoardingMinutes: List<Int> = emptyList(),
    val hasDeparted: Boolean = false,
    val boardingClosed: Boolean = false,
    val seatReview: com.yuldash.app.data.RideSeatReviewDto? = null,
    val canEditStopTimetable: Boolean? = null,
    val canPriceNewBookingsOnly: Boolean = false,
    val canReschedule: Boolean = false,
    val directBookingPolicyV52: Boolean = false,
    val childRestraintStock: com.yuldash.app.data.ChildRestraintCount? = null,
    val bookingTiming: com.yuldash.app.data.RideBookingTiming? = null,
    val canEditStops: Boolean? = null,
    val boardingAssistanceAvailable: Boolean = false,
    val canCloseDetourRequests: Boolean = false,
    val detourRequestsClosedAt: String? = null,
    val travelerCountAvailable: Boolean = false,
    val seriesManaged: Boolean = false,
    val hasBookings: Boolean? = null,
    val codriver: com.yuldash.app.data.RideshareCodriverDto? = null,
    val codriverCrewVersion: Long? = null,
)

internal data class PopularRoute(
    val from: String,
    val to: String,
    val minutes: String,
    val minutesBa: String? = null,
    val distance: String,
    val nearbyCount: Int,
    val label: String,
    val labelBa: String? = null
)

internal data class TrustedContact(
    val name: String,
    val relation: String,
    val phone: String,
    val notifyByDefault: Boolean,
    val id: Int = 0,
    val relationBa: String? = null
)

internal data class FrequentTrip(
    val title: String,
    val titleBa: String,
    val from: String,
    val to: String,
    val timeHint: String,
    val timeHintBa: String,
    val categoryKey: String
)

internal data class LocalRequest(
    val title: String,
    val route: String,
    val time: String,
    val passenger: String,
    val status: String,
    val price: Int = 0,
    val trustedContact: String? = null,
    val voiceUrl: String? = null,
    val serverId: Int = 0,   // id заявки на сервере → открыть её отклики (0 = локальная/без id)
    val seats: Int = 1,
    val canRequestChildRestraint: Boolean = false,
    val childSeat: Boolean = false,
    val childRestraintRequest: com.yuldash.app.data.ChildRestraintCount? = null,
    val wheelchairType: com.yuldash.app.data.RequestWheelchairType? = null,
    val wheelchair: Boolean = false,
    val wheelchairVehicleUnconfirmed: Boolean = false,
)

internal data class LocalVoiceMessage(
    val author: String,
    val transcript: String,
    val time: String,
    val audioPath: String? = null,
    val durationSec: Int = 0
)
