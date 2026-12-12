package com.yuldash.app.data

import android.icu.lang.UCharacter
import org.json.JSONObject
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.ZoneId
import java.time.ZoneOffset

// HTTP домена «карауль поездку» (F13): подписка на маршрут. Вынесено из ApiClient (decisions.md,
// «Слои Android-экрана»): транспорт, сессия и обновление токена — общие, в [ApiClient.authorized].
// Функции-расширения сохраняют прежние вызовы `ApiClient.createRouteWatch(...)`.
//
// Сетевая защита: каждый запрос привязан ко входу владельца экрана (поздний ответ после смены
// аккаунта не применяется), а создание и удаление не повторяются автоматически. После потерянного ответа
// экран читает список, чтобы сверить результат перед новой попыткой.

/** Подписка на маршрут «карауль поездку» (F13). */
data class RouteWatchDto(
    val id: Int,
    val fromCity: String,
    val toCity: String,
    val direction: String,          // forward | both
    val watchDate: String? = null,  // ISO, если задан конкретный день
    val watchKind: String = "rides",
    val lastNotifiedAt: String? = null,
    val registeredPushApp: Boolean? = null,
    val registeredPushWeb: Boolean? = null,
    val quietFrom: Int? = null,
    val quietTo: Int? = null,
    val notifyOnce: Boolean? = null,
) {
    val notifiedOnce: Boolean get() = notifyOnce == true && lastNotifiedAt != null
}

internal fun RouteWatchDto.matchesRequestedNotifyMode(requested: Boolean?): Boolean =
    // Быстрая подписка принимает уже сохранённый режим. Форма просит конкретный.
    requested == null || requested == notifyOnce

private fun JSONObject.optionalString(key: String): String? =
    if (isNull(key)) null else optString(key).takeIf { it.isNotBlank() }

private fun JSONObject.optionalHour(key: String): Int? = optInt(key, -1).takeIf { it in 0..23 }

private fun JSONObject.watchId(): Int {
    val wire = get("id") as Number
    val id = wire.toInt()
    require(id > 0 && wire.toDouble() == id.toDouble())
    return id
}

private val watchZone = ZoneId.of("Asia/Yekaterinburg")
private val watchDateFormat = Regex("""(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)([Zz]|[+-]\d{2}:?\d{2})?)?""")

internal fun routeWatchPlaceKey(place: String): String = UCharacter.foldCase(place.trim(), true)

internal fun routeWatchLocalDay(iso: String): String? = watchDayInUfa(iso, ZoneOffset.UTC)

private fun watchDayInUfa(iso: String, zoneWithoutOffset: ZoneId): String? {
    val fields = watchDateFormat.matchEntire(iso)?.groupValues ?: return null
    return runCatching {
        val day = LocalDate.parse(fields[1])
        require(day.year > 0)
        if (fields[2].isEmpty()) return@runCatching day.toString()
        val zone = fields[3].takeIf(String::isNotEmpty)?.let { ZoneOffset.of(it.uppercase()) } ?: zoneWithoutOffset
        LocalDateTime.of(day, LocalTime.parse(fields[2])).atZone(zone).withZoneSameInstant(watchZone).toLocalDate().toString()
    }.getOrNull()
}

internal fun routeWatchOutcomeUnknown(failure: Throwable): Boolean {
    val status = (failure as? ApiException)?.status ?: return true
    return status == 0 || status >= 500
}

/** Подписаться на маршрут. */
suspend fun ApiClient.createRouteWatch(
    fromCity: String,
    toCity: String,
    direction: String = "forward",     // forward | both (туда-обратно)
    watchDate: String? = null,         // ISO "yyyy-MM-dd'T'HH:mm:ss" — опц. конкретный день
    expectedGeneration: Long? = null,
    notifyOnce: Boolean? = null,
): Result<Int> = authorized(
    "POST", "/route-watch",
    JSONObject()
        .put("from_city", fromCity)
        .put("to_city", toCity)
        .put("direction", direction)
        .put("watch_kind", "rides")
        .apply {
            watchDate?.takeIf { it.isNotBlank() }?.let { put("watch_date", it) }
            notifyOnce?.let { put("notify_once", it) }
        },
    owner = expectedGeneration ?: queueSessionGeneration(),
    oneShot = true,
).mapCatching {
    val confirmed = it.readRouteWatch()
    val requestedDay = watchDate?.takeIf(String::isNotBlank)?.let { requireNotNull(watchDayInUfa(it, watchZone)) }
    require(routeWatchPlaceKey(confirmed.fromCity) == routeWatchPlaceKey(fromCity) &&
        routeWatchPlaceKey(confirmed.toCity) == routeWatchPlaceKey(toCity) &&
        confirmed.direction == direction && confirmed.watchKind == "rides" &&
        confirmed.watchDate?.let(::routeWatchLocalDay) == requestedDay &&
        confirmed.matchesRequestedNotifyMode(notifyOnce))
    confirmed.id
}.onSuccess { Analytics.log("route_watch_create") }

/** Мои подписки на маршрут. */
suspend fun ApiClient.getRouteWatches(expectedGeneration: Long? = null): Result<List<RouteWatchDto>> =
    authorized("GET", "/route-watch", null, owner = expectedGeneration ?: queueSessionGeneration(),
        arrayResponse = true).mapCatching { obj ->
        val arr = obj.getJSONArray("items")
        (0 until arr.length()).map { arr.getJSONObject(it).readRouteWatch() }
    }

private fun JSONObject.readRouteWatch(): RouteWatchDto {
    val channels = optJSONObject("registered_push_channels")
    val direction = if (has("direction")) get("direction") as String else "forward"
    val kind = if (has("watch_kind")) get("watch_kind") as String else "rides"
    val date = if (isNull("watch_date")) null else get("watch_date") as String
    require(direction == "forward" || direction == "both")
    require(kind == "rides" || kind == "requests" || kind == "both")
    require(date == null || routeWatchLocalDay(date) != null)
    return RouteWatchDto(
        id = watchId(),
        fromCity = (get("from_city") as String).also { require(it.isNotBlank()) },
        toCity = (get("to_city") as String).also { require(it.isNotBlank()) },
        direction = direction,
        watchDate = date,
        watchKind = kind,
        lastNotifiedAt = optionalString("last_notified_at"),
        registeredPushApp = channels?.takeUnless { it.isNull("app") }?.optBoolean("app"),
        registeredPushWeb = channels?.takeUnless { it.isNull("web") }?.optBoolean("web"),
        quietFrom = optionalHour("quiet_from"),
        quietTo = optionalHour("quiet_to"),
        notifyOnce = if (isNull("notify_once")) null else get("notify_once") as Boolean,
    )
}

/** Отписаться от маршрута. */
suspend fun ApiClient.deleteRouteWatch(id: Int, expectedGeneration: Long? = null): Result<Unit> =
    authorized("DELETE", "/route-watch/$id", null, owner = expectedGeneration ?: queueSessionGeneration(), oneShot = true)
        .mapCatching { require(it.opt("ok") == true) }
