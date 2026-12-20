package com.yuldash.app

import android.graphics.PointF
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.withFrameNanos
import com.yandex.mapkit.geometry.Point
import com.yandex.mapkit.map.IconStyle
import com.yandex.mapkit.map.RotationType
import com.yandex.mapkit.mapview.MapView
import com.yandex.runtime.image.ImageProvider
import com.yuldash.app.data.TripLocationBus
import kotlinx.coroutines.delay

/** Один маркер попутчика на карте брони. Пока точки нет или её окно истекло, маркер скрыт. */
@Composable
internal fun BookingLivePeerMarker(mapView: MapView, liveBookingId: Int?) {
    LaunchedEffect(mapView, liveBookingId) {
        if (liveBookingId == null) return@LaunchedEffect
        val map = mapView.mapWindow.map
        val marker = map.mapObjects.addPlacemark().apply {
            setIcon(ImageProvider.fromBitmap(peerArrowBitmap()))
            setIconStyle(
                IconStyle()
                    .setAnchor(PointF(0.5f, 0.5f))
                    .setRotationType(RotationType.ROTATE)
            )
            isVisible = false
        }
        try {
            var currentLat = 0.0
            var currentLng = 0.0
            var currentBearing = 0f
            var hasPosition = false
            while (true) {
                withFrameNanos { }
                val peer = TripLocationBus.peer
                    ?.takeIf { TripLocationBus.bookingId == liveBookingId }
                if (peer == null) {
                    if (hasPosition) {
                        marker.isVisible = false
                        hasPosition = false
                    }
                    delay(200)
                    continue
                }
                if (!hasPosition) {
                    currentLat = peer.lat
                    currentLng = peer.lng
                    currentBearing = (peer.bearing ?: 0.0).toFloat()
                    marker.geometry = Point(currentLat, currentLng)
                    marker.setDirection(currentBearing)
                    marker.isVisible = true
                    hasPosition = true
                    continue
                }
                val alpha = 0.16f
                currentLat += (peer.lat - currentLat) * alpha
                currentLng += (peer.lng - currentLng) * alpha
                marker.geometry = Point(currentLat, currentLng)
                peer.bearing?.let { target ->
                    val delta = ((target.toFloat() - currentBearing) % 360f + 540f) % 360f - 180f
                    currentBearing = ((currentBearing + delta * alpha) % 360f + 360f) % 360f
                    marker.setDirection(currentBearing)
                }
            }
        } finally {
            runCatching { map.mapObjects.remove(marker) }
        }
    }
}
