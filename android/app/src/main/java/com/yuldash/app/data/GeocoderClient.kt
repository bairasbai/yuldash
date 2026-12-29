package com.yuldash.app.data

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject

/** Найденный адрес: подпись + координаты. */
data class GeoHit(val title: String, val lat: Double, val lon: Double)

internal fun isValidGeoPoint(lat: Double, lng: Double): Boolean =
    lat in -90.0..90.0 && lng in -180.0..180.0

private fun JSONObject.geocodeTitle(): String? =
    optNullableString("title")?.takeIf { opt("title") is String }

/**
 * Поиск адресов для полей «Откуда/Куда».
 * Ходим на НАШ бэкенд `/geocode` — ключ Яндекс.Геокодера живёт на сервере, не в APK
 * (раньше клиент слал ключ прямо в URL Яндекса → извлекался из трафика/декомпиляции).
 */
object GeocoderClient {
    // LRU-кеш по запросу: при наборе «Уфа» (У→Уф→Уфа) и повторных полях не дёргаем сеть заново.
    private const val CACHE_MAX = 64
    private val cache = object : LinkedHashMap<String, List<GeoHit>>(16, 0.75f, true) {
        override fun removeEldestEntry(eldest: Map.Entry<String, List<GeoHit>>) = size > CACHE_MAX
    }

    /**
     * Поиск, который честно различает ДВА разных «пусто»:
     *  • success(emptyList()) — спросили и правда ничего не нашли;
     *  • failure(...)         — спросить не смогли (нет сети, сервер молчит, лифт/подвал).
     * Раньше оба случая возвращали пустой список, и человеку с ПРАВИЛЬНЫМ адресом уверенно
     * писали «Такого адреса не нашли» — экран врал вместо «нет связи, повторить?».
     */
    suspend fun suggestResult(query: String, expectedGeneration: Long? = null): Result<List<GeoHit>> = withContext(Dispatchers.IO) {
        val q = query.trim()
        if (q.length < 2) return@withContext Result.success(emptyList())
        synchronized(cache) { cache[q] }?.let { return@withContext Result.success(it) }
        // Запрос идёт через ApiClient.geocode — то есть С ТОКЕНОМ и с авто-обновлением сессии.
        // Раньше соединение открывалось здесь напрямую, без заголовка Authorization, а сервер
        // авторизацию требует: подсказки адреса не работали НИГДЕ — ни в такси, ни в посылках,
        // ни в «моих адресах». Человек вводил правильный адрес и получал «не нашли»
        // (аудит 2026-08-07).
        ApiClient.geocode(q, expectedGeneration = expectedGeneration).mapCatching { obj ->
            val items = obj.getJSONArray("items")
            val hits = (0 until items.length()).mapNotNull { i ->
                val o = items.optJSONObject(i) ?: return@mapNotNull null
                val title = o.geocodeTitle() ?: return@mapNotNull null
                val lat = o.optDouble("lat")
                val lon = o.optDouble("lon")
                if (isValidGeoPoint(lat, lon)) GeoHit(title, lat, lon) else null
            }
            check(items.length() == 0 || hits.isNotEmpty()) {
                "Geocoding response contains no valid locations"
            }
            synchronized(cache) { cache[q] = hits }
            hits
        }
    }

    /**
     * Короткий вход для мест, где сбой и «не нашли» равноценны (одна подсказка в фоне,
     * разбор города при отправке формы). Экранам с полем адреса нужен suggestResult.
     */
    suspend fun suggest(query: String): List<GeoHit> = suggestResult(query).getOrDefault(emptyList())

    /**
     * Как называется место с такими координатами. Пустая строка — не смогли узнать.
     *
     * Зовётся, когда точку ставят пином на карте. Пустой ответ здесь не ошибка и не повод
     * ломать заказ: остаётся прежнее «Точка на карте», координаты у водителя всё равно есть.
     * Сеть в деревне пропадает, а уехать человеку надо сейчас.
     */
    suspend fun addressAt(lat: Double, lng: Double): String = withContext(Dispatchers.IO) {
        if (!isValidGeoPoint(lat, lng)) return@withContext ""
        ApiClient.geocodeReverse(lat, lng)
            .map { it.geocodeTitle().orEmpty() }
            .getOrDefault("")
    }
}
