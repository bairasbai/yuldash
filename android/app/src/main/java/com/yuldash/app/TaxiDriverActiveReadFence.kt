package com.yuldash.app

/** Orders successful reads and retires outstanding reads when a local update is published.
 *  Kept on the Compose thread. Failed reads do not hide an earlier useful response. */
internal class TaxiDriverActiveReadFence {
    private var issued = 0L
    private var applied = 0L

    fun beginRead(): Long = ++issued

    fun acceptRead(sequence: Long): Boolean {
        if (sequence <= applied) return false
        applied = sequence
        return true
    }

    fun publishLocalUpdate() {
        applied = issued
    }
}
