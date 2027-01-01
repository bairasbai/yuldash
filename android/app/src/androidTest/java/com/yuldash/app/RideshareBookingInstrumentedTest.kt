package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasScrollToIndexAction
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isToggleable
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.MeetingPointInput
import com.yuldash.app.data.RideBookingTiming
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/** Полноэкранный живой рендер варианта B «доверие прежде всего» на настоящей MapKit-карте. */
@RunWith(AndroidJUnit4::class)
class RideshareBookingInstrumentedTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    @Test
    fun bookingOptionB_showsDriverTrustRouteAndFixedActions() {
        render()

        composeRule.onNodeWithText("Детали поездки").assertIsDisplayed()
        composeRule.onNodeWithText("Ринат Хабиров").assertIsDisplayed()
        composeRule.onNodeWithText("4,9").assertIsDisplayed()
        composeRule.onNodeWithText("Проверен").assertIsDisplayed()
        composeRule.onNodeWithText("128 поездок").assertIsDisplayed()
        composeRule.onNodeWithText("Написать").assertIsDisplayed()
        composeRule.onNodeWithText("Забронировать место").assertIsDisplayed()
        composeRule.waitForIdle()
        holdIfRequested()
    }

    @Test
    fun bookingOptionB_submitsRealSelectionFromFixedAction() {
        var called = false
        var method = ""
        var amount: Int? = null
        render(onConfirm = { pickedMethod, pickedAmount, _, _, _, _, _, _ ->
            called = true
            method = pickedMethod
            amount = pickedAmount
        })

        composeRule.onNodeWithText("Забронировать место").performClick()
        assertTrue(called)
        assertEquals("negotiate", method)
        assertEquals(450, amount)
    }

    @Test
    fun bookingOptionB_keepsBashkirCoreCopyVisible() {
        render(language = AppLanguage.Ba)

        composeRule.onNodeWithText("Сәфәр тураһында").assertIsDisplayed()
        composeRule.onNodeWithText("Тикшерелгән").assertIsDisplayed()
        composeRule.onNodeWithText("Яҙырға").assertIsDisplayed()
        composeRule.onNodeWithText("Урынды бронләү").assertIsDisplayed()
    }

    @Test fun travelerChoiceWorksInRussianLight() = verifyTravelerChoice(AppLanguage.Ru, false)
    @Test fun travelerChoiceWorksInRussianDark() = verifyTravelerChoice(AppLanguage.Ru, true)
    @Test fun travelerChoiceWorksInBashkirLight() = verifyTravelerChoice(AppLanguage.Ba, false)
    @Test fun travelerChoiceWorksInBashkirDark() = verifyTravelerChoice(AppLanguage.Ba, true)

    @Test
    fun newBookingForAnotherKeepsExactPlacesUntilChoosingRouteStops() = withRidesForPreview {
        val pickupStop = "Тестовая остановка"
        val ride = previewRide().copy(
            waypoints = listOf(pickupStop),
            directBookingPolicyV52 = true,
            bookingTiming = RideBookingTiming(requiresManual = false, instantEndsAtMs = null, cutoffUtc = null),
        )
        val initialPickup = MeetingPointInput(lat = 52.59, lng = 58.32)
        val initialDropoff = MeetingPointInput(lat = 52.72, lng = 58.67)
        var pickup by mutableStateOf<MeetingPointInput?>(initialPickup)
        var dropoff by mutableStateOf<MeetingPointInput?>(initialDropoff)
        var detour by mutableStateOf(true)
        var submittedTraveler: String? = null
        var submittedMode: String? = null
        composeRule.setContent {
            YuldashTheme {
                CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                    BookingScreen(
                        ride = ride,
                        pickupStop = pickupStop, dropoffStop = ride.to,
                        ads = emptyList(), adStats = emptyMap(),
                        onBack = {}, onMessage = {}, onAdImpression = {}, onAdClick = {},
                        initialForAnother = true,
                        routeDetour = detour, onRouteDetourChange = { detour = it },
                        meetPickup = pickup, onMeetPickupChange = { pickup = it },
                        meetDropoff = dropoff, onMeetDropoffChange = { dropoff = it },
                        onConfirmRide = { _, _, _, _, _, travelerName, mode, _ ->
                            submittedTraveler = travelerName
                            submittedMode = mode
                        },
                    )
                }
            }
        }

        composeRule.onNodeWithText("Детали поездки").assertIsDisplayed()
        val form = composeRule.onNode(hasScrollToIndexAction())
        val traveler = hasSetTextAction() and hasText("Имя пассажира")
        form.performScrollToNode(traveler)
        composeRule.onNode(traveler).performTextReplacement("Айгөл")
        val submit = composeRule.onNodeWithText("Отправить заявку")
        submit.assertIsNotEnabled()
        val detourToggle = hasText("Нужен заезд с маршрута") and isToggleable()
        form.performScrollToNode(detourToggle)
        composeRule.onNode(detourToggle).assertIsNotEnabled()
        val routeChoice = hasText("Продолжить с остановками по маршруту")
        form.performScrollToNode(routeChoice)
        composeRule.onNodeWithText("$pickupStop → ${ride.to}").assertIsDisplayed()
        composeRule.runOnIdle {
            assertEquals(initialPickup, pickup)
            assertEquals(initialDropoff, dropoff)
            assertTrue(detour)
            assertNull(submittedTraveler)
        }

        composeRule.onNode(routeChoice).performClick()
        composeRule.runOnIdle {
            assertNull(pickup)
            assertNull(dropoff)
            assertFalse(detour)
        }
        submit.assertIsEnabled().performClick()
        composeRule.runOnIdle {
            assertEquals("Айгөл", submittedTraveler)
            assertEquals("manual", submittedMode)
        }
    }

    private inline fun withRidesForPreview(block: () -> Unit) {
        val previous = FeatureFlags.current
        val wasSettled = FeatureFlags.settled.value
        val automatic = FeatureFlags.automaticRefreshEnabled
        // This preview runs before the local API starts. The route snapshot is already supplied.
        FeatureFlags.setForTest(FeatureSet(setOf(Feature.Rides), known = true, fetchedAtMs = 0L))
        try {
            block()
        } finally {
            if (previous == FeatureSet.UNKNOWN && !wasSettled) FeatureFlags.coldStartForTest(automatic)
            else FeatureFlags.setForTest(previous, automatic)
        }
    }

    private fun verifyTravelerChoice(language: AppLanguage, dark: Boolean) {
        val title = if (language == AppLanguage.Ru) "Еду не я" else "Мин бармайым"
        val field = if (language == AppLanguage.Ru) "Имя пассажира" else "Юлсының исеме"
        composeRule.setContent {
            var checked by remember { mutableStateOf(false) }
            var name by remember { mutableStateOf("") }
            YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    BookingTravelerChoice(checked, name, womenOnly = false, guest = false, enabled = true,
                        onChecked = {
                            checked = it
                            if (!it) name = ""
                        }, onName = { name = it })
                }
            }
        }
        composeRule.onNodeWithText(title).assertIsDisplayed()
        val choice = composeRule.onNode(isToggleable())
        choice.assertIsEnabled().performClick()
        composeRule.onNodeWithText(field).assertIsDisplayed().performTextInput("Айгөл")
        composeRule.onNodeWithText("Айгөл").assertIsDisplayed()
        choice.performClick()
        composeRule.onNodeWithText("Айгөл").assertDoesNotExist()
    }

    private fun render(
        language: AppLanguage = AppLanguage.Ru,
        onConfirm: (String, Int?, Boolean, String, String, String?, String?, Boolean) -> Unit = { _, _, _, _, _, _, _, _ -> },
    ) {
        composeRule.setContent {
            YuldashTheme {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    BookingScreen(
                        ride = previewRide(),
                        bookingId = null,
                        ads = emptyList(),
                        adStats = emptyMap(),
                        onBack = {},
                        onMessage = {},
                        onAdImpression = {},
                        onAdClick = {},
                        onConfirmRide = onConfirm,
                    )
                }
            }
        }
    }

    private fun holdIfRequested() {
        val holdMs = InstrumentationRegistry.getArguments()
            .getString("holdMs")
            ?.toLongOrNull()
            ?.coerceIn(0L, 60_000L)
            ?: 0L
        Thread.sleep(holdMs)
    }

    private fun previewRide() = Ride(
        id = "booking-b-preview",
        from = "Баймак",
        to = "Сибай",
        time = "Сегодня, 18:30",
        timeBa = "Бөгөн, 18:30",
        driver = "Ринат Хабиров",
        driverTrips = 128,
        driverSince = "2023-04",
        car = "Lada Vesta · A123AA 102",
        price = 450,
        seats = 2,
        rating = 4.9,
        verified = true,
        boosted = false,
    )
}
