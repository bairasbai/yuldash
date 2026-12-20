package com.yuldash.app

import android.app.Activity
import android.app.Application
import android.content.Context
import android.content.ContextWrapper
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.unit.sp
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Глубже покрываем `IntroScreen.kt` — то, что предыдущий раунд (IntroScreenContentTest) не тронул.
 * Живой `IntroScreen` целиком НЕ рендерим (бесконечный таймлайн + `SkyMotes` с `infiniteRepeatable`
 * повесили бы JVM). Берём ВЫНЕСЕННЫЕ чистые куски, ставшие `internal`:
 *  - `StaggerWord` — статичная витрина слова ПО БУКВАМ (Row из AnimatedVisibility). При `visible=true`
 *    буквы на месте → `assertIsDisplayed`. При `visible=false` — их нет.
 *  - `Context.findActivityCompat()` — чистая размотка ContextWrapper→Activity (без Compose), assertSame/null.
 *
 * ⚠ Окно HIGH (`w411dp-h2600dp`): вынесенный контент — плоский Column/Row без своего скролла,
 * высокое окно гарантирует, что буквы в кадре и `assertIsDisplayed` проходит (урок раунда 3).
 * Строки — ДОСЛОВНО из констант интро (INTRO_MEANING_WORD/INTRO_BRAND_WORD), RU/BA не смешиваем.
 * Заголовок класса — как в IntroScreenContentTest / LoginScreenContentTest.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h2600dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class IntroScreenDeepContentTest {

    @get:Rule
    val composeRule = createComposeRule()

    // --- StaggerWord: статичное слово по буквам ---

    @Test
    fun staggerWord_visible_presentsMeaningAsOneAccessibleWord() {
        // «Попутчик» по буквам виден целиком, когда visible=true.
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                Box(Modifier.clickable {}) {
                    StaggerWord(text = INTRO_MEANING_WORD, visible = true, fontSize = 38.sp)
                }
            }
        }
        composeRule.onNodeWithContentDescription(INTRO_MEANING_WORD).assertIsDisplayed()
        composeRule.onNodeWithText("П").assertDoesNotExist()
        composeRule.onNodeWithText("П", useUnmergedTree = true).assertIsDisplayed()
        composeRule.onNodeWithText("о", useUnmergedTree = true).assertIsDisplayed()
        composeRule.onNodeWithText("к", useUnmergedTree = true).assertIsDisplayed()
    }

    @Test
    fun staggerWord_visible_rendersBrandWordLetters() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                StaggerWord(text = INTRO_BRAND_WORD, visible = true, fontSize = 44.sp)
            }
        }
        composeRule.onNodeWithContentDescription(INTRO_BRAND_WORD).assertIsDisplayed()
        composeRule.onNodeWithText("Ю", useUnmergedTree = true).assertIsDisplayed()
        composeRule.onNodeWithText("л", useUnmergedTree = true).assertIsDisplayed()
        composeRule.onNodeWithText("ш", useUnmergedTree = true).assertIsDisplayed()
    }

    @Test
    fun staggerWord_notVisible_lettersAreNotDisplayed() {
        // Скрытое слово отсутствует в дереве доступности.
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                StaggerWord(text = INTRO_MEANING_WORD, visible = false, fontSize = 38.sp)
            }
        }
        composeRule.onNodeWithContentDescription(INTRO_MEANING_WORD).assertDoesNotExist()
        composeRule.onNodeWithText("П", useUnmergedTree = true).assertDoesNotExist()
    }

    // --- Context.findActivityCompat(): чистая размотка контекста ---

    @Test
    fun findActivityCompat_returnsActivity_whenContextIsActivity() {
        val activity = Robolectric.buildActivity(Activity::class.java).setup().get()
        assertSame(activity, activity.findActivityCompat())
    }

    @Test
    fun findActivityCompat_unwrapsThroughContextWrapper() {
        val activity = Robolectric.buildActivity(Activity::class.java).setup().get()
        val wrapped: Context = object : ContextWrapper(activity) {}
        assertSame(activity, wrapped.findActivityCompat())
    }

    @Test
    fun findActivityCompat_returnsNull_whenNoActivityInChain() {
        // «голый» application-контекст без Activity в цепочке → null (не падаем).
        val appContext: Context =
            org.robolectric.RuntimeEnvironment.getApplication().applicationContext
        assertNull(appContext.findActivityCompat())
    }
}
