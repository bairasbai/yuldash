package com.yuldash.app.data

import android.os.SystemClock
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue

/**
 * Мост между foreground-сервисом стриминга позиции (TripLocationService) и UI карты.
 * Сервис пишет сюда позицию ДРУГОГО участника поездки; MapScreen читает → рисует маркер-машину.
 * Singleton-объект: переживает смену экранов, не зависит от жизненного цикла Compose.
 */
object TripLocationBus {
    internal data class Scope(val bookingId: Int, val session: Long, val driver: Boolean)

    internal var landmarkNeededFor by mutableStateOf<Scope?>(null)
    var rideShareActive by mutableStateOf(false)
    internal var driverBookingClosed: ((Int) -> Unit)? = null
    private var lastPeer by mutableStateOf<LocationSocket.Peer?>(null)
    var peer: LocationSocket.Peer?
        get() = lastPeer?.takeUnless { point ->
            point.expiresAtElapsedMs?.let { SystemClock.elapsedRealtime() >= it } == true
        }
        set(value) { lastPeer = value }
    var bookingId: Int? = null                                // бронь, по которой идёт стрим (UI-гейт)
}
