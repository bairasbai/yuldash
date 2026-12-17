package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.data.InstantEstimateDto
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/** Реальная расшифровка v2. Скидка не равна половине, прогноз доступен не всегда. */
@RunWith(AndroidJUnit4::class)
class TaxiQuoteInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    @Test fun ruLight() = verify(AppLanguage.Ru, false)
    @Test fun ruDark() = verify(AppLanguage.Ru, true)
    @Test fun baLight() = verify(AppLanguage.Ba, false)
    @Test fun baDark() = verify(AppLanguage.Ba, true)

    private fun verify(language: AppLanguage, dark: Boolean) {
        val ru = language == AppLanguage.Ru
        val quote = InstantEstimateDto(
            price = 390, ridePrice = 250, basePrice = 250, distanceKm = 10.0, etaMin = 12.0,
            category = "standard", tariffId = 1, zone = "city", pricingVersion = "v2",
            pickupFee = 70, pickupFullFee = 100, pickupEnroute = true,
            optionsFee = 40, weatherFee = 30, priceLockedSec = 60,
            pickupWaitMinutes = 7, pickupWaitRu = "Прогноз", pickupWaitBa = "Фараз",
        )
        val allowHint = mutableStateOf(true)
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language, LocalNightRide provides dark) {
                YuldashTheme(darkTheme = dark) { TaxiPricingBreakdown(quote, allowHint.value) }
            }
        }
        compose.onNodeWithText(
            if (ru) "Водителю по пути: 70 ₽ вместо 100 ₽" else "Йөрөтөүсегә юл ыңғайы: 100 һум урынына 70 һум"
        ).assertIsDisplayed()
        compose.onNodeWithText(if (ru) "зимняя дорога 30 ₽" else "ҡышҡы юл 30 һум", substring = true).assertIsDisplayed()
        val hint = compose.onNodeWithText(if (ru) "Прогноз" else "Фараз")
        hint.assertIsDisplayed()
        compose.runOnIdle { allowHint.value = false }
        hint.assertDoesNotExist()
    }
}
