package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class OverbookingReportDeviceTest {
    @get:Rule val compose = createComposeRule()

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(InstrumentationRegistry.getInstrumentation().targetContext.applicationContext)
        ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.signature")
    }

    @After fun cleanup() { ApiClient.resetForTest() }

    @Test fun ruLight() = verify(AppLanguage.Ru, false)
    @Test fun ruDark() = verify(AppLanguage.Ru, true)
    @Test fun baLight() = verify(AppLanguage.Ba, false)
    @Test fun baDark() = verify(AppLanguage.Ba, true)

    @Test fun taxiContextDoesNotOfferOverbooking() {
        compose.setContent {
            YuldashTheme {
                CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                    FileIncidentDialog(99, "Тест", orderId = 47, onDismiss = {}, onFiled = {}, allowOverbooking = true)
                }
            }
        }
        compose.onNodeWithText("Что случилось?").assertExists()
        compose.onNodeWithText("Не хватило места по подтверждённой брони").assertDoesNotExist()
    }

    private fun verify(language: AppLanguage, dark: Boolean) {
        val ru = language == AppLanguage.Ru
        val reason = if (ru) "Не хватило места по подтверждённой брони" else "Раҫланған бронь буйынса урын етмәне"
        val hint = if (ru) "Нажми, чтобы выбрать другое" else "Башҡаһын һайлар өсөн баҫ"
        compose.setContent {
            YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    PassengerBoardingWait(
                        47, 99, "Тест",
                        stage = if (dark) PassengerReportStage.Cancelled else PassengerReportStage.Waiting,
                    )
                }
            }
        }
        compose.onNodeWithText(if (ru) "Сообщить о проблеме" else "Проблема тураһында хәбәр итергә").performClick()
        if (!dark) {
            compose.onNodeWithText(if (ru) "Водитель не приехал" else "Водитель килмәне").performScrollTo().performClick()
            compose.onNodeWithText(reason).performScrollTo().performClick()
        }
        compose.onNodeWithText(hint).assertExists()
        compose.onNodeWithText(reason).assertExists()
    }
}
