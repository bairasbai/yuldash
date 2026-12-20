package com.yuldash.app.data

/** Цена одного класса машины в options оценки — все цены одним запросом.
 *  `open=false` — класс есть в тарифах, но в этом городе ещё не набралось водителей. */
data class InstantClassOption(
    val category: String,
    val price: Int,
    val open: Boolean = true,
    /** Через сколько подъедет машина ИМЕННО этого класса. null = таких рядом нет либо
     *  сервер старый — тогда на карточке минут не пишем вовсе, а не показываем чужие. */
    val pickupEtaMin: Int? = null,
)

/** Что предложить, когда в выбранном классе никого. Цена — уже пересчитанная под этот класс. */
data class InstantAlternativeDto(val category: String, val price: Int, val priceDiff: Int)

/** Один класс на экране водителя: доступен ли машине, включён ли, чего не хватает,
 *  сколько водителей набралось в районе. */
data class DriverClassDto(
    val carClass: String,
    val category: String,
    val available: Boolean,
    val enabled: Boolean,
    val missing: List<String>,
    val driversHave: Int,
    val driversNeed: Int,
    val open: Boolean,
    val first: Boolean,
)

data class DriverClassesDto(
    val place: String,
    val classes: List<DriverClassDto>,
    val options: List<String>,
    val allOptions: List<String>,
    val colorOk: Boolean?,      // null = цвет не распознан, решит модератор
    val carYear: Int?,
    val seats: Int?,
)
