package com.yuldash.app

import android.Manifest
import android.location.Location
import android.location.LocationManager
import android.os.SystemClock
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.CopyOnWriteArrayList

/** Real Compose and platform location, with an isolated AVD and no external help request. */
@RunWith(AndroidJUnit4::class)
class RoadsideLocationUiInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context get() = instrumentation.targetContext
    private val provider = LocationManager.GPS_PROVIDER
    private var locationManager: LocationManager? = null
    private var configured = false

    private fun shell(command: String) {
        val descriptor = instrumentation.uiAutomation.executeShellCommand(command)
        android.os.ParcelFileDescriptor.AutoCloseInputStream(descriptor).bufferedReader().use { it.readText() }
    }

    @Suppress("DEPRECATION")
    private fun prepareLocation() {
        val packageName = context.packageName
        shell("pm grant $packageName ${Manifest.permission.ACCESS_COARSE_LOCATION}")
        shell("pm grant $packageName ${Manifest.permission.ACCESS_FINE_LOCATION}")
        shell("appops set $packageName android:mock_location allow")
        val manager = checkNotNull(context.getSystemService(LocationManager::class.java))
        manager.addTestProvider(
            provider, false, false, false, false, true, true, true,
            android.location.Criteria.POWER_LOW, android.location.Criteria.ACCURACY_FINE,
        )
        locationManager = manager
        configured = true
        manager.setTestProviderEnabled(provider, true)
    }

    @After fun cleanup() {
        if (configured) {
            try {
                locationManager?.removeTestProvider(provider)
            } finally {
                shell("appops set ${context.packageName} android:mock_location default")
                ApiClient.logout()
            }
        }
    }

    private fun putFix(latitude: Double, longitude: Double, ageMillis: Long) {
        val manager = checkNotNull(locationManager)
        manager.setTestProviderLocation(provider, Location(provider).apply {
            this.latitude = latitude
            this.longitude = longitude
            accuracy = 5f
            time = System.currentTimeMillis() - ageMillis
            elapsedRealtimeNanos = SystemClock.elapsedRealtimeNanos()
        })
        compose.waitUntil(5000) { manager.getLastKnownLocation(provider)?.latitude == latitude }
    }

    private fun verify(language: AppLanguage, dark: Boolean) {
        assumeTrue("Isolated emulator only", InstrumentationRegistry.getArguments().getString("locationMatrix") == "local")
        prepareLocation()
        ApiClient.init(context)
        ApiClient.testBaseUrl = "http://127.0.0.1:8000"
        ApiClient.saveToken("synthetic-roadside-location")
        val signals = CopyOnWriteArrayList<Pair<Double?, Double?>>()
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language, LocalNightRide provides dark) {
                YuldashTheme(darkTheme = dark) {
                    Column {
                        RoadsideHelpAction(key = "synth-roadside-location") { lat, lng, _ ->
                            signals.add(lat to lng)
                            if (signals.size == 1) Result.failure(IllegalStateException("Synthetic failed response"))
                            else Result.success(ApiClient.RoadsideResult(0, 0))
                        }
                    }
                }
            }
        }

        val bashkir = language == AppLanguage.Ba
        val button = if (bashkir) "Юлда ҡалдым" else "Застрял на трассе"
        val confirm = if (bashkir) "Ярҙам саҡырыу" else "Позвать помощь"
        putFix(1.125, 2.25, 0)
        compose.onNodeWithText(button).assertIsDisplayed().performClick()
        compose.onNodeWithText(confirm).performClick()
        compose.waitUntil(5000) { signals.size == 1 }
        assertEquals(1.125 to 2.25, signals[0])

        putFix(3.5, 4.75, SOS_LOCATION_MAX_AGE_MS + 5000)
        compose.onNodeWithText(confirm).assertIsDisplayed().performClick()
        compose.waitUntil(5000) { signals.size == 2 }
        assertNull(signals[1].first)
        assertNull(signals[1].second)
        val saved = if (bashkir) "Сигнал Юлдашта һаҡланды." else "Сигнал сохранён в Юлдаш."
        compose.onNodeWithText(saved, substring = true).assertIsDisplayed()
    }

    @Test fun russianLight() = verify(AppLanguage.Ru, false)
    @Test fun russianDark() = verify(AppLanguage.Ru, true)
    @Test fun bashkirLight() = verify(AppLanguage.Ba, false)
    @Test fun bashkirDark() = verify(AppLanguage.Ba, true)
}
