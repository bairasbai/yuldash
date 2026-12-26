package com.yuldash.app.data

import org.json.JSONArray
import org.json.JSONObject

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

internal fun JSONObject.toDriverClassesDto(): DriverClassesDto {
    val arr = optJSONArray("classes") ?: JSONArray()
    val opts = optJSONArray("options") ?: JSONArray()
    val all = optJSONArray("all_options") ?: JSONArray()
    val car = optJSONObject("car")
    return DriverClassesDto(
        place = optString("place"),
        classes = (0 until arr.length()).map { i ->
            val c = arr.getJSONObject(i)
            val miss = c.optJSONArray("missing") ?: JSONArray()
            DriverClassDto(
                carClass = c.optString("car_class"),
                category = c.optString("category"),
                available = c.optBoolean("available"),
                enabled = c.optBoolean("enabled"),
                missing = (0 until miss.length()).map { m -> miss.optString(m) },
                driversHave = c.optInt("drivers_have"),
                driversNeed = c.optInt("drivers_need"),
                open = c.optBoolean("open", true),
                first = c.optBoolean("first"),
            )
        },
        options = (0 until opts.length()).map { opts.optString(it) },
        allOptions = (0 until all.length()).map { all.optString(it) },
        colorOk = car?.let { if (it.isNull("color_ok")) null else it.optBoolean("color_ok") },
        carYear = car?.let { if (it.isNull("year")) null else it.optInt("year") },
        seats = car?.let { if (it.isNull("seats")) null else it.optInt("seats") },
    )
}

internal fun JSONObject.toInstantAlternatives(): Pair<Int, List<InstantAlternativeDto>> {
    val options = optJSONArray("options") ?: JSONArray()
    return optInt("after_sec", 20) to (0 until options.length()).map { index ->
        val option = options.getJSONObject(index)
        InstantAlternativeDto(
            category = option.optString("category"),
            price = option.optInt("price"),
            priceDiff = option.optInt("price_diff"),
        )
    }
}
