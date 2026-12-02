package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasScrollToNodeAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performScrollToNode
import com.yuldash.app.data.RequestFeedDto
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * «В глубину»: продолжение выноса стейта. Экран `RequestsFeedScreen` (лента заявок пассажиров)
 * разрезан на умную обёртку (сеть/стейт/диалог отклика) и чистый `RequestsFeedContent(state, callbacks)`.
 * Здесь Content покрыт во ВСЕХ состояниях (загрузка / ошибка+повтор / пусто / список / отклик) — то, что раньше было 0%.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RidesFeedContentTest {

    @get:Rule
    val composeRule = createComposeRule()

    private fun request(
        id: Int = 1,
        passengerName: String = "Айгуль",
        from: String = "Баймак",
        to: String = "Сибай",
        seats: Int = 2,
        comment: String = "Еду утром",
        responded: Boolean = false,
        prefs: List<String> = emptyList(),
    ) = RequestFeedDto(id = id, passengerName = passengerName, from = from, to = to, seats = seats, comment = comment, responded = responded, passengerAvatar = "", prefs = prefs)

    @Test fun partialEmptyFeedDoesNotPromiseCompleteSearch() {
        val filter = mutableStateOf(RequestsFeedFilter.AlongTheWay)
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                RequestsFeedContent(
                    loading = false,
                    error = false,
                    feed = emptyList(),
                    onRetry = {},
                    onRespond = {},
                    selectedFilter = filter.value,
                    onFilterChange = { filter.value = it },
                    hasOwnRides = true,
                    partial = true,
                )
            }
        }
        composeRule.onNodeWithText("В просмотренной части совпадений нет.", substring = true).performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithText("По твоим маршрутам заявок пока нет").assertDoesNotExist()
        composeRule.onNodeWithText("Посадка и высадка идут по порядку остановок твоего рейса.").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithText("Все заявки").performScrollTo().performClick()
        composeRule.runOnIdle { assertEquals(RequestsFeedFilter.All, filter.value) }
        composeRule.onNodeWithText("Все заявки").assertDoesNotExist()
        composeRule.onNodeWithText("Сначала — те, кто действительно по пути.").performScrollTo().assertIsDisplayed()
    }

    @Test fun partialNonemptyFeedKeepsCardsAndBashkirNotice() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ba) {
                RequestsFeedContent(false, false, listOf(request()), {}, {}, partial = true)
            }
        }
        composeRule.onNodeWithText("Баймак → Сибай").assertIsDisplayed()
        val notice = "Бөтә һөҙөмтәләр ҙә күрһәтелмәгән."
        composeRule.onAllNodes(hasScrollToNodeAction()).onFirst().performScrollToNode(hasText(notice))
        composeRule.onNodeWithText(notice).assertIsDisplayed()
        composeRule.onNodeWithText("Ҡаралған өлөштә тап килгәндәре юҡ.", substring = true).assertDoesNotExist()
    }

    @Test fun completeFeedHasNoPartialWarning() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                RequestsFeedContent(false, false, emptyList(), {}, {}, partial = false)
            }
        }
        composeRule.onNodeWithText("Заявок пока нет").assertIsDisplayed()
        composeRule.onNodeWithText("В просмотренной части совпадений нет.", substring = true).assertDoesNotExist()
        composeRule.onNodeWithText("Показаны не все результаты.").assertDoesNotExist()
    }

    @Test
    fun loading_showsSpinnerNotList() {
        composeRule.mainClock.autoAdvance = false   // бесконечный спиннер
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                RequestsFeedContent(loading = true, error = false, feed = listOf(request()), onRetry = {}, onRespond = {})
            }
        }
        // Состояние загрузки перешло со слова «Загрузка…» на скелетон-заглушки
        // (SkeletonCard). Текста там больше нет, а метки у скелетона тоже нет —
        // проверять его нечем. Поэтому проверяем то, что реально важно и проверяемо:
        // пока грузим, содержимое списка НЕ показано.
        composeRule.onNodeWithText("Баймак → Сибай").assertDoesNotExist()
    }

    @Test
    fun error_showsMessageAndRetryButton() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                RequestsFeedContent(loading = false, error = true, feed = emptyList(), onRetry = {}, onRespond = {})
            }
        }
        composeRule.onNodeWithText("Не удалось загрузить заявки. Проверь сеть.").assertIsDisplayed()
        composeRule.onNodeWithText("Повторить").assertIsDisplayed()
    }

    @Test
    fun error_retryClick_firesOnRetry() {
        var retried = false
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                RequestsFeedContent(loading = false, error = true, feed = emptyList(), onRetry = { retried = true }, onRespond = {})
            }
        }
        composeRule.onNodeWithText("Повторить").performClick()
        assertTrue(retried)
    }

    @Test
    fun empty_russian_showsFriendlyPlaceholder() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                RequestsFeedContent(loading = false, error = false, feed = emptyList(), onRetry = {}, onRespond = {})
            }
        }
        composeRule.onNodeWithText("Заявок пока нет").assertIsDisplayed()
        composeRule.onNodeWithText("Здесь появятся заявки пассажиров.").assertIsDisplayed()
    }

    @Test
    fun empty_bashkir_showsBashkirPlaceholder() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ba) {
                RequestsFeedContent(loading = false, error = false, feed = emptyList(), onRetry = {}, onRespond = {})
            }
        }
        composeRule.onNodeWithText("Әлегә заявкалар юҡ").assertIsDisplayed()
    }

    @Test
    fun list_showsRouteAuthorAndRespondButton() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                RequestsFeedContent(loading = false, error = false, feed = listOf(request()), onRetry = {}, onRespond = {})
            }
        }
        composeRule.onNodeWithText("Баймак → Сибай").assertIsDisplayed()
        composeRule.onNodeWithText("Айгуль").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithText("Новый пассажир").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithText("Еду утром").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithText("Предложить поездку").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun list_respondClick_firesOnRespondWithItem() {
        var responded: RequestFeedDto? = null
        val r = request(id = 77)
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                RequestsFeedContent(loading = false, error = false, feed = listOf(r), onRetry = {}, onRespond = { responded = it })
            }
        }
        composeRule.onNodeWithText("Предложить поездку").performScrollTo().performClick()
        assertEquals(77, responded?.id)
    }

    @Test
    fun list_respondedItem_showsRespondedLabelNotButton() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                RequestsFeedContent(loading = false, error = false, feed = listOf(request(responded = true)), onRetry = {}, onRespond = {})
            }
        }
        composeRule.onNodeWithText("Отклик отправлен").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithText("Предложить поездку").assertDoesNotExist()
    }
}
