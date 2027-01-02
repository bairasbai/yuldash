package com.yuldash.app

import androidx.compose.runtime.Composable
import com.yuldash.app.data.IncidentDto

// Типы споров — ровно те, что принимает сервер (safety_logic.INCIDENT_TYPES).
// Неизвестный тип он отвергнет, поэтому список здесь и там должен совпадать.
internal data class IncidentTypeUi(val key: String, val ru: String, val ba: String)

internal val overbookingIncident = IncidentTypeUi(
    "rideshare_overbooking", "Не хватило места по подтверждённой брони", "Раҫланған бронь буйынса урын етмәне",
)

internal val incidentTypesRide = listOf(
    IncidentTypeUi("rude", "Нагрубили", "Ҡупал һөйләште"),
    IncidentTypeUi("unsafe", "Опасная езда", "Хәүефле йөрөтөү"),
    IncidentTypeUi("non_payment", "Не заплатили", "Түләмәнеләр"),
    IncidentTypeUi("overcharge", "Взяли больше договорённого", "Килешкәндән артыҡ алдылар"),
    IncidentTypeUi("route_detour", "Повезли не той дорогой", "Икенсе юлдан алып барҙылар"),
    IncidentTypeUi("passenger_no_show", "Пассажир не вышел", "Юлаусы сыҡманы"),
    IncidentTypeUi("driver_no_show", "Водитель не приехал", "Водитель килмәне"),
    IncidentTypeUi("harassment", "Приставания, угрозы", "Бәйләнеү, янау"),
    IncidentTypeUi("rules_violation", "Нарушение правил", "Ҡағиҙәләрҙе боҙоу"),
)

// Типы по доставке — заведены на сервере и теперь достижимы (у спора появилась привязка к посылке).
internal val incidentTypesParcel = listOf(
    IncidentTypeUi("parcel_damage", "Посылку повредили", "Бандеролде боҙғандар"),
    IncidentTypeUi("parcel_lost", "Посылка пропала", "Бандероль юғалған"),
    IncidentTypeUi("parcel_delay", "Сильно опоздали", "Бик һуңланылар"),
    IncidentTypeUi("recipient_absent", "Получателя не было", "Алыусы юҡ ине"),
    IncidentTypeUi("wrong_contents", "Внутри не то", "Эсендә башҡа нәмә"),
)

internal const val AGREED_DETOUR_INCIDENT_TYPE = "rideshare_agreed_detour"
internal const val TAXI_PAYMENT_DISPUTE_TYPE = "taxi_payment_dispute"
internal const val DETOUR_VIOLATION_CONFIRMED = "detour_violation_confirmed"
private const val DRIVER_DISRUPTION_TYPE = "rideshare_driver_disruption"
internal const val DRIVER_DISRUPTION_CONFIRMED = "late_disruption_confirmed"

internal val IncidentDto.isDriverDisruption: Boolean get() = type == DRIVER_DISRUPTION_TYPE
internal val IncidentDto.isSystemIncident: Boolean get() = reporterRole == "system"

@Composable
internal fun taxiPaymentCaseNotice(): String = appText(
    "Опиши, что произошло с оплатой. Текст увидит второй участник. Не указывай банковские реквизиты.",
    "Түләү менән нимә булғанын яҙ. Тексты икенсе ҡатнашыусы күрәсәк. Банк реквизиттарын яҙма.",
)

@Composable
internal fun incidentSystemSourceLabel(): String = appText("Случай зарегистрировал Юлдаш", "Осраҡты Юлдаш теркәгән")

@Composable
internal fun driverDisruptionResolutionLabel(resolution: String): String = when (resolution) {
    DRIVER_DISRUPTION_CONFIRMED -> appText("Срыв подтверждён", "Һуңлап кире алыу раҫланды")
    "dismissed" -> appText("Срыв не засчитан", "Һуңлап кире алыу иҫәпкә алынманы")
    else -> appText("Решение принято", "Ҡарар ҡабул ителде")
}

@Composable
internal fun detourCaseResolutionLabel(resolution: String): String = when (resolution) {
    DETOUR_VIOLATION_CONFIRMED -> appText("Нарушение подтверждено", "Ҡағиҙә боҙолоуы раҫланды")
    "dismissed" -> appText("Нарушение не подтвердилось", "Ҡағиҙә боҙолоуы раҫланманы")
    else -> appText("Решение принято", "Ҡарар ҡабул ителде")
}

@Composable
internal fun incidentTypeLabel(key: String): String = when (key) {
    "taxi_boarding_dispute" -> appText("Ошибочная отметка посадки", "Ултырыу яңылыш билдәләнгән")
    TAXI_PAYMENT_DISPUTE_TYPE -> appText("Спор об оплате", "Түләү буйынса бәхәс")
    CHILD_RESTRAINT_INCIDENT_TYPE -> childRestraintIncidentLabel()
    DRIVER_DISRUPTION_TYPE -> appText("Поздняя отмена водителем", "Йөрөтөүсе һуңлап кире алған")
    AGREED_DETOUR_INCIDENT_TYPE -> appText("Проверка согласованного заезда", "Килешелгән өҫтәмә инеүҙе тикшереү")
    else -> (incidentTypesRide + incidentTypesParcel + overbookingIncident).firstOrNull { it.key == key }
        ?.let { appText(it.ru, it.ba) }
        ?: appText("Спор", "Бәхәс")
}
