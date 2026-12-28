package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeUp
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yandex.mapkit.geometry.Point
import com.yuldash.app.data.DemandZoneDto
import com.yuldash.app.data.InstantZoneDto
import com.yuldash.app.data.TaxiWorkdayDto
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/** Живые C и A на Pixel: настоящая MapKit-карта, круги спроса и реальный жест шторки. */
@RunWith(AndroidJUnit4::class)
class TaxiDriverWaitingInstrumentedTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    @Test
    fun cancellationExplainsContinuedSearchInBothLanguagesAndThemes() {
        val presentation = mutableStateOf(AppLanguage.Ru to false)
        var confirmations = 0
        composeRule.setContent {
            val (language, dark) = presentation.value
            CompositionLocalProvider(LocalAppLanguage provides language, LocalNightRide provides dark) {
                YuldashTheme(darkTheme = dark) {
                    TaxiDriverCancellationDialog(
                        noShow = false,
                        onboard = false,
                        enabled = true,
                        onDismiss = {},
                        onConfirm = { confirmations++ },
                    )
                }
            }
        }
        for (language in listOf(AppLanguage.Ru, AppLanguage.Ba)) {
            val explanation = if (language == AppLanguage.Ru) "Пассажир увидит отмену или продолжение поиска."
            else "Пассажир заказдың кире алыныуын йәки машина эҙләүҙең дауам итеүен күрер."
            val confirm = if (language == AppLanguage.Ru) "Отменить поездку" else "Сәфәрҙе кире алыу"
            for (dark in listOf(false, true)) {
                composeRule.runOnIdle { presentation.value = language to dark }
                composeRule.onNodeWithText(explanation, substring = true).assertIsDisplayed()
                composeRule.onNodeWithText(confirm).assertIsEnabled().performClick()
            }
        }
        composeRule.runOnIdle { assertEquals(4, confirmations) }
    }

    @Test
    fun waiting_opensCalmCompactMap() {
        render()

        composeRule.onNodeWithText("На линии · ищем заказ").assertIsDisplayed()
        composeRule.onNodeWithText("Сегодня 2 480 ₽ · 4 поездки").assertIsDisplayed()
        composeRule.onNodeWithText("Смена 2 ч 18 мин · отдых через 5 ч 42 мин").assertIsDisplayed()
        composeRule.onNodeWithText("Зона: Уфа").assertIsDisplayed()
        composeRule.onNodeWithText("Уйти с линии").assertIsDisplayed()
        composeRule.waitForIdle()
        holdIfRequested()
    }

    @Test
    fun waiting_swipeUpOpensDetailedShift() {
        render()
        composeRule.onNodeWithTag("taxiSheetDragArea").performTouchInput {
            swipeUp(durationMillis = 700)
        }
        composeRule.waitForIdle()

        composeRule.onNodeWithText("Ищем заказ рядом").assertIsDisplayed()
        composeRule.onNodeWithText("Спрос выше рядом").assertIsDisplayed()
        composeRule.onNodeWithText("2 ч 18 мин").assertIsDisplayed()
        composeRule.onNodeWithText("5 ч 42 мин").assertIsDisplayed()
        composeRule.onNodeWithText("2 480 ₽").assertIsDisplayed()
        composeRule.onNodeWithText("Уйти с линии").assertIsDisplayed()
        composeRule.waitForIdle()
        holdIfRequested()
    }

    @Test
    fun waiting_keepsBashkirCompactStateReadable() {
        render(language = AppLanguage.Ba)

        composeRule.onNodeWithText("Линияла · заказ эҙләйбеҙ").assertIsDisplayed()
        composeRule.onNodeWithText("Бөгөн 2 480 ₽ · 4 сәфәр").assertIsDisplayed()
        composeRule.onNodeWithText("Смена 2 сәғ 18 мин · ялға тиклем 5 сәғ 42 мин").assertIsDisplayed()
        composeRule.onNodeWithText("Зона: Уфа").assertIsDisplayed()
        composeRule.onNodeWithText("Линиянан сығыу").assertIsDisplayed()
    }

    @Test
    fun debt_ruLight() = checkCommissionPause(AppLanguage.Ru, dark = false)

    @Test
    fun debt_ruDark() = checkCommissionPause(AppLanguage.Ru, dark = true)

    @Test
    fun debt_baLight() = checkCommissionPause(AppLanguage.Ba, dark = false)

    @Test
    fun debt_baDark() = checkCommissionPause(AppLanguage.Ba, dark = true)

    private fun checkCommissionPause(language: AppLanguage, dark: Boolean) {
        val reason = mutableStateOf<String?>("debt")
        var offlineRequests = 0
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language, LocalNightRide provides dark) {
                YuldashTheme(darkTheme = dark) {
                    InstantDriverWaitingScreen(
                        locationFix = TaxiLocationFix(Point(54.7351, 55.9587), 8f, null),
                        demandZones = emptyList(),
                        demandLoading = false,
                        demandError = false,
                        workday = null,
                        zone = null,
                        connectionLost = false,
                        blockedReason = reason.value,
                        onGoOffline = { offlineRequests++ },
                        mapContent = { modifier -> Box(modifier) },
                    )
                }
            }
        }

        val ru = language == AppLanguage.Ru
        val exit = composeRule.onNodeWithText(if (ru) "Уйти с линии" else "Линиянан сығыу")
        val searching = if (ru) "На линии · ищем заказ" else "Линияла · заказ эҙләйбеҙ"
        val nearby = if (ru) "Ищем заказ рядом" else "Яҡында заказ эҙләйбеҙ"
        val notify = if (ru) "Сообщим, когда появится заказ" else "Заказ барлыҡҡа килһә хәбәр итербеҙ"
        val title = if (ru) "Линия на паузе из-за комиссии" else "Комиссия арҡаһында линия паузала"
        fun assertPaused() {
            composeRule.onNodeWithText(if (ru) "На паузе" else "Паузала").assertIsDisplayed()
            composeRule.onNodeWithText(title).assertIsDisplayed()
            composeRule.onNodeWithText(
                if (ru) "Проверь статус комиссии в кабинете" else "Кабинетта комиссияның торошон тикшер"
            ).assertIsDisplayed()
            composeRule.onNodeWithText(searching).assertDoesNotExist()
            composeRule.onNodeWithText(nearby).assertDoesNotExist()
            composeRule.onNodeWithText(if (ru) "позовём" else "саҡырырбыҙ", substring = true).assertDoesNotExist()
            composeRule.onNodeWithText(notify).assertDoesNotExist()
            composeRule.onNodeWithText("Оплати в кабинете", substring = true).assertDoesNotExist()
            composeRule.onNodeWithText("Кабинетта түлә", substring = true).assertDoesNotExist()
            exit.assertIsDisplayed().assertIsEnabled()
        }

        assertPaused()
        val zone = composeRule.onNodeWithText(if (ru) "Рабочая зона" else "Эш зонаһы")
        zone.assertDoesNotExist()
        composeRule.onNodeWithTag("taxiSheetDragArea").performTouchInput {
            swipeUp(durationMillis = 700)
        }
        composeRule.waitForIdle()
        holdIfRequested()
        zone.assertExists()
        assertPaused()
        exit.performClick()
        composeRule.runOnIdle {
            assertEquals(1, offlineRequests)
            reason.value = null
        }
        composeRule.onNodeWithText(title).assertDoesNotExist()
        composeRule.onNodeWithText(searching).assertIsDisplayed()
        composeRule.onNodeWithText(nearby).assertIsDisplayed()
        composeRule.onNodeWithText(notify).assertIsDisplayed()
    }

    private fun render(language: AppLanguage = AppLanguage.Ru) {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language) {
                InstantDriverWaitingScreen(
                    locationFix = TaxiLocationFix(
                        point = Point(54.7351, 55.9587),
                        accuracyMeters = 8f,
                        headingDegrees = 32f,
                        deviceHeadingDegrees = 32f,
                    ),
                    demandZones = listOf(
                        DemandZoneDto(54.7358, 55.9578, weight = 1.0, requests = 6),
                        DemandZoneDto(54.7442, 55.9860, weight = 0.58, requests = 3),
                    ),
                    demandLoading = false,
                    demandError = false,
                    workday = TaxiWorkdayDto(
                        day = "2026-08-31",
                        secondsOnline = 2 * 3600 + 18 * 60,
                        limitSec = 8 * 3600,
                        remainingSec = 5 * 3600 + 42 * 60,
                        limitHours = 8,
                        blocked = false,
                        unlockAt = null,
                        returnRideUsed = false,
                        earningsToday = 2_700,
                        grossTodayKop = 270_000,
                        feeTodayKop = 22_000,
                        netTodayKop = 248_000,
                        ordersToday = 4,
                    ),
                    zone = InstantZoneDto(
                        workZone = "city",
                        workCity = "Уфа",
                        workDirectionId = null,
                        workDirection = null,
                    ),
                    connectionLost = false,
                    onGoOffline = {},
                )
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
}
