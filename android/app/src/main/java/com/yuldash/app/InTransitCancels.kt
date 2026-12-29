package com.yuldash.app

import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.SnapshotOwner

/**
 * Отмены в пути, которые этот вход уже видел: номер брони, машина, госномер и имя водителя —
 * без телефона. Память процесса: переживает уход на SOS и обратно и поворот экрана — а офлайн-паспорт
 * к этому моменту уже удалён, и сети на трассе может не быть. Пуш без сети сюда не смотрит: переход по
 * нему сначала спрашивает сервер (не покрыто, docs/tasks.md). Выход из аккаунта
 * стирает всё. Отзыв доступа к брони закрывает запись. Данные машины действуют до срока,
 * полученного из текущих деталей отменённой брони, даже при возврате без сети.
 */
internal object InTransitCancels {
    internal data class Access(val bookingId: Int, val owner: SnapshotOwner, val epoch: Long)
    private data class Entry(val access: Access, val car: InTransitCar?, val driverName: String)

    private val entries = HashMap<Int, Entry>()

    init {
        // Выход или другой аккаунт: машина и госномер уходят из памяти вместе с кешем ответов.
        ApiClient.onSessionReset { synchronized(this) { entries.clear() } }
    }

    fun access(bookingId: Int?, generation: Long): Access? {
        val id = bookingId ?: return null
        val owner = OfflineTripSnapshots.currentOwner()?.takeIf { it.generation == generation } ?: return null
        val epoch = OfflineTripSnapshots.gate.terminalAccessEpoch(owner, id) ?: return null
        return Access(id, owner, epoch)
    }

    @Synchronized
    fun record(bookingId: Int, owner: Long, car: InTransitCar?, driverName: String, observed: Access? = access(bookingId, owner)) {
        if (observed == null || observed != access(bookingId, owner)) return
        val old = entries[bookingId]?.takeIf { it.access == observed }
        entries[bookingId] = Entry(observed, (car ?: old?.car)?.withinWindow(), driverName.ifBlank { old?.driverName.orEmpty() })
    }

    @Synchronized
    private fun entry(bookingId: Int?, owner: Long): Entry? {
        entries.values.removeAll { it.access.owner.generation != owner }
        val id = bookingId ?: return null
        val value = entries[id] ?: return null
        if (value.access != access(id, owner)) {
            entries.remove(id)
            return null
        }
        val currentCar = value.car?.withinWindow()
        if (currentCar == value.car) return value
        return value.copy(car = currentCar).also { entries[id] = it }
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
        entries.entries.joinToString { (id, e) -> "$id@${e.access.owner.generation}:plate=${e.car?.plate?.isNotBlank() == true}" }
}
