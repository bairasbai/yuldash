package com.yuldash.app

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationManager
import android.os.SystemClock
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.platform.LocalContext
import androidx.core.content.ContextCompat
import androidx.core.location.LocationCompat
import com.yandex.mapkit.geometry.Point
import com.yuldash.app.data.TaxiArrivalFix

/** Живёт только в рамках активного назначения. Последняя известная точка карты сюда не попадает. */
internal class TaxiArrivalLocation {
    private val since = SystemClock.elapsedRealtimeNanos()
    var fix: TaxiArrivalFix? = null
        private set

    fun update(location: Location?) {
        if (location == null) {
            fix = null
            return
        }
        if (location.provider != LocationManager.GPS_PROVIDER || LocationCompat.isMock(location) ||
            location.elapsedRealtimeNanos < since || location.elapsedRealtimeNanos <= (fix?.measuredNanos ?: 0L) ||
            !location.hasAccuracy() || !location.accuracy.isFinite() || location.accuracy <= 0f
        ) return
        val sample = TaxiArrivalFix(location.latitude, location.longitude, location.time, location.elapsedRealtimeNanos)
        if (sample.isFresh()) fix = sample
    }
}

/** GPS-фикс для умной метки: координаты, реальная погрешность и курс только при движении. */
@Composable
internal fun rememberMyLocationFix(
    active: Boolean = true,
    stationary: Boolean = false,
    arrival: TaxiArrivalLocation? = null,
    onLiveFix: ((TaxiLocationFix?, Long) -> Unit)? = null,
): State<TaxiLocationFix?> {
    val context = LocalContext.current
    val precise = context.hasPreciseTaxiLocation()
    val granted = precise ||
        ContextCompat.checkSelfPermission(context, Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED
    val liveSink by rememberUpdatedState(onLiveFix)
    val state = remember {
        mutableStateOf<TaxiLocationFix?>(
            LocationPrefs.lastLat?.let { la ->
                LocationPrefs.lastLng?.let { lo -> TaxiLocationFix(Point(la, lo), null, null) }
            },
        )
    }
    // Разрешение может быть выдано, пока экран уже открыт. Поэтому оно — ключ эффекта:
    // после системного диалога GPS-listener запускается сразу, без перезапуска экрана.
    DisposableEffect(active, granted, precise, stationary, arrival) {
        if (!active) return@DisposableEffect onDispose { }
        if (!precise) {
            arrival?.update(null)
            state.value = state.value?.copy(measuredNanos = 0L)
            liveSink?.invoke(null, 0L)
        }
        if (!granted) return@DisposableEffect onDispose { }
        val requiredPermission = if (precise) Manifest.permission.ACCESS_FINE_LOCATION else Manifest.permission.ACCESS_COARSE_LOCATION
        var registered = true
        val lm = context.getSystemService(Context.LOCATION_SERVICE) as android.location.LocationManager
        val sensorManager = context.getSystemService(Context.SENSOR_SERVICE) as android.hardware.SensorManager
        val rotationSensor = sensorManager.getDefaultSensor(android.hardware.Sensor.TYPE_ROTATION_VECTOR)
        var latestDeviceHeading: Float? = state.value?.deviceHeadingDegrees
        val rotationMatrix = FloatArray(9)
        val orientation = FloatArray(3)
        val compassListener = object : android.hardware.SensorEventListener {
            override fun onSensorChanged(event: android.hardware.SensorEvent) {
                if (event.sensor.type != android.hardware.Sensor.TYPE_ROTATION_VECTOR) return
                android.hardware.SensorManager.getRotationMatrixFromVector(rotationMatrix, event.values)
                android.hardware.SensorManager.getOrientation(rotationMatrix, orientation)
                val measured = Math.toDegrees(orientation[0].toDouble()).toFloat()
                latestDeviceHeading = smoothTaxiCompassHeading(latestDeviceHeading, measured)
                state.value = state.value?.copy(deviceHeadingDegrees = latestDeviceHeading)
            }

            override fun onAccuracyChanged(sensor: android.hardware.Sensor?, accuracy: Int) {
                if (accuracy == android.hardware.SensorManager.SENSOR_STATUS_UNRELIABLE) {
                    latestDeviceHeading = null
                    state.value = state.value?.copy(deviceHeadingDegrees = null)
                }
            }
        }
        if (rotationSensor != null) {
            sensorManager.registerListener(
                compassListener,
                rotationSensor,
                android.hardware.SensorManager.SENSOR_DELAY_UI,
            )
        }
        val listener = object : android.location.LocationListener {
            private var lastTrackGps: Location? = null
            override fun onLocationChanged(loc: android.location.Location) = updateLocation(loc, live = true)

            fun updateLocation(loc: android.location.Location, live: Boolean) {
                if (!registered) return
                if (ContextCompat.checkSelfPermission(context, requiredPermission) != PackageManager.PERMISSION_GRANTED) {
                    arrival?.update(null)
                    if (live && precise) liveSink?.invoke(null, loc.elapsedRealtimeNanos)
                    return
                }
                if (arrival != null && live && precise && loc.provider == LocationManager.GPS_PROVIDER) {
                    arrival.update(loc)
                    // Машина может стоять. Дополнительные замеры нужны только для проверки подачи.
                    if (lastTrackGps?.let { it.distanceTo(loc) < 10f } == true) return
                    lastTrackGps = Location(loc)
                }
                val accuracy = loc.accuracy.takeIf { loc.hasAccuracy() && it.isFinite() && it > 0f }
                val bearingAccuracy = if (
                    android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O &&
                    loc.hasBearingAccuracy()
                ) loc.bearingAccuracyDegrees else null
                val fix = TaxiLocationFix(
                    point = Point(loc.latitude, loc.longitude),
                    measuredNanos = if (precise) loc.elapsedRealtimeNanos else 0L,
                    accuracyMeters = accuracy,
                    headingDegrees = reliableTaxiHeading(
                        hasBearing = loc.hasBearing(),
                        bearingDegrees = loc.bearing,
                        hasSpeed = loc.hasSpeed(),
                        speedMetersPerSecond = loc.speed,
                        accuracyMeters = accuracy,
                        bearingAccuracyDegrees = bearingAccuracy,
                    ),
                    deviceHeadingDegrees = latestDeviceHeading,
                )
                state.value = fix
                LocationPrefs.lastLat = loc.latitude; LocationPrefs.lastLng = loc.longitude
                if (live && precise) liveSink?.invoke(fix, loc.elapsedRealtimeNanos)
            }
            override fun onProviderEnabled(provider: String) {}
            override fun onProviderDisabled(provider: String) {}
            override fun onStatusChanged(provider: String?, status: Int, extras: android.os.Bundle?) {}
        }
        try {
            lm.requestLocationUpdates(LocationManager.GPS_PROVIDER, 3000L, if (stationary || arrival != null) 0f else 10f, listener)
            lm.requestLocationUpdates(android.location.LocationManager.NETWORK_PROVIDER, 3000L, if (stationary) 0f else 10f, listener)
            (lm.getLastKnownLocation(android.location.LocationManager.GPS_PROVIDER)
                ?: lm.getLastKnownLocation(android.location.LocationManager.NETWORK_PROVIDER))
                ?.let { listener.updateLocation(it, live = false) }
        } catch (e: SecurityException) {
        } catch (e: IllegalArgumentException) {
        }
        onDispose {
            registered = false
            arrival?.update(null)
            runCatching { lm.removeUpdates(listener) }
            runCatching { sensorManager.unregisterListener(compassListener) }
        }
    }
    return state
}

/** Старым потребителям нужна только точка; единый GPS-listener при этом остаётся в одном месте. */
@Composable
internal fun rememberMyPoint(active: Boolean = true): State<Point?> {
    val fix = rememberMyLocationFix(active)
    return remember(fix) { derivedStateOf { fix.value?.point } }
}
