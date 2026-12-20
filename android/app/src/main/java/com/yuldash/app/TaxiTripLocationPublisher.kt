package com.yuldash.app

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.SystemClock
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.yandex.mapkit.geometry.Point
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.InstantLocationSocket
import java.util.concurrent.TimeUnit
import kotlin.math.abs
import kotlin.math.atan2

private const val TaxiTrackIntervalMs = 5_000L
private val TaxiTrackMaxAgeNanos = TimeUnit.SECONDS.toNanos(15)

private data class TaxiTrackSample(val fix: TaxiLocationFix, val measuredNanos: Long)

private class TaxiTrackHistory {
    var sent: TaxiTrackSample? = null
    var sentAtMs = 0L
}

internal fun Context.hasPreciseTaxiLocation(): Boolean =
    ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION) ==
        PackageManager.PERMISSION_GRANTED

private fun taxiTrackBearing(current: TaxiLocationFix, previous: Point?): Double? {
    current.headingDegrees?.let { return it.toDouble() }
    if (previous == null) return null
    val point = current.point
    val latDelta = point.latitude - previous.latitude
    val lngDelta = point.longitude - previous.longitude
    if (abs(latDelta) + abs(lngDelta) < 0.00005) return null
    return (Math.toDegrees(atan2(lngDelta * Math.cos(Math.toRadians(point.latitude)), latDelta)) + 360) % 360
}

/** В общий трек водителя попадают только свежие измерения при действующем точном разрешении. */
@Composable
internal fun rememberTaxiTripLocationPublisher(
    orderId: Int,
    active: Boolean,
    onTerminated: () -> Unit,
): (TaxiLocationFix?, Long) -> Unit {
    val context = LocalContext.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val currentGeneration by ApiClient.sessionChanges.collectAsState()
    val ownerGeneration = remember(orderId) { ApiClient.queueSessionGeneration() }
    var preciseSince by remember(context, lifecycle) {
        mutableStateOf(SystemClock.elapsedRealtimeNanos().takeIf { context.hasPreciseTaxiLocation() })
    }
    DisposableEffect(context, lifecycle) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) {
                preciseSince = SystemClock.elapsedRealtimeNanos().takeIf { context.hasPreciseTaxiLocation() }
            }
        }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer) }
    }

    val permissionSince = preciseSince
    val canTrack = active && permissionSince != null && ownerGeneration == currentGeneration
    val trackingSince = remember(orderId, ownerGeneration, canTrack, permissionSince) {
        SystemClock.elapsedRealtimeNanos()
    }
    val history = remember(orderId, ownerGeneration, trackingSince) { TaxiTrackHistory() }
    var sample by remember(history) { mutableStateOf<TaxiTrackSample?>(null) }
    var connected by remember(orderId, ownerGeneration, canTrack) { mutableStateOf(false) }
    var socket by remember(orderId, ownerGeneration, canTrack) { mutableStateOf<InstantLocationSocket?>(null) }

    DisposableEffect(orderId, ownerGeneration, canTrack) {
        if (!canTrack || !context.hasPreciseTaxiLocation() || !ApiClient.isCurrentSession(ownerGeneration)) {
            return@DisposableEffect onDispose {}
        }
        val tracking = InstantLocationSocket(
            orderId,
            onPeer = {},
            onConnected = { connected = it },
            onTerminated = onTerminated,
            ownerGeneration = ownerGeneration,
        )
        socket = tracking
        tracking.connect()
        onDispose {
            tracking.close()
            connected = false
            socket = null
        }
    }

    LaunchedEffect(sample, connected, permissionSince) {
        val reading = sample ?: return@LaunchedEffect
        if (!connected || permissionSince == null || preciseSince != permissionSince) return@LaunchedEffect
        val previous = history.sent
        val now = SystemClock.elapsedRealtime()
        if (previous != null && (reading.measuredNanos <= previous.measuredNanos ||
                now - history.sentAtMs < TaxiTrackIntervalMs)
        ) return@LaunchedEffect
        val point = reading.fix.point
        val sent = socket?.sendLoc(
            point.latitude, point.longitude, taxiTrackBearing(reading.fix, previous?.fix?.point),
        ) {
            if (!context.hasPreciseTaxiLocation()) {
                preciseSince = null
                false
            } else {
                preciseSince == permissionSince && reading.measuredNanos >= trackingSince &&
                    SystemClock.elapsedRealtimeNanos() - reading.measuredNanos in 0L..TaxiTrackMaxAgeNanos
            }
        }
        if (sent == true) {
            history.sent = reading
            history.sentAtMs = now
        }
    }

    return onLocation@{ fix, measuredNanos ->
        if (fix == null || !context.hasPreciseTaxiLocation()) {
            preciseSince = null
            return@onLocation
        }
        val previous = sample
        if (canTrack && preciseSince == permissionSince &&
            ApiClient.isCurrentSession(ownerGeneration) && measuredNanos >= trackingSince &&
            (previous == null || measuredNanos > previous.measuredNanos)
        ) {
            sample = TaxiTrackSample(fix, measuredNanos)
        }
    }
}
