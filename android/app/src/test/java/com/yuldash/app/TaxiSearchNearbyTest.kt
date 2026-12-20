package com.yuldash.app

import android.app.Application
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.yuldash.app.data.NearbyDriverDto
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class TaxiSearchNearbyTest {
    @get:Rule val compose = createComposeRule()

    @Test fun staleCountClearsRu() = verify(AppLanguage.Ru)
    @Test fun staleCountClearsBa() = verify(AppLanguage.Ba)

    private fun verify(language: AppLanguage) {
        val ru = language == AppLanguage.Ru
        val count = if (ru) "1 машина рядом" else "1 машина яҡында"
        val state = mutableStateOf(searchNearbyResult(Result.success(listOf(NearbyDriverDto(52.6, 58.4, 3)))))
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language) { SearchNearbyPill(state.value) }
        }
        compose.onNodeWithText(count).assertIsDisplayed()
        compose.runOnIdle { state.value = searchNearbyResult(Result.failure(IllegalStateException())) }
        assertTrue(state.value.drivers.isEmpty())
        compose.onNodeWithText(count).assertDoesNotExist()
        compose.onNodeWithText(if (ru) "Не удалось проверить машины" else "Машиналарҙы тикшереп булманы").assertIsDisplayed()
        compose.runOnIdle { state.value = searchNearbyResult(Result.success(emptyList())) }
        compose.onNodeWithText(if (ru) "Ищем машину" else "Машина эҙләйбеҙ").assertIsDisplayed()
    }
}
