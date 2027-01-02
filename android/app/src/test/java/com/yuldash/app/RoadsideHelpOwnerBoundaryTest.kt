package com.yuldash.app

import android.Manifest
import android.app.Application
import android.location.Location
import android.location.LocationManager
import android.os.SystemClock
import androidx.compose.runtime.key
import androidx.compose.ui.test.onAllNodesWithText
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.Test
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.annotation.Implementation
import org.robolectric.annotation.Implements
import org.robolectric.shadows.ShadowLocationManager
import org.robolectric.shadows.ShadowSystemClock
import org.robolectric.shadows.ShadowToast
import java.net.InetSocketAddress
import java.net.Socket
import java.time.Duration

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h2600dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RoadsideHelpOwnerBoundaryTest : ShareHelpBoundaryHarness() {
    private enum class RefreshLocation { REVOKED, REVOKED_AT_WIRE, REVOKED_BETWEEN_PROVIDERS, STALE, MOVED, CURRENT, GRANTED_ON_REFRESH }

    @Implements(LocationManager::class)
    class RevokingLocationShadow : ShadowLocationManager() {
        var revokeOnNetworkRead: (() -> Unit)? = null
        private var revoked = false

        @Implementation
        override fun getLastKnownLocation(provider: String): Location? {
            if (provider == LocationManager.NETWORK_PROVIDER && revokeOnNetworkRead != null) {
                revokeOnNetworkRead?.invoke()
                revokeOnNetworkRead = null
                revoked = true
            }
            return if (revoked) null else super.getLastKnownLocation(provider)
        }
    }
    private val roadsideKeys = java.util.concurrent.CopyOnWriteArrayList<String?>()
    private var refreshLocation: RefreshLocation? = null
    private val freshToken = "header.eyJzdWIiOiIxMSJ9.fresh-synthetic"

    override fun customResponse(request: RecordedRequest, path: String): MockResponse? {
        val change = refreshLocation ?: return null
        if (path.endsWith("/stuck")) roadsideKeys.add(request.getHeader("Idempotency-Key"))
        val tokens = when (path) {
            "/auth/verify" -> ApiClientTokenFixture(tokenA, "synthetic-old-refresh")
            "/auth/refresh" -> {
                when (change) {
                    RefreshLocation.REVOKED -> shadowOf(app).denyPermissions(Manifest.permission.ACCESS_FINE_LOCATION)
                    RefreshLocation.STALE -> putSystemFix(ageMillis = SOS_LOCATION_MAX_AGE_MS + 1)
                    RefreshLocation.MOVED -> putSystemFix(latitude = 13.0, longitude = 14.0)
                    RefreshLocation.GRANTED_ON_REFRESH -> shadowOf(app).grantPermissions(Manifest.permission.ACCESS_FINE_LOCATION)
                    RefreshLocation.REVOKED_AT_WIRE, RefreshLocation.REVOKED_BETWEEN_PROVIDERS,
                    RefreshLocation.CURRENT -> Unit
                }
                ApiClientTokenFixture(freshToken, "synthetic-new-refresh")
            }
            else -> null
        }
        if (tokens != null) return MockResponse().setBody(
            JSONObject().put("access_token", tokens.access).put("refresh_token", tokens.refresh).toString()
        )
        return if (path.endsWith("/stuck") && request.getHeader("Authorization") == "Bearer $tokenA") {
            MockResponse().setResponseCode(401).setBody("{}")
        } else null
    }

    private data class ApiClientTokenFixture(val access: String, val refresh: String)

    @Test fun taxiRetryDiscardsCoordinatesAfterPermissionRevoked() = verifyRoadsideReplay("instant", RefreshLocation.REVOKED)
    @Test fun bookingRetryDiscardsCoordinatesAfterPermissionRevoked() = verifyRoadsideReplay("booking", RefreshLocation.REVOKED_AT_WIRE)
    @Test fun parcelRetryDiscardsAnExpiredPoint() = verifyRoadsideReplay("parcel", RefreshLocation.STALE)
    @Test fun retryKeepsTheSameFreshAuthorizedPoint() = verifyRoadsideReplay("instant", RefreshLocation.CURRENT)
    @Test fun taxiRetryDoesNotSubstituteTheNewPosition() = verifyRoadsideReplay("instant", RefreshLocation.MOVED)

    @Test
    @Config(shadows = [RevokingLocationShadow::class])
    fun bookingRetryDiscardsPointReadBeforePermissionRevoked() =
        verifyRoadsideReplay("booking", RefreshLocation.REVOKED_BETWEEN_PROVIDERS)

    @Test
    fun retryDoesNotRestorePointAfterNetworkRetryThenLoginRefresh() {
        refreshLocation = RefreshLocation.GRANTED_ON_REFRESH
        runBlocking { ApiClient.verifyCode("+70000000000", "000000", "Synthetic").getOrThrow() }
        ShadowSystemClock.advanceBy(Duration.ofMinutes(2))
        shadowOf(app).grantPermissions(Manifest.permission.ACCESS_FINE_LOCATION)
        putSystemFix()
        val serverBase = checkNotNull(ApiClient.testBaseUrl)
        val previousTimeout = ApiClient.testTimeoutMs
        val previousRetryTimeout = ApiClient.testRetryTimeoutMs
        var networkRetries = 0
        Socket().use { unusedAddress ->
            // Reserve a loopback port without listening, so the first connection is refused.
            unusedAddress.bind(InetSocketAddress("127.0.0.1", 0))
            ApiClient.testBaseUrl = "http://127.0.0.1:${unusedAddress.localPort}"
            ApiClient.testTimeoutMs = null
            ApiClient.testRetryTimeoutMs = 1_000
            ApiClient.testTrace = { event ->
                if (event == "сетевой повтор помощи /instant/orders/91/stuck") {
                    networkRetries++
                    shadowOf(app).denyPermissions(Manifest.permission.ACCESS_FINE_LOCATION)
                    ApiClient.testBaseUrl = serverBase
                }
            }
            try {
                runBlocking { ApiClient.instantRoadsideHelp(91, 54.735, 55.958, "synthetic").getOrThrow() }
            } finally {
                ApiClient.testTrace = null
                ApiClient.testBaseUrl = serverBase
                ApiClient.testTimeoutMs = previousTimeout
                ApiClient.testRetryTimeoutMs = previousRetryTimeout
            }
        }
        assertEquals(1, networkRetries)
        assertEquals(1, count("POST", "/auth/refresh"))
        assertEquals(2, count("POST", "/stuck"))
        val sends = records.filter { it[0] == "POST" && it[1]?.endsWith("/stuck") == true }
        assertEquals(listOf("Bearer $tokenA", "Bearer $freshToken"), sends.map { it[2] })
        for (request in sends) {
            val body = JSONObject(checkNotNull(request[3]))
            assertEquals("synthetic", body.getString("note"))
            assertFalse(body.has("lat"))
            assertFalse(body.has("lng"))
        }
    }

    private fun verifyRoadsideReplay(kind: String, change: RefreshLocation) {
        refreshLocation = change
        runBlocking { ApiClient.verifyCode("+70000000000", "000000", "Synthetic").getOrThrow() }
        ShadowSystemClock.advanceBy(Duration.ofMinutes(2))
        shadowOf(app).grantPermissions(Manifest.permission.ACCESS_FINE_LOCATION)
        putSystemFix()
        mountHelp(kind)
        val action = confirm()
        if (change == RefreshLocation.REVOKED_AT_WIRE || change == RefreshLocation.REVOKED_BETWEEN_PROVIDERS) {
            ApiClient.testTrace = { event ->
                if (event.startsWith("перед записью повтора помощи ")) {
                    val revoke = { shadowOf(app).denyPermissions(Manifest.permission.ACCESS_FINE_LOCATION) }
                    if (change == RefreshLocation.REVOKED_BETWEEN_PROVIDERS) {
                        val manager = app.getSystemService(LocationManager::class.java)
                        (shadowOf(manager) as RevokingLocationShadow).revokeOnNetworkRead = revoke
                    } else {
                        revoke()
                    }
                }
            }
        }
        try {
            compose.runOnIdle { dispatch(action) }
            await { count("POST", "/stuck") == 2 }
        } finally {
            ApiClient.testTrace = null
        }
        val sends = records.filter { it[0] == "POST" && it[1]?.endsWith("/stuck") == true }
        assertEquals(1, count("POST", "/auth/refresh"))
        val route = when (kind) {
            "booking" -> "/bookings/91/stuck"
            "parcel" -> "/parcels/91/stuck"
            else -> "/instant/orders/91/stuck"
        }
        assertEquals(listOf(route, route), sends.map { it[1] })
        if (kind == "booking") {
            assertTrue(roadsideKeys.first()?.isNotBlank() == true)
            assertEquals(listOf(roadsideKeys.first(), roadsideKeys.first()), roadsideKeys)
        }
        val first = JSONObject(checkNotNull(sends[0][3]))
        assertEquals(54.735, first.getDouble("lat"), 0.00001)
        assertEquals(55.958, first.getDouble("lng"), 0.00001)
        val retry = JSONObject(checkNotNull(sends[1][3]))
        assertEquals(first.getString("note"), retry.getString("note"))
        if (change == RefreshLocation.CURRENT) {
            assertEquals(54.735, retry.getDouble("lat"), 0.00001)
            assertEquals(55.958, retry.getDouble("lng"), 0.00001)
        } else {
            assertFalse(retry.has("lat"))
            assertFalse(retry.has("lng"))
        }
    }

    private fun mountHelp(kind: String = "instant") {
        compose.mainClock.autoAdvance = false
        compose.setContent { if (mounted.value) key(slot.value) { YuldashTheme {
            val id = target.value
            RoadsideHelpAction(key = id) { lat, lng, generation -> when (kind) {
                "booking" -> ApiClient.roadsideHelp(id, lat, lng, "", expectedGeneration = generation)
                "parcel" -> ApiClient.parcelRoadsideHelp(id, lat, lng, expectedGeneration = generation)
                else -> ApiClient.instantRoadsideHelp(id, lat, lng, expectedGeneration = generation)
            } }
        } } }; pump()
    }
    private fun confirm(): () -> Boolean { click("Застрял на трассе"); return text("Позвать помощь") }

    private fun putSystemFix(
        provider: String = LocationManager.GPS_PROVIDER,
        latitude: Double = 54.735,
        longitude: Double = 55.958,
        ageMillis: Long = 0,
    ) {
        val manager = app.getSystemService(LocationManager::class.java)
        shadowOf(manager).setLastKnownLocation(provider, Location(provider).apply {
            this.latitude = latitude
            this.longitude = longitude
            time = System.currentTimeMillis() - ageMillis
            elapsedRealtimeNanos = SystemClock.elapsedRealtimeNanos() - ageMillis * 1_000_000L
            accuracy = 5f
        })
    }

    private fun sentBody(): JSONObject {
        await { count("POST", "/stuck") == 1 }
        return JSONObject(records.single { it[0] == "POST" }[3]!!)
    }

    private fun assertSignalWithoutCoordinates() {
        val body = sentBody()
        assertFalse(body.has("lat"))
        assertFalse(body.has("lng"))
    }

    private fun current(kind: String, path: String) {
        shadowOf(app).grantPermissions(Manifest.permission.ACCESS_FINE_LOCATION)
        putSystemFix()
        mountHelp(kind); val a = confirm(); compose.runOnIdle { dispatch(a) }
        await { count("POST", "/stuck") == 1 }; await { ShadowToast.getTextOfLatestToast() == null && compose.onAllNodesWithText("Сигнал сохранён в Юлдаш. Попробуем отправить сообщение близким. Если можешь, позвони им и 112 сам.").fetchSemanticsNodes().isNotEmpty() }
        val q = records.single { it[0] == "POST" }; assertEquals(path, q[1]); assertEquals("Bearer $tokenA", q[2])
        val body = JSONObject(q[3]!!); assertEquals(54.735, body.getDouble("lat"), 0.00001); assertEquals(55.958, body.getDouble("lng"), 0.00001)
    }
    @Test fun currentInstantAdapterHasOwnedPayload() { current("instant", "/instant/orders/91/stuck") }
    @Test fun currentBookingAdapterHasOwnedPayload() { current("booking", "/bookings/91/stuck") }
    @Test fun currentParcelAdapterHasOwnedPayload() { current("parcel", "/parcels/91/stuck") }
    @Test fun oldConfirmCannotUseNextOwner() { mountHelp(); changeOwner(confirm()); assertEquals(0, count("POST", "/stuck")) }
    @Test fun oldConfirmCannotUseGuest() { mountHelp(); changeOwner(confirm(), true); assertEquals(0, count("POST", "/stuck")) }
    @Test fun oldConfirmCannotUseReplacementTarget() { mountHelp(); val a = confirm(); compose.runOnIdle { target.value = 92 }; pump(); compose.runOnIdle { dispatch(a) }; pump(); assertEquals(0, count("POST", "/stuck")) }
    @Test fun disposedConfirmCannotUseRemountedHelp() { mountHelp(); val a = confirm(); compose.runOnIdle { slot.value++ }; pump(); compose.runOnIdle { dispatch(a) }; pump(); assertEquals(0, count("POST", "/stuck")) }
    @Test fun duplicateConfirmWhileHeldSendsOnce() { holdPath = "/instant/orders/91/stuck"; mountHelp(); val a = confirm(); compose.runOnIdle { dispatch(a); dispatch(a) }; await { started.count == 0L }; pump(); assertEquals(1, count("POST", "/stuck")); finishHeld() }
    @Test fun cancelledConfirmCannotReplayBeforeFrame() { mountHelp(); val a = confirm(); val cancel = text("Отмена"); compose.runOnIdle { dispatch(cancel); dispatch(a) }; pump(); assertEquals(0, count("POST", "/stuck")) }
    @Test fun retainedConfirmCannotReplayAfterSuccess() { mountHelp(); val a = confirm(); compose.runOnIdle { dispatch(a) }; await { count("POST", "/stuck") == 1 }; pump(1500); compose.runOnIdle { dispatch(a) }; pump(); assertEquals(1, count("POST", "/stuck")) }
    @Test fun failedSignalCanRetryCurrentDialog() { failMutation = true; mountHelp(); val a = confirm(); compose.runOnIdle { dispatch(a) }; await { ShadowToast.getTextOfLatestToast() != null }; failMutation = false; val retry = text("Позвать помощь"); compose.runOnIdle { dispatch(retry) }; await { count("POST", "/stuck") == 2 }; pump(1000); assertEquals(2, count("POST", "/stuck")) }
    @Test fun heldOldTargetCannotMarkNewTargetSent() { holdPath = "/instant/orders/91/stuck"; mountHelp(); val a = confirm(); compose.runOnIdle { dispatch(a) }; await { started.count == 0L }; compose.runOnIdle { target.value = 92 }; pump(); finishHeld(); assertTrue(compose.onAllNodesWithText("Застрял на трассе").fetchSemanticsNodes().isNotEmpty()) }
    @Test fun heldFailureCannotToastForNextOwner() { failMutation = true; holdPath = "/instant/orders/91/stuck"; mountHelp(); val a = confirm(); compose.runOnIdle { dispatch(a) }; await { started.count == 0L }; compose.runOnIdle { ApiClient.saveToken(tokenB) }; finishHeld(); assertNull(ShadowToast.getTextOfLatestToast()) }
    @Test fun coordinatesBelongToTapBeforeCoroutineStarts() {
        shadowOf(app).grantPermissions(Manifest.permission.ACCESS_FINE_LOCATION)
        putSystemFix()
        mountHelp()
        val action = confirm()
        compose.runOnIdle {
            dispatch(action)
            putSystemFix(latitude = 1.0, longitude = 2.0)
        }
        val body = sentBody()
        assertEquals(54.735, body.getDouble("lat"), 0.00001)
        assertEquals(55.958, body.getDouble("lng"), 0.00001)
    }

    @Test fun currentSignalIgnoresSharedCacheWhenSystemFixIsMissing() {
        shadowOf(app).grantPermissions(Manifest.permission.ACCESS_FINE_LOCATION)
        mountHelp()
        val action = confirm()
        compose.runOnIdle { dispatch(action) }
        assertSignalWithoutCoordinates()
    }

    @Test fun bookingSignalOmitsFixWhenPermissionIsDenied() {
        shadowOf(app).denyPermissions(Manifest.permission.ACCESS_FINE_LOCATION)
        putSystemFix()
        mountHelp("booking")
        val action = confirm()
        compose.runOnIdle { dispatch(action) }
        assertSignalWithoutCoordinates()
    }

    @Test fun parcelSignalOmitsFixWhenPermissionIsRevokedBeforeConfirmation() {
        shadowOf(app).grantPermissions(Manifest.permission.ACCESS_FINE_LOCATION)
        putSystemFix()
        mountHelp("parcel")
        val action = confirm()
        compose.runOnIdle {
            shadowOf(app).denyPermissions(Manifest.permission.ACCESS_FINE_LOCATION)
            dispatch(action)
        }
        assertSignalWithoutCoordinates()
    }

    @Test fun oldSystemFixDoesNotBlockSignalWithoutCoordinates() {
        ShadowSystemClock.advanceBy(Duration.ofMinutes(2))
        shadowOf(app).grantPermissions(Manifest.permission.ACCESS_FINE_LOCATION)
        putSystemFix(ageMillis = SOS_LOCATION_MAX_AGE_MS + 1)
        mountHelp()
        val action = confirm()
        compose.runOnIdle { dispatch(action) }
        assertSignalWithoutCoordinates()
    }

    @Test fun freshNetworkFixWinsOverOldGpsFix() {
        ShadowSystemClock.advanceBy(Duration.ofMinutes(2))
        shadowOf(app).grantPermissions(Manifest.permission.ACCESS_FINE_LOCATION)
        putSystemFix(ageMillis = SOS_LOCATION_MAX_AGE_MS + 1)
        putSystemFix(LocationManager.NETWORK_PROVIDER, latitude = 54.0, longitude = 55.0)
        mountHelp()
        val action = confirm()
        compose.runOnIdle { dispatch(action) }
        val body = sentBody()
        assertEquals(54.0, body.getDouble("lat"), 0.00001)
        assertEquals(55.0, body.getDouble("lng"), 0.00001)
    }

    @Test fun actualTaxiSafetyCanSendCurrentSignal() { mountTaxiSafety(); val a = confirm(); compose.runOnIdle { dispatch(a) }; await { count("POST", "/stuck") == 1 }; assertEquals("/instant/orders/91/stuck", records.single { it[0] == "POST" }[1]) }
    @Test fun actualTaxiHelpRejectsParentRetirementBeforeFrame() { mountTaxiSafety(); val a = confirm(); compose.runOnIdle { parentCurrent.value = false; dispatch(a) }; pump(); assertEquals(0, count("POST", "/stuck")) }
    @Test fun oldConfirmationCannotSendFromReopenedDialog() { mountHelp(); val old = confirm(); click("Отмена"); pump(); val current = confirm(); compose.runOnIdle { dispatch(old) }; pump(); assertEquals(0, count("POST", "/stuck")); compose.runOnIdle { dispatch(current) }; await { count("POST", "/stuck") == 1 } }
    @Test fun oldCancelCannotCloseReopenedConfirmation() { mountHelp(); confirm(); val old = text("Отмена"); compose.runOnIdle { dispatch(old) }; pump(); val current = confirm(); compose.runOnIdle { dispatch(old) }; pump(); assertTrue(compose.onAllNodesWithText("Позвать помощь").fetchSemanticsNodes().isNotEmpty()); compose.runOnIdle { dispatch(current) }; await { count("POST", "/stuck") == 1 } }
}
