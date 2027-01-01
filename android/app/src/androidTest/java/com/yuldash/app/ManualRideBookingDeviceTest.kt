package com.yuldash.app

import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsOff
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.data.bookingPayload
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class ManualRideBookingDeviceTest {
    @get:Rule val compose = createComposeRule()

    @Test fun ruLight() = verify(AppLanguage.Ru, false)
    @Test fun ruDark() = verify(AppLanguage.Ru, true)
    @Test fun baLight() = verify(AppLanguage.Ba, false)
    @Test fun baDark() = verify(AppLanguage.Ba, true)

    @Test fun youthRuLight() = verifyYouthToggle(AppLanguage.Ru, false)
    @Test fun youthRuDark() = verifyYouthToggle(AppLanguage.Ru, true)
    @Test fun youthBaLight() = verifyYouthToggle(AppLanguage.Ba, false)
    @Test fun youthBaDark() = verifyYouthToggle(AppLanguage.Ba, true)

    private fun verifyYouthToggle(language: AppLanguage, dark: Boolean) {
        val ru = language == AppLanguage.Ru
        var checked by mutableStateOf(false)
        compose.setContent {
            YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    MinorPassengerBlock(checked, "", "", { checked = it }, {}, {})
                }
            }
        }
        val youth = compose.onNodeWithText(if (ru) "Едет пассажир младше 18" else "18-ҙән кесе юлсы бара")
        val adult = compose.onNodeWithText(
            if (ru) "Взрослый едет вместе с подростком" else "Оло кеше үҫмер менән бергә бара",
        )
        youth.assertIsOff()
        adult.assertDoesNotExist()
        youth.performClick().assertIsOn()
        adult.assertIsDisplayed()
        youth.performClick().assertIsOff()
        adult.assertDoesNotExist()
    }

    @Test
    fun manualRequestWithoutHeldSeatsStillLocksTheTimetable() {
        var canEditTimes by mutableStateOf(false)
        compose.setContent {
            YuldashTheme {
                CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                    RideEditDialog(
                        Ride(
                            id = "81", from = "Сибай", to = "Уфа", time = "", driver = "", car = "", price = 500,
                            seats = 1, rating = 4.5, verified = true, boosted = false, seatsBooked = 0,
                            waypoints = listOf("Баймак"), departAtIso = "2030-04-10T12:00:00+05:00",
                            canEditStopTimetable = canEditTimes,
                        ),
                        onDismiss = {},
                        onSave = { _, _, _, _, _, _, _, _, _ -> },
                    )
                }
            }
        }
        compose.onNodeWithText("Время посадки сейчас изменить нельзя.").assertExists()
        compose.onNodeWithText("Время посадки на остановках").assertDoesNotExist()
        compose.runOnIdle { canEditTimes = true }
        compose.onNodeWithText("Время посадки на остановках").assertExists()
    }

    private fun verify(language: AppLanguage, dark: Boolean) {
        val ru = language == AppLanguage.Ru
        val ride = Ride(
            id = "81", from = "Сибай", to = "Уфа", time = "", driver = "", car = "", price = 500,
            seats = 1, rating = 4.5, verified = true, boosted = false, directBookingPolicyV52 = true,
        )
        var largeBaggage by mutableStateOf(false)
        var detour by mutableStateOf(false)
        var attempts = 0
        var closes = 0
        compose.setContent {
            YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    Column {
                        ManualBookingOptions(largeBaggage, { largeBaggage = it }, detour, { detour = it }, true)
                        RideDepartureAction(ride) { rideId ->
                            assertEquals(81, rideId)
                            attempts++
                            if (attempts == 1) Result.failure(IllegalStateException()) else Result.success(Unit)
                        }
                        RideCloseBoardingAction(ride) { rideId ->
                            assertEquals(81, rideId)
                            closes++
                            if (closes == 1) Result.failure(IllegalStateException()) else Result.success(Unit)
                        }
                    }
                }
            }
        }
        val luggage = compose.onNodeWithContentDescription(if (ru) "Крупный багаж" else "Ҙур багаж")
        val route = compose.onNodeWithContentDescription(if (ru) "Нужен заезд с маршрута" else "Юлдан ситкә инеү кәрәк")
        luggage.performClick().assertIsOn()
        route.performClick().assertIsOn()
        compose.runOnIdle {
            val payload = bookingPayload(
                rideId = 81, seats = 1, payMethod = "negotiate", payAmount = null, minorPassenger = false,
                guardianName = "", guardianPhone = "", frontSeat = false, pickupStop = "Сибай", dropoffStop = "Уфа",
                expectedPrice = 500, expectedTermsVersion = 0, meeting = null, alighting = null,
                largeBaggage = largeBaggage, routeDetour = detour,
            )
            assertTrue(payload.getBoolean("large_baggage"))
            assertTrue(payload.getBoolean("route_detour"))
        }
        compose.onNodeWithText(if (ru) "Отметить выезд" else "Юлға сығыуҙы билдәләү").performClick()
        val confirm = compose.onNodeWithText(if (ru) "Подтвердить выезд" else "Юлға сығыуҙы раҫлау")
        confirm.performClick()
        compose.onNodeWithText(if (ru) "Не получилось отметить выезд. Проверь сеть и повтори."
            else "Юлға сығыуҙы билдәләп булманы. Селтәрҙе тикшер ҙә ҡабатла.").assertIsDisplayed()
        confirm.performClick()
        compose.onNodeWithText(if (ru) "Рейс выехал" else "Рейс юлға сыҡты").assertIsDisplayed()
        compose.runOnIdle { assertEquals(2, attempts) }
        val close = compose.onNodeWithText(if (ru) "Закрыть посадку" else "Ултыртыуҙы ябыу")
        close.performClick()
        compose.onNodeWithText(if (ru) "Не получилось закрыть посадку. Повтори."
            else "Ултыртыуҙы ябып булманы. Ҡабатла.").assertIsDisplayed()
        close.performClick()
        compose.onNodeWithText(if (ru) "Посадка закрыта" else "Ултыртыу ябылған").assertIsDisplayed()
        compose.runOnIdle { assertEquals(2, closes) }
    }
}
