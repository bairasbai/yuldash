package com.yuldash.app

import android.Manifest.permission.ACCESS_COARSE_LOCATION
import android.Manifest.permission.ACCESS_FINE_LOCATION
import android.app.Application
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.location.LocationManager.GPS_PROVIDER
import android.os.SystemClock
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.isRoot
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowSystemClock
import java.net.InetAddress
import java.time.Duration
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiDriverLocationPermissionTest {
    @get:Rule val compose = createComposeRule()

    private val app = ApplicationProvider.getApplicationContext<Application>()
    private val locationManager get() = app.getSystemService(LocationManager::class.java)
    private val owner = object : LifecycleOwner {
        override val lifecycle: LifecycleRegistry = LifecycleRegistry(this)
    }
    private val mounted = mutableStateOf(true)
    private val gpsRecomposition = mutableIntStateOf(0)
    private val server = MockWebServer()
    private var serverStopped = false
    private val positions = CopyOnWriteArrayList<Position>()
    private val firstPosition = CountDownLatch(1)
    private val upgradeRequested = CountDownLatch(1)
    @Volatile private var allowUpgrade = CountDownLatch(0)
    private val authentications = CopyOnWriteArrayList<String>()
    private val upgraded = AtomicInteger()
    private val completed = AtomicInteger()

    @Before fun prepare() {
        ApiClient.resetForTest()
        shadowOf(app).denyPermissions(ACCESS_FINE_LOCATION, ACCESS_COARSE_LOCATION)
        shadowOf(locationManager).setProviderEnabled(GPS_PROVIDER, true)
        LocationPrefs.lastLat = null
        LocationPrefs.lastLng = null
        advancePastSendInterval()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = when (request.path) {
                "/instant/orders/$ORDER_ID" -> MockResponse().setBody(
                    """{"id":$ORDER_ID,"status":"accepted","role":"driver","category":"standard",
                        "from_lat":54.0,"from_lng":55.0,"to_lat":54.1,"to_lng":55.1,
                        "from_text":"Тест А","to_text":"Тест Б","driver_id":2,"price_estimate":300,
                        "distance_km":8.0,"eta_min":20.0}""",
                )
                "/ws/instant/$ORDER_ID/location" -> upgradeLocationSocket()
                else -> MockResponse().setResponseCode(404)
            }
        }
        server.start(InetAddress.getLoopbackAddress(), 0)
        val localBase = server.url("/").toString().trimEnd('/')
        ApiClient.testBaseUrl = localBase
        assertEquals("Trip API and WS must use the loopback server", localBase.replace("http://", "ws://"), ApiClient.wsBase())
        ApiClient.init(app)
        ApiClient.saveToken(TOKEN)
    }

    @After fun cleanup() {
        try {
            unmountTrip()
            compose.runOnIdle {
                LocationPrefs.lastLat = null
                LocationPrefs.lastLng = null
            }
        } finally {
            ApiClient.resetForTest()
            stopServer()
        }
    }

    @Test fun deniedAtTripEntryDoesNotSendCachedPosition() {
        LocationPrefs.lastLat = 54.31
        LocationPrefs.lastLng = 55.31
        showTrip()

        // A denied trip may never open a socket. Watch for a frame without requiring an upgrade.
        firstPosition.await(2, TimeUnit.SECONDS)
        assertPositions()
    }

    @Test fun lateGpsCallbackAfterFullRevocationDoesNotSendPosition() {
        val listener = startWithFinePermission()

        revokeFineAndDeliverLateFix(listener, keepCoarse = false)

        assertPositions(INITIAL_FIX)
    }

    @Test fun lateGpsCallbackAfterDowngradeToCoarseDoesNotSendPosition() {
        val listener = startWithFinePermission()

        revokeFineAndDeliverLateFix(listener, keepCoarse = true)

        assertPositions(INITIAL_FIX)
    }

    @Test fun restoringFinePermissionSendsOnlyFreshGpsWithoutPreviousBearing() {
        val oldListener = startWithFinePermission()
        lateinit var queuedFix: Location
        compose.runOnIdle {
            queuedFix = LATE_FIX.asLocation()
            owner.lifecycle.currentState = Lifecycle.State.STARTED
            shadowOf(app).denyPermissions(ACCESS_FINE_LOCATION, ACCESS_COARSE_LOCATION)
            owner.lifecycle.currentState = Lifecycle.State.RESUMED
        }
        compose.waitForIdle()
        compose.runOnIdle {
            advancePastSendInterval()
            owner.lifecycle.currentState = Lifecycle.State.STARTED
            shadowOf(app).grantPermissions(ACCESS_FINE_LOCATION, ACCESS_COARSE_LOCATION)
            owner.lifecycle.currentState = Lifecycle.State.RESUMED
        }
        compose.waitForIdle()
        compose.runOnIdle {
            // The provider still holds the initial fix. A callback queued before revocation is stale too.
            oldListener.onLocationChanged(queuedFix)
        }
        compose.runOnIdle {
            advancePastSendInterval()
            val listener = shadowOf(locationManager).getLocationUpdateListeners(GPS_PROVIDER).single()
            listener.onLocationChanged(RESTORED_FIX.asLocation())
        }
        awaitPosition(RESTORED_FIX)

        assertPositions(INITIAL_FIX, RESTORED_FIX)
    }

    @Test fun observedRevocationDropsAReadingWaitingForWebSocketAuth() {
        checkPendingReadingAfterRevocation(recomposeListener = false)

        compose.runOnIdle {
            owner.lifecycle.currentState = Lifecycle.State.STARTED
            owner.lifecycle.currentState = Lifecycle.State.RESUMED
        }
        compose.waitForIdle()
        compose.waitUntil(TIMEOUT_MS) { authentications.contains(TOKEN) }
        compose.runOnIdle {
            val registered = shadowOf(locationManager).getLocationUpdateListeners(GPS_PROVIDER).single()
            registered.onLocationChanged(RESTORED_FIX.asLocation())
        }
        awaitPosition(RESTORED_FIX)
        assertEquals(listOf(RESTORED_FIX), positions.toList())
    }

    @Test fun recreatingGpsListenerWithoutPermissionAlsoDropsThePendingReading() {
        checkPendingReadingAfterRevocation(recomposeListener = true)
        unmountTrip()
        stopServer()
        assertEquals(emptyList<Position>(), positions.toList())
    }

    private fun checkPendingReadingAfterRevocation(recomposeListener: Boolean) {
        allowUpgrade = CountDownLatch(1)
        shadowOf(app).grantPermissions(ACCESS_FINE_LOCATION, ACCESS_COARSE_LOCATION)
        try {
            showTrip(directPublisher = recomposeListener)
            check(upgradeRequested.await(5, TimeUnit.SECONDS)) { "The initial WebSocket request must be pending" }
            val previousListener = compose.runOnIdle {
                val registered = shadowOf(locationManager).getLocationUpdateListeners(GPS_PROVIDER).single()
                registered.onLocationChanged(INITIAL_FIX.asLocation())
                registered
            }
            if (recomposeListener) {
                compose.runOnIdle {
                    shadowOf(app).denyPermissions(ACCESS_FINE_LOCATION, ACCESS_COARSE_LOCATION)
                    gpsRecomposition.intValue++
                }
                compose.waitUntil(TIMEOUT_MS) {
                    compose.onAllNodes(isRoot()).fetchSemanticsNodes()
                    previousListener !in shadowOf(locationManager).getLocationUpdateListeners(GPS_PROVIDER)
                }
                compose.runOnIdle {
                    shadowOf(app).grantPermissions(ACCESS_FINE_LOCATION, ACCESS_COARSE_LOCATION)
                    gpsRecomposition.intValue++
                }
            } else {
                compose.runOnIdle {
                    val late = LATE_FIX.asLocation()
                    shadowOf(app).denyPermissions(ACCESS_FINE_LOCATION)
                    shadowOf(locationManager).getLocationUpdateListeners(GPS_PROVIDER).single().onLocationChanged(late)
                    shadowOf(app).grantPermissions(ACCESS_FINE_LOCATION)
                }
            }
            compose.waitForIdle()
        } finally {
            allowUpgrade.countDown()
        }
        assertFalse("The previously queued fix must not be sent", firstPosition.await(2, TimeUnit.SECONDS))
    }

    private fun upgradeLocationSocket(): MockResponse {
        upgradeRequested.countDown()
        if (!allowUpgrade.await(8, TimeUnit.SECONDS)) return MockResponse().setResponseCode(503)
        upgraded.incrementAndGet()
        return MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
            private val counted = AtomicBoolean()

            override fun onMessage(webSocket: WebSocket, text: String) {
                val payload = JSONObject(text)
                when (payload.getString("type")) {
                    "auth" -> authentications.add(payload.getString("token"))
                    // Counting starts with the first frame, even if it arrives before auth.
                    "loc" -> {
                        val bearing = if (payload.isNull("bearing")) null else payload.getDouble("bearing")
                        positions.add(Position(payload.getDouble("lat"), payload.getDouble("lng"), bearing))
                        firstPosition.countDown()
                    }
                }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(code, null)
                recordCompletion()
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: okhttp3.Response?) {
                recordCompletion()
            }

            private fun recordCompletion() {
                if (counted.compareAndSet(false, true)) completed.incrementAndGet()
            }
        })
    }

    private fun showTrip(directPublisher: Boolean = false) {
        compose.runOnIdle { owner.lifecycle.currentState = Lifecycle.State.RESUMED }
        compose.setContent {
            if (mounted.value) {
                CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru, LocalLifecycleOwner provides owner) {
                    if (directPublisher) {
                        val publish = rememberTaxiTripLocationPublisher(ORDER_ID, active = true) {}
                        // Replace the GPS listener while retaining the publisher and its pending frame.
                        key(gpsRecomposition.intValue) {
                            rememberMyLocationFix(onLiveFix = publish)
                            Box {}
                        }
                    } else {
                        InstantDriverTripScreen(
                            orderId = ORDER_ID, onBack = {}, onFinished = {}, observeRemote = true,
                            mapContent = { modifier -> Box(modifier) },
                        )
                    }
                }
            }
        }
        // The accepted driver action appears only after the synthetic HTTP order is displayed.
        if (!directPublisher) {
            compose.waitUntil(TIMEOUT_MS) { compose.onAllNodesWithText("Я на месте").fetchSemanticsNodes().isNotEmpty() }
        }
    }

    private fun startWithFinePermission(): LocationListener {
        shadowOf(app).grantPermissions(ACCESS_FINE_LOCATION, ACCESS_COARSE_LOCATION)
        showTrip()
        compose.waitUntil(TIMEOUT_MS) { authentications.contains(TOKEN) }
        val listener = compose.runOnIdle {
            val gps = shadowOf(locationManager)
            val registered = gps.getLocationUpdateListeners(GPS_PROVIDER).single()
            registered.onLocationChanged(INITIAL_FIX.asLocation())
            registered
        }
        awaitPosition(INITIAL_FIX)
        return listener
    }

    private fun revokeFineAndDeliverLateFix(listener: LocationListener, keepCoarse: Boolean) {
        compose.runOnIdle {
            advancePastSendInterval()
            val queuedFix = LATE_FIX.asLocation()
            shadowOf(app).denyPermissions(ACCESS_FINE_LOCATION)
            if (!keepCoarse) shadowOf(app).denyPermissions(ACCESS_COARSE_LOCATION)
            // Deliver the previously registered callback before Compose can react to the permission change.
            listener.onLocationChanged(queuedFix)
        }
        compose.waitForIdle()
    }

    private fun awaitPosition(expected: Position) {
        compose.waitUntil(TIMEOUT_MS) { positions.any { it.latitude == expected.latitude && it.longitude == expected.longitude } }
    }

    private fun assertPositions(vararg expected: Position) {
        unmountTrip()
        // Wait for each socket to disconnect before comparing every frame the server received.
        compose.waitUntil(TIMEOUT_MS) { completed.get() == upgraded.get() }
        assertEquals("Outgoing taxi WebSocket locations", expected.toList(), positions.toList())
    }

    private fun unmountTrip() {
        compose.runOnIdle { mounted.value = false }
        compose.waitForIdle()
    }

    private fun stopServer() {
        if (!serverStopped) {
            serverStopped = true
            server.shutdown()
        }
    }

    private fun advancePastSendInterval() = ShadowSystemClock.advanceBy(Duration.ofSeconds(6))

    private data class Position(val latitude: Double, val longitude: Double, val bearing: Double? = null) {
        fun asLocation() = Location(GPS_PROVIDER).also { fix ->
            fix.latitude = latitude
            fix.longitude = longitude
            fix.accuracy = 5f
            fix.time = System.currentTimeMillis()
            fix.elapsedRealtimeNanos = SystemClock.elapsedRealtimeNanos()
            fix.speed = if (bearing == null) 0f else 5f
            bearing?.let { fix.bearing = it.toFloat() }
        }
    }

    private companion object {
        const val ORDER_ID = 42
        const val TOKEN = "header.eyJzdWIiOiIyIn0.signature"
        const val TIMEOUT_MS = 5_000L
        val INITIAL_FIX = Position(54.01, 55.01, bearing = 91.0)
        val LATE_FIX = Position(54.02, 55.02, bearing = 92.0)
        val RESTORED_FIX = Position(54.03, 55.03)
    }
}
