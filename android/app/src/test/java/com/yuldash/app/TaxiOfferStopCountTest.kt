package com.yuldash.app

import android.app.Application
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.getUnclippedBoundsInRoot
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.TaxiStop
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w320dp-h820dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiOfferStopCountTest {
    @get:Rule val compose = createComposeRule()

    @Test fun russianStopsAreVisibleBeforeAcceptAtLargeFont() =
        verify(AppLanguage.Ru, false, 2, "Остановки по пути: 2", "Принять")

    @Test fun bashkirStopsAreVisibleBeforeAcceptAtLargeFont() =
        verify(AppLanguage.Ba, true, 3, "Юлдағы туҡталыштар: 3", "Ҡабул итеү")

    @Test fun emptyOrLegacyStopsDoNotAddAnOfferLabel() =
        verify(AppLanguage.Ru, false, 0, null, "Принять")

    @Test fun expiredOfferClosesLocallyWhenPendingAcceptanceFinishes() {
        val offer = previewOffer(0).copy(offerExpiresAt = Instant.EPOCH.toString())
        val accepting = mutableStateOf(true)
        val visible = mutableStateOf(true)
        var expired = 0
        var declined = 0
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                YuldashTheme {
                    if (visible.value) {
                        InstantOfferOverlay(
                            order = offer,
                            accepting = accepting.value,
                            mapContent = { Box(it) },
                            onAccept = { error("Просроченное предложение нельзя принять") },
                            onExpire = {
                                expired++
                                visible.value = false
                            },
                            onSkipTap = { declined++ },
                        )
                    }
                }
            }
        }
        compose.onNodeWithText("Время вышло").assertIsDisplayed()
        compose.onNodeWithText("Пропустить").assertIsNotEnabled()
        compose.runOnIdle {
            assertEquals(0, expired)
            accepting.value = false
        }
        compose.onNodeWithText("Входящий заказ").assertDoesNotExist()
        compose.runOnIdle {
            assertEquals(1, expired)
            assertEquals(0, declined)
        }
    }

    private fun verify(language: AppLanguage, dark: Boolean, count: Int, label: String?, acceptLabel: String) {
        val offer = previewOffer(count)
        var accepted = 0
        compose.setContent {
            CompositionLocalProvider(
                LocalAppLanguage provides language,
                LocalDensity provides Density(LocalDensity.current.density, fontScale = 1.3f),
            ) {
                YuldashTheme(darkTheme = dark) {
                    Box(Modifier.width(320.dp).height(720.dp)) {
                        InstantOfferOverlay(
                            order = offer,
                            mapContent = { Box(it) },
                            onAccept = { accepted++ },
                            onExpire = {},
                            onSkipTap = {},
                        )
                    }
                }
            }
        }
        val action = compose.onNodeWithText(acceptLabel).assertIsEnabled().assertIsDisplayed()
        if (label == null) {
            compose.onNodeWithText("Остановки по пути:", substring = true).assertDoesNotExist()
        } else {
            val summary = compose.onNodeWithText(label).assertIsDisplayed().getUnclippedBoundsInRoot()
            val button = action.getUnclippedBoundsInRoot()
            assertTrue(summary.bottom > summary.top && summary.bottom < button.top)
            compose.onNodeWithText("Тестовый адрес остановки", substring = true).assertDoesNotExist()
        }
        action.performClick()
        compose.runOnIdle { assertEquals(1, accepted) }
    }

    private fun previewOffer(stopCount: Int) = InstantOrderDto(
        id = 91_001,
        status = "offered",
        role = "driver",
        fromLat = 52.5931,
        fromLng = 58.3186,
        toLat = 52.6470,
        toLng = 58.4210,
        fromText = "ул. Ленина, 12",
        toText = "просп. Октября, 48",
        category = "comfort",
        paymentMethod = "cash",
        priceEstimate = 700,
        priceFinal = null,
        ridePrice = 700,
        pickupFeeKop = 0,
        pickupKm = 0.0,
        offerPickupKm = 2.4,
        offerPickupEtaMin = 6,
        distanceKm = 9.8,
        etaMin = 18.0,
        driverId = null,
        offerExpiresAt = Instant.now().plusSeconds(90).toString(),
        cancelBy = "",
        cancelReason = "",
        surgeK = 1.0,
        waitingStartedAt = null,
        waitingFeeKop = 0,
        cancelFeeKop = 0,
        noShow = false,
        waitFreeMin = 5,
        waitFeeRubPerMin = 5,
        noShowAt = null,
        cancelFeeNowKop = 0,
        passengerRating = 4.9,
        passengerTrips = 48,
        driverName = "",
        driverCar = "",
        driverVerified = false,
        driverRating = 0.0,
        driverPhone = "",
        passengerName = "",
        passengerPhone = "",
        driverGrossKop = 70_000,
        driverFeeKop = 8_000,
        driverNetKop = 62_000,
        driverFeePercent = 11.4,
        stops = List(stopCount) { TaxiStop(52.6, 58.4, "Тестовый адрес остановки ${it + 1}") },
    )
}
