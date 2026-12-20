package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.material3.Surface
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.data.TaxiPriceConsent
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class TaxiFareConsentInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    @Test fun ruLight() = verify(AppLanguage.Ru, false)
    @Test fun ruDark() = verify(AppLanguage.Ru, true)
    @Test fun baLight() = verify(AppLanguage.Ba, false)
    @Test fun baDark() = verify(AppLanguage.Ba, true)

    private fun verify(language: AppLanguage, dark: Boolean) {
        val ru = language == AppLanguage.Ru
        val pickup = TaxiPriceConsent("first", "pickup", 25000, 28550)
        val scheduled = TaxiPriceConsent("second", "scheduled", 28550, 31000)
        val proposal = mutableStateOf(pickup)
        val enabled = mutableStateOf(false)
        val busy = mutableStateOf(false)
        val accepted = mutableListOf<TaxiPriceConsent>()
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language, LocalNightRide provides dark) {
                YuldashTheme(darkTheme = dark) {
                    Surface(
                        modifier = Modifier.safeDrawingPadding().padding(CanonSpace.lg),
                        color = CanonSurface,
                    ) {
                        val shown = proposal.value
                        TaxiPriceConsentBlock(shown, busy.value, enabled.value) {
                            accepted.add(shown)
                            busy.value = true
                        }
                    }
                }
            }
        }

        val pickupTitle = if (ru) "Подача машины стоит дороже" else "Машинаның килеп алыуы ҡиммәтерәк"
        val firstButton = if (ru) "Согласиться на 285,50 ₽" else "285,50 ₽ хаҡына ризалашырға"
        compose.onNodeWithText(pickupTitle).assertIsDisplayed()
        compose.onNodeWithText(
            if (ru) "Было 250 ₽. К оплате 285,50 ₽" else "250 ₽ ине. Түләүгә 285,50 ₽"
        ).assertIsDisplayed()
        compose.onNodeWithText(firstButton).assertIsDisplayed().assertIsNotEnabled()
        compose.runOnIdle {
            assertEquals(0, accepted.size)
            enabled.value = true
        }
        compose.onNodeWithText(firstButton).assertIsEnabled().performClick()
        compose.onNodeWithContentDescription(firstButton).assertIsNotEnabled()
        compose.runOnIdle {
            assertEquals(listOf(pickup), accepted)
            proposal.value = scheduled
            busy.value = false
        }

        compose.onNodeWithText(pickupTitle).assertDoesNotExist()
        compose.onNodeWithText(firstButton).assertDoesNotExist()
        compose.onNodeWithText(
            if (ru) "Цена предзаказа изменилась" else "Алдан заказдың хаҡы үҙгәрҙе"
        ).assertIsDisplayed()
        compose.onNodeWithText(
            if (ru) "Было 285,50 ₽. К оплате 310 ₽" else "285,50 ₽ ине. Түләүгә 310 ₽"
        ).assertIsDisplayed()
        compose.runOnIdle { assertEquals(listOf(pickup), accepted) }
        val secondButton = if (ru) "Согласиться на 310 ₽" else "310 ₽ хаҡына ризалашырға"
        compose.onNodeWithText(secondButton).assertIsDisplayed().assertIsEnabled().performClick()
        compose.onNodeWithContentDescription(secondButton).assertIsNotEnabled()
        compose.runOnIdle { assertEquals(listOf(pickup, scheduled), accepted) }
    }
}
