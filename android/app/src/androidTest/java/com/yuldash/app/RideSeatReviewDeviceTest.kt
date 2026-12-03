package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.RideSeatReviewDto
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class RideSeatReviewDeviceTest {
    @get:Rule val compose = createComposeRule()

    @Test fun ruLight() = verify(AppLanguage.Ru, false)
    @Test fun ruDark() = verify(AppLanguage.Ru, true)
    @Test fun baLight() = verify(AppLanguage.Ba, false)
    @Test fun baDark() = verify(AppLanguage.Ba, true)

    private fun verify(language: AppLanguage, dark: Boolean) {
        val ru = language == AppLanguage.Ru
        val ride = Ride(
            id = "84", from = "Сибай", to = "Уфа", time = "", driver = "", car = "", price = 500,
            seats = 2, rating = 4.5, verified = true, boosted = false,
            seatReview = RideSeatReviewDto(seats = 2, termsVersion = 4, confirmed = false),
        )
        val versions = mutableListOf<Long>()
        val changed = if (ru) "Проверь число мест ещё раз." else "Урындар һанын ҡабат тикшер."
        compose.setContent {
            YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    RideSeatReviewAction(ride, confirm = { id, version, _ ->
                        assertEquals(84, id)
                        versions += version
                        if (version == 4L) Result.failure(ApiException(409, changed))
                        else Result.success(RideSeatReviewDto(seats = 0, termsVersion = 5, confirmed = true))
                    }, refresh = { id, _ ->
                        assertEquals(84, id)
                        Result.success(RideSeatReviewDto(seats = 0, termsVersion = 5, confirmed = false))
                    })
                }
            }
        }
        val button = compose.onNodeWithText(if (ru) "Подтвердить число мест" else "Урындар һанын раҫлау")
        compose.onNodeWithText(if (ru) "Свободных мест на всём маршруте — 2"
            else "Бөтә маршрут буйынса буш урындар — 2").assertIsDisplayed()
        button.performClick()
        compose.onNodeWithText(changed).assertIsDisplayed()
        compose.onNodeWithText(if (ru) "Свободных мест на всём маршруте — 0"
            else "Бөтә маршрут буйынса буш урындар — 0").assertIsDisplayed()
        compose.runOnIdle { assertEquals(listOf(4L), versions) }
        button.performClick()
        compose.onNodeWithText(if (ru) "Число мест подтверждено" else "Урындар һаны раҫланды").assertIsDisplayed()
        compose.runOnIdle { assertEquals(listOf(4L, 5L), versions) }
    }
}
