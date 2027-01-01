package com.yuldash.app

import android.app.Application
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.unit.Density
import com.yuldash.app.data.InstantOrderDto
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w320dp-h780dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiDriverCompletedGuestTest {
    @get:Rule val compose = createComposeRule()

    private val ratings = mutableListOf<Triple<Int, Int, String>>()

    private fun mount(
        language: AppLanguage,
        dark: Boolean,
        other: Boolean,
        hasBreakdown: Boolean = true,
        canRate: Boolean = true,
        myStars: Int = 0,
    ) {
        val order = InstantOrderDto(
            id = 42, status = "done", role = "driver",
            fromLat = 0.0, fromLng = 0.0, toLat = 0.0, toLng = 0.0,
            fromText = "Точка А", toText = "Точка Б", category = "standard", paymentMethod = "cash",
            priceEstimate = 300, priceFinal = 300, distanceKm = 7.0, etaMin = 20.0,
            driverId = 19, offerExpiresAt = null, cancelBy = "", cancelReason = "", surgeK = 1.0,
            waitingStartedAt = null, waitingFeeKop = 0, cancelFeeKop = 0, noShow = false,
            waitFreeMin = 3, waitFeeRubPerMin = 7, noShowAt = null, cancelFeeNowKop = 0,
            canRate = canRate,
            myStars = myStars,
            passengerRating = 4.9, passengerTrips = 48, driverName = "", driverCar = "",
            driverVerified = false, driverRating = 0.0, driverPhone = "", passengerPhone = "",
            passengerName = if (other) "Тестовый гость" else "Тестовый пассажир", forOther = other,
            passengerPriceKop = 30_000, driverGrossKop = if (hasBreakdown) 30_000 else 0,
            driverFeeKop = 4_500, driverNetKop = 25_500,
        )
        compose.setContent {
            val density = LocalDensity.current.density
            CompositionLocalProvider(
                LocalAppLanguage provides language,
                LocalNightRide provides dark,
                LocalDensity provides Density(density, 1.3f),
            ) {
                TaxiDriverCompletedScreen(
                    order = order,
                    onReturnToLine = { error("Unexpected return") },
                    onShiftFinished = { error("Unexpected shift exit") },
                    onOpenReceipt = { error("Unexpected receipt navigation") },
                    rateOrder = { id, stars, tags ->
                        ratings.add(Triple(id, stars, tags))
                        Result.success(Unit)
                    },
                    finishShift = { error("Rendering must not finish the shift") },
                )
            }
        }
    }

    @Test fun directPassengerKeepsTheirScoreAndTripCount() {
        mount(AppLanguage.Ru, dark = false, other = false)
        compose.onNodeWithText("4,9 · 48 поездок").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Тестовый пассажир").assertIsDisplayed()
        compose.onNodeWithText("Заказ для другого человека").assertDoesNotExist()
        compose.onNodeWithText("255 ₽").assertExists()
        compose.onNodeWithContentDescription("2 звезды").performScrollTo().performClick()
        compose.onNodeWithText("Опоздание").performScrollTo().performClick()
        compose.runOnIdle { assertEquals(0, ratings.size) }
        compose.onNodeWithText("Отправить оценку").performScrollTo().performClick()
        compose.onNodeWithText("Спасибо за оценку").performScrollTo().assertIsDisplayed()
        compose.runOnIdle { assertEquals(listOf(Triple(42, 2, "late")), ratings) }
    }

    @Test fun directPassengerCannotBeRatedWhenServerClosesRatingWindow() {
        mount(AppLanguage.Ru, dark = false, other = false, canRate = false)
        compose.onNodeWithText("Тестовый пассажир").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("2 звезды", useUnmergedTree = true).assertDoesNotExist()
        compose.onNodeWithText("Отправить оценку").assertDoesNotExist()
        compose.onNodeWithText("Чек и детали").performScrollTo().assertIsDisplayed()
        compose.runOnIdle { assertEquals(0, ratings.size) }
    }

    @Test fun driverSeesSavedRatingWhenServerClosesRatingWindow() {
        mount(AppLanguage.Ru, dark = false, other = false, canRate = false, myStars = 4)
        compose.onNodeWithText("4 звезды").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Отправить оценку").assertDoesNotExist()
        compose.runOnIdle { assertEquals(0, ratings.size) }
    }

    @Test fun guestDoesNotInheritBookerRating() {
        // Старый ответ сервера мог разрешать оценку даже для гостя.
        mount(AppLanguage.Ru, dark = true, other = true)
        compose.onNodeWithText("Заказ для другого человека").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Тестовый гость").assertIsDisplayed()
        compose.onNodeWithText("4,9 · 48 поездок").assertDoesNotExist()
        compose.onNodeWithContentDescription("2 звезды").assertDoesNotExist()
        compose.onNodeWithText("Отправить оценку").assertDoesNotExist()
        compose.runOnIdle { assertEquals(0, ratings.size) }
        compose.onNodeWithText("Чек и детали").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Вернуться на линию").assertIsEnabled()
    }

    @Test fun guestRoleIsAlsoClearInBashkir() {
        mount(AppLanguage.Ba, dark = false, other = true)
        compose.onNodeWithText("Икенсе кеше өсөн заказ").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Тестовый гость").assertIsDisplayed()
        compose.onNodeWithText("4,9 · 48 сәфәр").assertDoesNotExist()
        compose.onNodeWithContentDescription("2 йондоҙ").assertDoesNotExist()
        compose.onNodeWithText("Баһаны ебәреү").assertDoesNotExist()
        compose.runOnIdle { assertEquals(0, ratings.size) }
        compose.onNodeWithText("Чек һәм ентеклектәр").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Линияға ҡайтыу").assertIsEnabled()
    }

    @Test fun russianRiderAmountDoesNotClaimPayment() {
        mount(AppLanguage.Ru, dark = false, other = false)
        compose.onNodeWithText("Сумма для пассажира").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Заплатил").assertDoesNotExist()
        compose.onNodeWithText("300 ₽").assertExists()
        compose.onNodeWithText("45 ₽").assertExists()
        compose.onNodeWithText("255 ₽").assertExists()
    }

    @Test fun bashkirFallbackAmountDoesNotClaimMoneyWasReceived() {
        mount(AppLanguage.Ba, dark = true, other = true, hasBreakdown = false)
        compose.onNodeWithText("Сәфәр хаҡы").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Заказсы өсөн сумма").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Пассажир өсөн сумма").assertDoesNotExist()
        compose.onNodeWithText("Сәфәр өсөн алынды").assertDoesNotExist()
        compose.onNodeWithText("Түләне").assertDoesNotExist()
        compose.onNodeWithText("45 ₽").assertDoesNotExist()
        compose.onNodeWithText("Чек һәм ентеклектәр").assertExists()
    }
}
