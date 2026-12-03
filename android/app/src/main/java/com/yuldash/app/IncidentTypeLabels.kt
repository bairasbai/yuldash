package com.yuldash.app

import androidx.compose.runtime.Composable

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

@Composable
internal fun incidentTypeLabel(key: String): String =
    (incidentTypesRide + incidentTypesParcel + overbookingIncident).firstOrNull { it.key == key }
        ?.let { appText(it.ru, it.ba) }
        ?: appText("Спор", "Бәхәс")
