package com.yuldash.app

import android.app.Application
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.unit.Density
import com.yuldash.app.data.InstantOrderDto
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w320dp-h780dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiPassengerWaitBreakdownTest {
    @get:Rule val compose = createComposeRule()

    private val current = mutableStateOf(
        InstantOrderDto(
            id = 42, status = "onboard", role = "passenger",
            fromLat = 54.73, fromLng = 55.95, toLat = 54.76, toLng = 55.99,
            fromText = "Точка А", toText = "Точка Б", category = "standard",
            paymentMethod = "cash", priceEstimate = 300, priceFinal = null, distanceKm = 7.0,
            etaMin = 20.0, driverId = 22, offerExpiresAt = null, cancelBy = "", cancelReason = "",
            surgeK = 1.0, waitingStartedAt = "2026-12-13T00:10:00", waitingFeeKop = 500,
            cancelFeeKop = 0, noShow = false, waitFreeMin = 5, waitFeeRubPerMin = 5,
            noShowAt = null, cancelFeeNowKop = 0, passengerRating = null, passengerTrips = 0,
            driverName = "Тестовый водитель", driverCar = "", driverVerified = false,
            driverRating = 0.0, driverPhone = "", passengerName = "", passengerPhone = "",
            passengerPriceKop = 30000,
        )
    )

    private fun mount(language: AppLanguage, dark: Boolean) {
        compose.setContent {
            val scale = LocalDensity.current.density
            CompositionLocalProvider(
                LocalAppLanguage provides language,
                LocalNightRide provides dark,
                LocalDensity provides Density(scale, 1.3f),
            ) {
                InstantDriverEnRouteCard(
                    order = current.value,
                    onCancel = {},
                    enableLiveTracking = false,
                    mapContent = { Box(it) },
                )
            }
        }
    }

    @Test fun arrivalWithoutTimerShowsOnlyDriverReportAndNoPickupEta() {
        current.value = current.value.copy(status = "arriving", waitingFeeKop = 0, waitingStartedAt = null)
        mount(AppLanguage.Ba, dark = true)
        compose.onNodeWithText("Йөрөтөүсе килеп етеүен билдәләне").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Көтөү әлегә бушлай").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText("≈ 20 мин").assertCountEquals(0)
        compose.onAllNodesWithText("Машина урынында").assertCountEquals(0)
        compose.runOnIdle { current.value = current.value.copy(waitingStartedAt = "2026-12-13T00:10:00Z") }
        compose.onNodeWithText("Машина урынында").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText("Көтөү әлегә бушлай").assertCountEquals(0)
        compose.onAllNodesWithText("≈ 20 мин").assertCountEquals(0)
    }

    @Test fun boardingAndLaterStopShowServerWaitingWithoutChangingTheRideFare() {
        current.value = current.value.copy(status = "arriving", waitingFeeKop = 0)
        mount(AppLanguage.Ru, dark = false)
        compose.onAllNodesWithText("Ожидание").assertCountEquals(0)
        compose.runOnIdle { current.value = current.value.copy(status = "onboard", waitingFeeKop = 500) }
        compose.onNodeWithText("За поездку без ожидания").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("300 ₽").assertIsDisplayed()
        compose.onNodeWithText("Ожидание").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("5 ₽").assertIsDisplayed()
        compose.runOnIdle { current.value = current.value.copy(waitingFeeKop = 1500) }
        compose.onNodeWithText("15 ₽").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText("5 ₽").assertCountEquals(0)
    }

    @Test fun coldBashkirTripKeepsWaitingSeparateFromDiscountedRide() {
        current.value = current.value.copy(promoDiscountKop = 4000, passengerPriceKop = 26000)
        mount(AppLanguage.Ba, dark = true)
        compose.onNodeWithText("Сәфәр өсөн (көтөүһеҙ): 260 ₽").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Көтөү").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("5 ₽").assertIsDisplayed()
    }

    @Test fun noWaitingDoesNotShowASurcharge() {
        current.value = current.value.copy(waitingFeeKop = 0)
        mount(AppLanguage.Ru, dark = false)
        compose.onNodeWithText("К оплате водителю").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText("Ожидание").assertCountEquals(0)
    }
}
