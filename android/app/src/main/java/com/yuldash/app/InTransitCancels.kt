package com.yuldash.app

import com.yuldash.app.data.ApiClient

/**
 * Отмены в пути, которые этот вход уже видел: номер брони, машина, госномер и имя водителя —
 * без телефона. Память процесса: переживает уход на SOS и обратно и поворот экрана — а офлайн-паспорт
 * к этому моменту уже удалён, и сети на трассе может не быть. Пуш без сети сюда не смотрит: переход по
 * нему сначала спрашивает сервер (не покрыто, docs/tasks.md). Выход из аккаунта
 * стирает всё; запись чужого входа (другое поколение сессии) не видна и стирается при первом же обращении.
 */
internal object InTransitCancels {
    private data class Entry(val owner: Long, val car: InTransitCar?, val driverName: String)

    private val entries = HashMap<Int, Entry>()

    init {
        // Выход или другой аккаунт: машина и госномер уходят из памяти вместе с кешем ответов.
        ApiClient.onSessionReset { synchronized(this) { entries.clear() } }
    }

    @Synchronized
    fun record(bookingId: Int, owner: Long, car: InTransitCar?, driverName: String) {
        val old = entries[bookingId]?.takeIf { it.owner == owner }
        entries[bookingId] = Entry(owner, car?.takeIf { it.known } ?: old?.car, driverName.ifBlank { old?.driverName.orEmpty() })
    }

    @Synchronized
    private fun entry(bookingId: Int?, owner: Long): Entry? {
        entries.values.removeAll { it.owner != owner }
        return if (bookingId == null) null else entries[bookingId]
    }

    /** Подсказка экрану поездки: отменённая в пути бронь пассажира — экран помощи сразу, без опроса. */
    fun hint(bookingId: Int?, owner: Long): ActiveTripTerminalHint? =
        entry(bookingId, owner)?.let { knownTerminalTripHint(bookingId, "cancelled", "passenger", inTransit = true) }

    fun restoreInto(bookingId: Int?, owner: Long, state: CancelledInTransitState) {
        entry(bookingId, owner)?.let { state.restore(it.car, it.driverName) }
    }

    @Synchronized
    internal fun clearForTest() {
        entries.clear()
    }

    /** Для сообщений тестов: что помнит процесс (номер брони, вход, есть ли госномер) — без самих данных. */
    @Synchronized
    internal fun describeForTest(): String =
        entries.entries.joinToString { (id, e) -> "$id@${e.owner}:plate=${e.car?.plate?.isNotBlank() == true}" }
}
