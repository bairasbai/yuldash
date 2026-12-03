package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextReplacement
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class FutureBookingPriceDeviceTest {
    @get:Rule val compose = createComposeRule()

    @Test fun russianLight() = verify(AppLanguage.Ru, false)
    @Test fun russianDark() = verify(AppLanguage.Ru, true)
    @Test fun bashkirLight() = verify(AppLanguage.Ba, false)
    @Test fun bashkirDark() = verify(AppLanguage.Ba, true)
    @Test fun disabledShowsPreviousPolicy() = verify(AppLanguage.Ru, false, enabled = false)

    private fun verify(language: AppLanguage, dark: Boolean, enabled: Boolean = true) {
        val ru = language == AppLanguage.Ru
        var edit: Triple<Int?, Long?, Boolean>? = null
        compose.setContent {
            YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    RideEditDialog(
                        Ride(
                            id = "81", from = "Сибай", to = "Уфа", time = "", driver = "", car = "",
                            price = 500, seats = 1, rating = 4.5, verified = true, boosted = false,
                            seatsBooked = 1, termsVersion = 7L, canPriceNewBookingsOnly = enabled,
                        ),
                        onDismiss = {},
                        onSave = { _, price, _, _, _, _, revision, _, flag -> edit = Triple(price, revision, flag) },
                    )
                }
            }
        }

        val notice = when {
            !enabled -> "Если поездку уже забронировали — цену можно только снизить."
            ru -> "Повышенная цена действует только для новых броней."
            else -> "Юғарыраҡ хаҡ яңы броньдарға ғына ҡағыла."
        }
        compose.onNodeWithText(notice).assertExists()
        compose.onNode(hasSetTextAction() and hasText(if (ru) "Цена, ₽" else "Хаҡ, ₽")).performTextReplacement("630")
        compose.onNodeWithText(if (ru) "Сохранить" else "Һаҡлау").performClick()
        compose.runOnIdle { assertEquals(Triple(630, 7L, enabled), edit) }
    }
}
