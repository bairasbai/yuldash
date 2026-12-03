package com.yuldash.app

import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextReplacement
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.time.LocalDate
import java.time.LocalTime

@RunWith(AndroidJUnit4::class)
class RideTimetableDeviceTest {
    @get:Rule val compose = createComposeRule()

    @Test fun ruLight() = verify(AppLanguage.Ru, false)
    @Test fun ruDark() = verify(AppLanguage.Ru, true)
    @Test fun baLight() = verify(AppLanguage.Ba, false)
    @Test fun baDark() = verify(AppLanguage.Ba, true)

    private fun verify(language: AppLanguage, dark: Boolean) {
        val day = LocalDate.now().plusDays(2)
        val departure = formatRideDeparture(day, LocalTime.of(23, 40))
        val beforeMidnight = formatRideDeparture(day, LocalTime.of(23, 59))
        val afterMidnight = formatRideDeparture(day.plusDays(1), LocalTime.of(0, 10))
        val edited = formatRideDeparture(day.plusDays(1), LocalTime.of(0, 15))
        val stops = listOf("Баймак", "Темясово")
        var values by mutableStateOf(listOf(beforeMidnight, afterMidnight))
        compose.setContent {
            YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    Column { RideTimetableEditor(stops, departure, values) { values = it } }
                }
            }
        }
        compose.onNodeWithText("Темясово · $afterMidnight").assertIsDisplayed().performClick()
        compose.onNodeWithTag(RIDE_DEPARTURE_MINUTE).performTextReplacement("15")
        compose.onNodeWithTag(RIDE_DEPARTURE_CONFIRM).performClick()
        compose.onNodeWithText("Темясово · $edited").assertIsDisplayed()
        compose.runOnIdle {
            assertEquals(listOf(19, 35), boardingOffsets(departure, values))
            assertEquals(null, boardingOffsets(departure, values.reversed()))
        }
        val clear = if (language == AppLanguage.Ru) "Очистить время остановок" else "Туҡталыштарҙың ваҡытын таҙартыу"
        compose.onNodeWithText(clear).assertIsDisplayed().performClick()
        compose.runOnIdle { assertEquals(emptyList<Int>(), boardingOffsets(departure, values)) }
    }
}
