package com.yuldash.app

/** Отказ скрывает версию, а неизвестный исход разрешает только новый опрос. */
internal class TaxiOfferDeclineState {
    var current: Pair<Int, String?>? = null
        private set
    var pollRevision: Long = 0
        private set

    fun begin(version: Pair<Int, String?>): Pair<Int, String?> {
        current = version
        pollRevision++
        return version
    }

    fun clear() {
        if (current == null) return
        current = null
        pollRevision++
    }

    fun failed(version: Pair<Int, String?>, status: Int?) {
        if (current === version && (status == null || status <= 0 || status == 408 || status == 429 || status >= 500)) {
            clear()
        }
    }
}
