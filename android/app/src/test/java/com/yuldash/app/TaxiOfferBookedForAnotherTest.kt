package com.yuldash.app

import android.app.Application
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollTo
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
class TaxiOfferBookedForAnotherTest {
    @get:Rule val compose = createComposeRule()

    private fun mount(language: AppLanguage, dark: Boolean, other: Boolean) {
        val order = InstantOrderDto(
            id = 42, status = "offered", role = "driver",
            fromLat = 0.0, fromLng = 0.0, toLat = 0.0, toLng = 0.0,
            fromText = "Точка А", toText = "Точка Б", category = "standard", paymentMethod = "cash",
            priceEstimate = 300, priceFinal = null, distanceKm = 7.0, etaMin = 20.0,
            driverId = null, offerExpiresAt = Instant.now().plusSeconds(90).toString(),
            cancelBy = "", cancelReason = "", surgeK = 1.0,
            waitingStartedAt = null, waitingFeeKop = 0, cancelFeeKop = 0, noShow = false,
            waitFreeMin = 3, waitFeeRubPerMin = 7, noShowAt = null, cancelFeeNowKop = 0,
            passengerRating = 4.9, passengerTrips = 48, driverName = "", driverCar = "",
            driverVerified = false, driverRating = 0.0, driverPhone = "", passengerName = "", passengerPhone = "",
            forOther = other,
        )
        compose.setContent {
            val density = LocalDensity.current.density
            CompositionLocalProvider(
                LocalAppLanguage provides language,
                LocalNightRide provides dark,
                LocalDensity provides Density(density, 1.3f),
            ) {
                InstantOfferOverlay(
                    order = order, mapContent = {},
                    onAccept = { error("Rendering must not accept the offer") },
                    onExpire = { error("A fresh offer must not expire") },
                    onSkipTap = { error("Rendering must not decline the offer") },
                )
            }
        }
    }

    @Test fun directPassengerKeepsRatingAndHistory() {
        mount(AppLanguage.Ru, dark = false, other = false)
        compose.onNodeWithText("Пассажир ★ 4,9").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("48 завершённых поездок").assertExists()
        compose.onNodeWithText("Заказ для другого человека").assertDoesNotExist()
        compose.onNodeWithText("Принять").assertIsEnabled()
    }

    @Test fun russianOfferForAnotherDoesNotAttributeBookerRating() {
        mount(AppLanguage.Ru, dark = true, other = true)
        compose.onNodeWithText("Заказ для другого человека").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Пассажир ★ 4,9").assertDoesNotExist()
        compose.onNodeWithText("48 завершённых поездок").assertDoesNotExist()
        compose.onNodeWithContentDescription("Рейтинг пассажира").assertDoesNotExist()
        compose.onNodeWithText("Принять").assertIsEnabled()
    }

    @Test fun bashkirOfferForAnotherDoesNotAttributeBookerRating() {
        mount(AppLanguage.Ba, dark = false, other = true)
        compose.onNodeWithText("Икенсе кеше өсөн заказ").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Пассажир ★ 4,9").assertDoesNotExist()
        compose.onNodeWithText("48 тамамланған сәфәр").assertDoesNotExist()
        compose.onNodeWithContentDescription("Пассажир рейтингы").assertDoesNotExist()
        compose.onNodeWithText("Ҡабул итеү").assertIsEnabled()
    }
}
