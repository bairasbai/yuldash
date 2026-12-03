package com.yuldash.app

/** F12: параметры мягкой проверки «доехал?». Момент проверки = расчётная ETA маршрута
 *  (расстояние по прямой / средняя скорость) + запас. Скорость консервативная (со стопами и
 *  трафиком), запас щедрый — чтобы НЕ спросить «доехал?» посреди длинной межгородской поездки
 *  и не потревожить близкого зря. Нет координат маршрута → фолбэк (3 ч). */
internal const val ARRIVAL_CHECK_FALLBACK_MS = 3L * 60 * 60_000L   // нет ETA → щедрый фолбэк
private const val ARRIVAL_CHECK_GRACE_MS = 45L * 60_000L          // запас после расчётного прибытия
private const val ARRIVAL_ASSUMED_KMH = 45.0                      // консервативная средняя скорость

/** Через сколько после выезда будить проверку «доехал?»: расчётное время в пути (haversine/скорость)
 *  + запас. Нет полных координат → фолбэк. Никаких сетевых вызовов — считаем локально. */
internal fun arrivalCheckAfterMs(fromLat: Double?, fromLng: Double?, toLat: Double?, toLng: Double?): Long {
    if (fromLat == null || fromLng == null || toLat == null || toLng == null) return ARRIVAL_CHECK_FALLBACK_MS
    val r = 6371.0
    val dLat = Math.toRadians(toLat - fromLat)
    val dLon = Math.toRadians(toLng - fromLng)
    val h = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
        Math.cos(Math.toRadians(fromLat)) * Math.cos(Math.toRadians(toLat)) * Math.sin(dLon / 2) * Math.sin(dLon / 2)
    val km = 2 * r * Math.asin(Math.min(1.0, Math.sqrt(h)))
    if (km <= 0.0) return ARRIVAL_CHECK_FALLBACK_MS
    val travelMs = (km / ARRIVAL_ASSUMED_KMH * 3_600_000.0).toLong()
    return travelMs + ARRIVAL_CHECK_GRACE_MS
}

/** Момент времени → ISO С ЧАСОВЫМ ПОЯСОМ («2026-08-05T10:00:00+05:00») для отправки на сервер.
 *
 *  Единственный правильный способ назвать серверу время: без пояса он вынужден догадываться,
 *  а догадка была неверной — уфимские часы принимались за UTC, и поездка «уезжала» на 5 часов
 *  (разбор №2, 2026-08-03). Такси-предзаказ так делал с самого начала, попутка и заявка — нет;
 *  теперь во всём приложении одно правило. */
internal fun isoWithOffset(ms: Long): String =
    java.time.OffsetDateTime.ofInstant(java.time.Instant.ofEpochMilli(ms), java.time.ZoneId.systemDefault())
        .withNano(0).toString()

/** Желательное время обычной заявки из нативного календаря в часовом поясе устройства. */
internal fun passengerRequestDepartureIso(value: String): String? {
    if (value.isBlank()) return null
    val format = java.text.SimpleDateFormat("dd.MM.yyyy, HH:mm", java.util.Locale.US).apply { isLenient = false }
    return runCatching { format.parse(value)?.time }.getOrNull()?.let(::isoWithOffset)
}

/** ISO выезда (UTC-наивный с сервера) → epoch millis. Терпимо к 'Z'/смещению/долям секунды. */
internal fun parseIsoUtcMillis(iso: String): Long? = try {
    // Если пояс указан явно — верим ему, а не соглашению. Раньше «+05:00» просто отрезался,
    // и время сдвигалось на этот же пояс. Сервер такие строки не шлёт, но клиент их теперь
    // ФОРМИРУЕТ (isoWithOffset), и однажды они вернутся эхом — пусть читается правильно.
    runCatching { java.time.OffsetDateTime.parse(iso).toInstant().toEpochMilli() }.getOrElse {
        val s = iso.substringBefore('.').substringBefore('+').removeSuffix("Z").take(19)
        val fmt = java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", java.util.Locale.US)
        fmt.timeZone = java.util.TimeZone.getTimeZone("UTC")
        fmt.parse(s)?.time
    }
} catch (e: Exception) {
    null
}
