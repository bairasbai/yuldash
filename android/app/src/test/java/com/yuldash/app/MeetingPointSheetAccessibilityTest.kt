package com.yuldash.app

import android.app.Application
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h1200dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class MeetingPointSheetAccessibilityTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun changingErrorInRussianIsExposedAsPoliteLiveRegion() {
        verifyErrorAnnouncement(AppLanguage.Ru, "Точка встречи", "Не получилось выбрать точку")
    }

    @Test
    fun changingErrorInBashkirIsExposedAsPoliteLiveRegion() {
        verifyErrorAnnouncement(AppLanguage.Ba, "Осрашыу нөктәһе", "Нөктә һайлап булманы")
    }

    private fun verifyErrorAnnouncement(language: AppLanguage, title: String, message: String) {
        val error = mutableStateOf<String?>(null)
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language) {
                MeetingPointSheet(
                    city = "",
                    title = appText("Точка встречи", "Осрашыу нөктәһе"),
                    initial = null,
                    onDone = {},
                    onDismiss = {},
                    error = error.value,
                )
            }
        }

        val announcement = composeRule.onNodeWithText(title)
            .assertIsDisplayed()
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite))
            .assert(SemanticsMatcher.keyNotDefined(SemanticsProperties.StateDescription))
        val announcementNodeId = announcement.fetchSemanticsNode().id
        composeRule.onNodeWithText(message).assertDoesNotExist()

        composeRule.runOnIdle { error.value = message }
        composeRule.onNodeWithText(message).assertIsDisplayed()
        announcement.assert(SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, message))
        assertEquals(announcementNodeId, announcement.fetchSemanticsNode().id)

        composeRule.runOnIdle { error.value = null }
        announcement.assert(SemanticsMatcher.keyNotDefined(SemanticsProperties.StateDescription))
        composeRule.onNodeWithText(message).assertDoesNotExist()
    }
}
