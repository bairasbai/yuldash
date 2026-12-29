package com.yuldash.app

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Content-композаблы экрана брони/поездки: чистые (без карты/сети/state/таймеров) под-компоненты
 * стали `internal` → покрываем на JVM через Robolectric. Здесь два таких: подпись точки на карте
 * (`BookingMapLabel`, берёт готовый String) и заглушка «карта недоступна» (`RouteMapUnavailableCard`,
 * рисует двуязычный текст через appText). Тяжёлые части экрана — карта MapKit, чат с MediaPlayer,
 * поллинг статуса — намеренно НЕ трогаем.
 *
 * Заголовок класса — как в RobolectricSmokeTest / SecondaryScreensContentTest. Анимаций в этих
 * компонентах нет → autoAdvance не нужен.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class BookingActiveTripContentTest {

    @get:Rule
    val composeRule = createComposeRule()

    // --- BookingMapLabel: подпись города на карте (готовый String → одинаково для любого языка) ---

    @Test
    fun bookingMapLabel_showsGivenText() {
        composeRule.setContent { BookingMapLabel("Уфа", Modifier) }
        composeRule.onNodeWithText("Уфа").assertIsDisplayed()
    }

    @Test
    fun bookingMapLabel_showsBashkirText() {
        // Текст приходит готовым сверху — компонент рисует его как есть, без своей логики языка.
        composeRule.setContent { BookingMapLabel("Баймаҡ", Modifier) }
        composeRule.onNodeWithText("Баймаҡ").assertIsDisplayed()
    }

    // --- RouteMapUnavailableCard: заглушка «маршрут загружается» (двуязычный текст через appText) ---

    @Test
    fun routeMapUnavailableCard_russian_showsTitleAndText() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                RouteMapUnavailableCard()
            }
        }
        composeRule.onNodeWithText("Карта маршрута загружается").assertIsDisplayed()
        composeRule.onNodeWithText("Покажем реальный маршрут, когда сервер вернёт координаты.").assertIsDisplayed()
    }

    @Test
    fun routeMapUnavailableCard_bashkir_showsTitle() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ba) {
                RouteMapUnavailableCard()
            }
        }
        composeRule.onNodeWithText("Маршрут картаһы йөкләнә").assertIsDisplayed()
    }

    @Test
    fun fareLabels_russianLight() = verifyFareLabels(AppLanguage.Ru, false)

    @Test
    fun fareLabels_russianDark() = verifyFareLabels(AppLanguage.Ru, true)

    @Test
    fun fareLabels_bashkirLight() = verifyFareLabels(AppLanguage.Ba, false)

    @Test
    fun fareLabels_bashkirDark() = verifyFareLabels(AppLanguage.Ba, true)

    private fun verifyFareLabels(language: AppLanguage, dark: Boolean) {
        val ride = Ride(
            id = "81", from = "Сибай", to = "Уфа", time = "", driver = "", car = "",
            price = 100_000, seats = 1, rating = 5.0, verified = true, boosted = false,
        )
        val segment = ride.copy(stopPrices = listOf(StopPrice("Баймак", 1_250)), segmentPrice = 1_250, seatsOnSegment = 3)
        composeRule.setContent {
            YuldashTheme(darkTheme = dark) {
                val density = Density(LocalDensity.current.density, fontScale = 1.3f)
                CompositionLocalProvider(LocalAppLanguage provides language, LocalDensity provides density) {
                    Column(Modifier.width(320.dp).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp)) {
                        BookingRouteDecisionCard(
                            ride, hasBooking = true, distanceText = null, fromPoint = null, toPoint = null,
                            contactUnlocked = false, onShare = {},
                        )
                        // Компактная карточка ленты делит ширину между местами и ценой участка.
                        for (rowRide in listOf(segment, segment.copy(segmentPrice = null))) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Spacer(Modifier.width(22.dp))
                                Text(seatsText(rowRide.seatsOnSegment ?: rowRide.seats) + " · ", color = MaterialTheme.colorScheme.onSurfaceVariant)
                                Text(segmentPriceLabel(rowRide), color = MaterialTheme.colorScheme.primary, fontWeight = FontWeight.Bold)
                            }
                        }
                    }
                }
            }
        }
        val ru = language == AppLanguage.Ru
        assertFareTextFits("100 000 ₽")
        assertFareTextFits(if (ru) "1 250 ₽ за место" else "1 250 ₽ бер урынға")
        assertFareTextFits(if (ru) "Цена зависит от участка" else "Хаҡ участкаға ҡарай")
    }

    private fun assertFareTextFits(text: String) {
        val node = composeRule.onNodeWithText(text, useUnmergedTree = true)
        node.performScrollTo().assertIsDisplayed()
        val layouts = mutableListOf<TextLayoutResult>()
        node.performSemanticsAction(SemanticsActions.GetTextLayoutResult) { it(layouts) }
        val layout = layouts.single()
        assertFalse("Текст не помещается при ширине 320 dp и шрифте 130 %: $text", layout.hasVisualOverflow)
        assertEquals(text.length, layout.getLineEnd(layout.lineCount - 1, visibleEnd = true))
    }
}
