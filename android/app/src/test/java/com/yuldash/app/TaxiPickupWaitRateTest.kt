package com.yuldash.app

import android.app.Application
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.unit.Density
import com.yuldash.app.data.InstantOrderDto
import java.time.Instant
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w320dp-h780dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiPickupWaitRateTest {
    @get:Rule val compose = createComposeRule()

    private fun mount(seconds: Int, language: AppLanguage, dark: Boolean, rate: Int = 7) {
        val started = Instant.ofEpochMilli(System.currentTimeMillis() - seconds * 1000L).toString()
        val order = InstantOrderDto(
            id = 42, status = "arriving", role = "passenger",
            fromLat = 54.73, fromLng = 55.95, toLat = 54.76, toLng = 55.99,
            fromText = "Точка А", toText = "Точка Б", category = "standard", paymentMethod = "cash",
            priceEstimate = 300, priceFinal = null, distanceKm = 7.0, etaMin = 20.0,
            driverId = 22, offerExpiresAt = null, cancelBy = "", cancelReason = "", surgeK = 1.0,
            waitingStartedAt = started, waitingFeeKop = 0, cancelFeeKop = 0, noShow = false,
            waitFreeMin = 3, waitFeeRubPerMin = rate, noShowAt = null, cancelFeeNowKop = 0,
            passengerRating = null, passengerTrips = 0, driverName = "", driverCar = "",
            driverVerified = false, driverRating = 0.0, driverPhone = "", passengerName = "", passengerPhone = "",
        )
        compose.setContent {
            val density = LocalDensity.current.density
            CompositionLocalProvider(
                LocalAppLanguage provides language,
                LocalNightRide provides dark,
                LocalDensity provides Density(density, 1.3f),
            ) {
                Box { InstantWaitingRow(order) }
            }
        }
    }

    @Test fun longPickupWaitShowsRateNotUncappedEstimate() {
        mount(seconds = 46 * 60 + 3, language = AppLanguage.Ru, dark = false)
        compose.onNodeWithText("Платное ожидание · +7 ₽/мин").assertIsDisplayed()
    }

    @Test fun longPickupWaitInBashkirShowsRateNotUncappedEstimate() {
        mount(seconds = 47 * 60 + 3, language = AppLanguage.Ba, dark = true)
        compose.onNodeWithText("Түләүле көтөү · +7 ₽/мин").assertIsDisplayed()
    }

    @Test fun theFreeWindowRemainsVisible() {
        mount(seconds = 104, language = AppLanguage.Ru, dark = false)
        compose.onNodeWithText("Бесплатное ожидание", substring = true).assertIsDisplayed()
    }

    @Test fun noPositiveRateDoesNotPromiseACharge() {
        mount(seconds = 46 * 60 + 3, language = AppLanguage.Ru, dark = false, rate = 0)
        compose.onNodeWithText("Ожидание").assertIsDisplayed()
    }
}
