package com.yuldash.app

import android.os.Build
import android.os.SystemClock
import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.viewinterop.AndroidView
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yandex.mapkit.MapKitFactory
import com.yandex.mapkit.geometry.Point
import com.yandex.mapkit.map.CircleMapObject
import com.yandex.mapkit.map.ClusterizedPlacemarkCollection
import com.yandex.mapkit.map.MapObjectCollection
import com.yandex.mapkit.map.MapObjectVisitor
import com.yandex.mapkit.map.PlacemarkMapObject
import com.yandex.mapkit.map.PolygonMapObject
import com.yandex.mapkit.map.PolylineMapObject
import com.yandex.mapkit.mapview.MapView
import com.yuldash.app.data.LocationSocket
import com.yuldash.app.data.TripLocationBus
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/**
 * ИНСТРУМЕНТАЛЬНЫЙ тест ВТОРОЙ живой карты — маршрут активной поездки (`BookingRouteMapPreview`,
 * нативный `YandexMapView` внутри `BookingActiveTripScreen`). На JVM это 0% (MapKit не рендерится).
 * Здесь рендерим компонент на реальном устройстве (≤API-36): исполняется MapKit-инициализация,
 * `DisposableEffect` жизненного цикла (`onStart/onStop`), построение и отрисовка маршрута
 * `fromPoint → toPoint`. Ассертить внутренности нативной карты нельзя — ценность в том, что
 * MapKit-код исполняется НА УСТРОЙСТВЕ БЕЗ КРАША (рендер + жизненный цикл + маршрут).
 *
 * Гард `assumeTrue(SDK ≤ 36)`: на API 37 Espresso падает (`InputManager.getInstance` удалён) → пропуск.
 * Запуск: `gradlew :app:connectedDebugAndroidTest` на эмуляторе API ≤ 36.
 */
@RunWith(AndroidJUnit4::class)
class BookingActiveTripMapInstrumentedTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    @Before
    fun skipOnNewApi() {
        assumeTrue("Инструментальные Compose-тесты карты — только API ≤ 36", Build.VERSION.SDK_INT <= 36)
    }

    // Реальные координаты Башкортостана: Баймак → Сибай (маршрут рисуется живой картой).
    private val baymak = Point(52.5931, 58.3186)
    private val sibay = Point(52.7078, 58.6686)

    @Test
    fun bookingLivePointMovesOneNativeMarkerAndHidesAtTheWindowBoundary() {
        val booking = mutableStateOf<Int?>(42)
        lateinit var mapView: MapView
        composeRule.mainClock.autoAdvance = false
        composeRule.setContent {
            val context = composeRule.activity
            mapView = remember {
                // This offline test exercises local MapKit objects without a service credential.
                if (!mapKitKeyAvailable()) MapKitFactory.setApiKey("00000000-0000-0000-0000-000000000000")
                ensureMapKit(context)
                MapView(context)
            }
            DisposableEffect(mapView) {
                MapKitFactory.getInstance().onStart()
                mapView.onStart()
                onDispose {
                    mapView.onStop()
                    MapKitFactory.getInstance().onStop()
                }
            }
            AndroidView(factory = { mapView })
            BookingLivePeerMarker(mapView, booking.value)
        }

        fun step() {
            composeRule.mainClock.advanceTimeBy(600)
            composeRule.waitForIdle()
        }

        fun markers(): List<PlacemarkMapObject> {
            val found = mutableListOf<PlacemarkMapObject>()
            mapView.mapWindow.map.mapObjects.traverse(object : MapObjectVisitor {
                override fun onPlacemarkVisited(placemark: PlacemarkMapObject) { found += placemark }
                override fun onPolylineVisited(polyline: PolylineMapObject) = Unit
                override fun onPolygonVisited(polygon: PolygonMapObject) = Unit
                override fun onCircleVisited(circle: CircleMapObject) = Unit
                override fun onCollectionVisitStart(collection: MapObjectCollection) = true
                override fun onCollectionVisitEnd(collection: MapObjectCollection) = Unit
                override fun onClusterizedCollectionVisitStart(collection: ClusterizedPlacemarkCollection) = true
                override fun onClusterizedCollectionVisitEnd(collection: ClusterizedPlacemarkCollection) = Unit
            })
            return found
        }

        try {
            step()
            composeRule.runOnIdle { assertFalse(markers().single().isVisible) }
            val first = LocationSocket.Peer("driver", baymak.latitude, baymak.longitude, 0.0, 1L)
            composeRule.runOnIdle {
                TripLocationBus.bookingId = 42
                TripLocationBus.peer = first
            }
            step()
            composeRule.runOnIdle {
                val marker = markers().single()
                assertTrue(marker.isVisible)
                assertEquals(first.lat, marker.geometry.latitude, 0.00001)
                marker.userData = "peer-marker"
                TripLocationBus.peer = first.copy(lat = first.lat + 0.01, ts = 2)
            }
            step()
            val expiresAt = composeRule.runOnIdle {
                val marker = markers().single()
                assertEquals("peer-marker", marker.userData)
                assertTrue(marker.geometry.latitude > first.lat + 0.001)
                val deadline = SystemClock.elapsedRealtime() + 700L
                TripLocationBus.peer = requireNotNull(TripLocationBus.peer).copy(expiresAtElapsedMs = deadline)
                deadline
            }
            SystemClock.sleep((expiresAt - SystemClock.elapsedRealtime()).coerceAtLeast(0L))
            step()
            composeRule.runOnIdle {
                assertEquals("peer-marker", markers().single().userData)
                assertFalse(markers().single().isVisible)
                booking.value = null
            }
            step()
            composeRule.runOnIdle { assertTrue(markers().isEmpty()) }
        } finally {
            composeRule.runOnIdle {
                TripLocationBus.peer = null
                TripLocationBus.bookingId = null
            }
        }
    }

    @Test
    fun bookingRouteMap_rendersRoute_contactUnlocked_noCrash() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                BookingRouteMapPreview(
                    from = "Баймаҡ",
                    to = "Сибай",
                    fromPoint = baymak,
                    toPoint = sibay,
                    contactUnlocked = true,
                )
            }
        }
        composeRule.waitForIdle()
        // Даём MapKit инициализироваться (onStart) + построить/отрисовать маршрут.
        Thread.sleep(3500)
        composeRule.waitForIdle()
        // Дошли сюда без исключения → нативная карта маршрута отрендерилась на устройстве.
    }

    @Test
    fun bookingRouteMap_contactLocked_hidesGeo_noCrash() {
        // contactUnlocked=false → ветка «геолокация скрыта до подтверждения» (приватность).
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ba) {
                BookingRouteMapPreview(
                    from = "Өфө",
                    to = "Сибай",
                    fromPoint = Point(54.7388, 55.9721),   // Уфа
                    toPoint = sibay,
                    contactUnlocked = false,
                )
            }
        }
        composeRule.waitForIdle()
        Thread.sleep(3000)
        composeRule.waitForIdle()
    }
}
