package com.yuldash.app.data

import android.content.Context
import android.content.SharedPreferences
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

internal fun JSONObject.withPassengerTaxiOrderDetails(
    maxPriceKop: Int,
    options: List<String>,
    comment: String,
    entrance: String,
    forName: String,
    forPhone: String,
    womenOnly: Boolean,
    paymentMethod: String,
): JSONObject = apply {
    put("max_price_kop", maxPriceKop)
    if (options.isNotEmpty()) put("options", JSONArray(options))
    if (comment.isNotBlank()) put("comment", comment.take(300))
    if (entrance.isNotBlank()) put("entrance", entrance.take(60))
    if (forName.isNotBlank()) put("for_name", forName.take(120))
    if (forPhone.isNotBlank()) put("for_phone", forPhone.take(32))
    if (womenOnly) put("women_only", true)
    if (paymentMethod.isNotBlank()) put("payment_method", paymentMethod)
}

internal fun taxiOrderBeforeSend(
    path: String,
    generation: Long,
    quoteIsFresh: (() -> Boolean)?,
): (() -> Unit)? {
    if (path != "/instant/orders/attempt/v2" && path != "/instant/scheduled/v2") return null
    return {
        ApiClient.testTrace?.invoke("перед отправкой POST $path")
        val fresh = quoteIsFresh?.invoke() != false
        if (!ApiClient.isCurrentSession(generation)) throw TaxiOrderSessionChangedException()
        if (!fresh) throw TaxiQuoteExpiredException()
    }
}

/** Один незавершённый запрос на аккаунт. Адреса, токены и тело заказа не пишутся. */
internal object TaxiOrderAttempt {
    class Unresolved(cause: Exception) : Exception(cause)
    private val storageLock = Any()
    private var sessionMutex: Pair<Long, Mutex>? = null

    // Новая сессия не ждёт сетевого ответа старой. Запоздалый вызов
    // не может заменить блокировку уже работающей сессии.
    private fun mutexFor(generation: Long): Mutex = synchronized(storageLock) {
        check(generation == ApiClient.queueSessionGeneration())
        sessionMutex?.takeIf { it.first == generation }?.second
            ?: Mutex().also { sessionMutex = generation to it }
    }

    // Выход меняет поколение до очистки. Запоздалая запись под тем же
    // монитором увидит старое поколение либо будет стёрта после записи.
    fun clearOnLogout(context: Context) = synchronized(storageLock) {
        context.getSharedPreferences("taxi_attempt_v1", Context.MODE_PRIVATE).edit().clear().apply()
    }

    // Передача результата холодному старту или сетевой корутине ещё не означает показ.
    class Delivery(val order: InstantOrderDto, val acknowledge: suspend () -> Unit = {})

    private fun delivery(marker: Marker, id: String, order: InstantOrderDto) = Delivery(order) {
        guarded {
            mutexFor(marker.generation).withLock {
                if (marker.read() == id) marker.write(null)
            }
        }
        Unit
    }
    private class Marker(context: Context, val generation: Long) {
        val owner = checkNotNull(ApiClient.myUserId())
        val base = ApiClient.apiBase()
        private val key = UUID.nameUUIDFromBytes("$base/$owner".toByteArray()).toString()
        private val store: SharedPreferences = context.getSharedPreferences("taxi_attempt_v1", Context.MODE_PRIVATE)
        fun current() {
            check(ApiClient.isCurrentSession(generation) && owner == ApiClient.myUserId() && base == ApiClient.apiBase())
        }
        fun read(): String? = synchronized(storageLock) {
            current()
            store.getString(key, null)
        }
        fun write(value: String?) = synchronized(storageLock) {
            current()
            check(store.edit().putString(key, value).commit())
        }
        fun verified(order: InstantOrderDto, expected: Int = order.id): InstantOrderDto {
            current()
            check(order.id > 0 && order.id == expected && order.role == "passenger")
            check(order.passengerId == null || order.passengerId == owner)
            check(order.isActive || order.isSearching || order.isTerminal)
            return order
        }

        // Закрытие останавливает запоздалый POST. Уже созданный заказ остаётся в силе.
        suspend fun resolve(id: String): Delivery? {
            current()
            val reply = ApiClient.taxiAttemptPost("/instant/orders/close-attempt/v1",
                JSONObject().put("request_key", id), generation).getOrThrow()
            val result = when (reply.getString("status")) {
                "committed" -> {
                    val orderId = reply.getInt("order_id")
                    check(orderId > 0)
                    verified(ApiClient.getInstantOrder(orderId, generation).getOrThrow(), orderId)
                }
                "closed" -> {
                    check(reply.has("order_id") && reply.isNull("order_id"))
                    null
                }
                else -> error("Unexpected taxi attempt state")
            }
            if (result == null) write(null)
            return result?.let { delivery(this, id, it) }
        }

        suspend fun resolveFromButton(id: String): Delivery? = try {
            resolve(id)
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (failure: Exception) {
            throw Unresolved(failure)
        }
    }

    private suspend fun <T> guarded(action: suspend () -> T): Result<T> = try {
        Result.success(withContext(Dispatchers.IO) { action() })
    } catch (cancel: CancellationException) {
        throw cancel
    } catch (failure: Exception) {
        Result.failure(failure)
    }

    suspend fun restore(context: Context?, generation: Long): Result<Delivery?> = guarded {
        mutexFor(generation).withLock {
            if (ApiClient.myUserId() != null) {
                val marker = Marker(checkNotNull(context), generation)
                marker.read()?.let { marker.resolve(it) }?.let { return@withLock it }
            }
            ApiClient.getMyInstantOrders(limit = 5, expectedGeneration = generation, activeFirst = true)
                .getOrThrow().firstOrNull { it.isActive || it.isSearching || it.isWaitingQueue }?.let { Delivery(it) }
        }
    }

    suspend fun send(
        context: Context?,
        generation: Long,
        body: JSONObject,
        quoteIsFresh: (() -> Boolean)?,
    ): Result<Delivery> = guarded {
        val lock = mutexFor(generation)
        check(lock.tryLock())
        try {
            val marker = Marker(checkNotNull(context), generation)
            val pending = marker.read()
            if (pending != null) return@guarded checkNotNull(marker.resolveFromButton(pending))
            val id = UUID.randomUUID().toString()
            marker.write(id)
            val result = ApiClient.taxiAttemptPost("/instant/orders/attempt/v2",
                body.put("request_key", id), generation, quoteIsFresh = quoteIsFresh)
                .mapCatching { marker.verified(it.toInstantOrderSnapshot()) }
            val order = result.getOrElse { cause ->
                if (cause is CancellationException) throw cause
                if (cause is TaxiOrderBeforeSendException) {
                    // Маркер сменившейся сессии доступен её владельцу при восстановлении.
                    if (cause is TaxiQuoteExpiredException && marker.read() == id) marker.write(null)
                    throw cause
                }
                if (cause is ApiException && cause.status == 409 && cause.detailCode == "price_changed") {
                    marker.write(null)
                    throw cause
                }
                return@guarded marker.resolveFromButton(id) ?: throw cause
            }
            Analytics.log("instant_order_create")
            delivery(marker, id, order)
        } finally {
            lock.unlock()
        }
    }
}
