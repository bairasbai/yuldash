package com.yuldash.app

import android.graphics.Bitmap
import android.os.Build
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertHeightIsAtLeast
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.click
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeUp
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.time.ZoneOffset
import java.time.ZonedDateTime

/** Живой рендер утверждённой связки C + A вместе с настоящей MapKit-картой. */
@RunWith(AndroidJUnit4::class)
class TaxiTripAdaptiveInstrumentedTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()
    private val previousTheme = ThemePrefs.darkOverride

    @After
    fun restoreTheme() { ThemePrefs.darkOverride = previousTheme }

    @Before
    fun skipOnNewApi() {
        assumeTrue("Инструментальные Compose-тесты карты — только API ≤ 36", Build.VERSION.SDK_INT <= 36)
    }

    @Test
    fun expandedSheetWithTallRouteKeepsTheOrderButtonVisibleAndScrollableDetailsReachable() {
        var ordered = false
        composeRule.setContent {
            Box(Modifier.fillMaxWidth().height(360.dp)) {
                TaxiSheetScaffold(
                    stop = TaxiSheetStop.Full,
                    onStopChange = {},
                    map = { Box(it) },
                    header = { Spacer(Modifier.height(225.dp)) },
                    body = { Spacer(Modifier.height(180.dp)) },
                    extra = { Text("Время подачи") },
                    footer = {
                        Button(onClick = { ordered = true }, modifier = Modifier.height(54.dp)) {
                            Text("Заказать на 17:30")
                        }
                    },
                    underSystemBar = false,
                )
            }
        }

        composeRule.onNodeWithText("Время подачи").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithText("Заказать на 17:30").assertIsDisplayed().assertIsEnabled()
            .assertHeightIsAtLeast(48.dp).performTouchInput { click() }
        composeRule.runOnIdle { assertTrue(ordered) }
    }

    @Test
    fun acceptedTrip_opensCompactMapWithAllImmediateActions() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                TaxiTripScreen(
                    order = previewOrder(),
                    onCancel = {},
                    onMinimize = {},
                    enableLiveTracking = false,
                    mapContent = { modifier ->
                        InstantRouteMap(
                            from = com.yandex.mapkit.geometry.Point(52.5931, 58.3186),
                            to = com.yandex.mapkit.geometry.Point(52.6076, 58.3338),
                            car = com.yandex.mapkit.geometry.Point(52.6028, 58.3281),
                            carBearing = 222.0,
                            modifier = modifier,
                        )
                    },
                )
            }
        }

        composeRule.onNodeWithText("Ильдар").assertIsDisplayed()
        composeRule.onNodeWithText("Написать").assertIsDisplayed()
        composeRule.onNodeWithText("Уже выхожу").assertIsDisplayed()
        composeRule.waitForIdle()

        if (InstrumentationRegistry.getArguments().getString("expand") == "true") {
            composeRule.onNodeWithTag("taxiSheetDragArea").performTouchInput {
                swipeUp(durationMillis = 700)
            }
            composeRule.waitForIdle()
            composeRule.onNodeWithText("Ильдар будет через 3 мин").assertIsDisplayed()
        }

        // Для ручной визуальной проверки можно передать -e holdMs 30000 и дополнительно
        // -e expand true: тест сам выполнит настоящий жест по шапке и остановится на A.
        val holdMs = InstrumentationRegistry.getArguments()
            .getString("holdMs")
            ?.toLongOrNull()
            ?.coerceIn(0L, 60_000L)
            ?: 2_500L
        Thread.sleep(holdMs)
    }

    @Test
    fun onboardPassenger_opensBalancedNavigatorWithRouteAndSafety() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                TaxiTripScreen(
                    order = previewOrder().copy(status = "onboard", etaMin = 23.0),
                    onCancel = {},
                    onMinimize = {},
                    enableLiveTracking = false,
                    mapContent = { modifier -> previewMap(modifier) },
                )
            }
        }

        composeRule.onNodeWithText("В пути · 23 мин").assertIsDisplayed()
        composeRule.onNodeWithText("Едем к месту").assertIsDisplayed()
        composeRule.onNodeWithText("Безопасность").assertIsDisplayed()
        composeRule.waitForIdle()
        holdIfRequested()
    }

    @Test
    fun onboardDriver_opensSameNavigatorWithFinishAndExternalVoiceFallback() {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                TaxiDriverOnboardNavigator(
                    order = previewOrder().copy(status = "onboard", etaMin = 23.0),
                    locationFix = TaxiLocationFix(
                        point = com.yandex.mapkit.geometry.Point(52.6028, 58.3281),
                        accuracyMeters = 8f,
                        headingDegrees = 222f,
                        deviceHeadingDegrees = 222f,
                    ),
                    busy = false,
                    actionError = null,
                    onBack = {},
                    onChat = {},
                    onCall = {},
                    onSafety = {},
                    onOpenExternalNavigator = {},
                    onFinish = {},
                )
            }
        }

        composeRule.onNodeWithText("В пути · 23 мин").assertIsDisplayed()
        composeRule.onNodeWithText("Открыть голосовой навигатор").assertIsDisplayed()
        composeRule.onNodeWithText("Завершить поездку").assertIsDisplayed()
        composeRule.waitForIdle()
        holdIfRequested()
    }

    @Test
    fun onboardDriver_enablesExternalNavigatorOnlyAfterReceivingDestination() {
        val order = mutableStateOf(previewOrder().copy(status = "onboard", toLat = 0.0, toLng = 0.0))
        var navigatorRequests = 0
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                TaxiDriverOnboardNavigator(
                    order = order.value,
                    locationFix = null,
                    busy = false,
                    actionError = null,
                    onBack = {},
                    onChat = {},
                    onCall = {},
                    onSafety = {},
                    onOpenExternalNavigator = { navigatorRequests++ },
                    onFinish = {},
                    mapContent = { modifier -> Box(modifier) },
                )
            }
        }

        val navigator = composeRule.onNodeWithText("Открыть голосовой навигатор")
        navigator.assertIsNotEnabled()
        composeRule.runOnIdle { order.value = order.value.copy(toLng = 58.3) }
        navigator.assertIsEnabled().performClick()
        composeRule.runOnIdle { assertEquals(1, navigatorRequests) }
    }

    @Test
    fun onboardDriver_opensExternalNavigatorAfterScrollingTheSheet() {
        var navigatorRequests = 0
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                TaxiDriverOnboardNavigator(
                    order = previewOrder().copy(status = "onboard"),
                    locationFix = null,
                    busy = false,
                    actionError = null,
                    onBack = {},
                    onChat = {},
                    onCall = {},
                    onSafety = {},
                    onOpenExternalNavigator = { navigatorRequests++ },
                    onFinish = {},
                    mapContent = { modifier -> Box(modifier) },
                )
            }
        }

        composeRule.onNodeWithText("Открыть голосовой навигатор")
            .performScrollTo()
            .assertIsDisplayed()
            .assertIsEnabled()
            .performTouchInput { click() }
        composeRule.runOnIdle { assertEquals(1, navigatorRequests) }
    }

    @Test fun arrivalRuLight() = arrivalWithoutGps(AppLanguage.Ru, dark = false)
    @Test fun arrivalRuDark() = arrivalWithoutGps(AppLanguage.Ru, dark = true)
    @Test fun arrivalBaLight() = arrivalWithoutGps(AppLanguage.Ba, dark = false)
    @Test fun arrivalBaDark() = arrivalWithoutGps(AppLanguage.Ba, dark = true)

    private fun arrivalWithoutGps(language: AppLanguage, dark: Boolean) {
        val ru = language == AppLanguage.Ru
        val driver = mutableStateOf(false)
        ThemePrefs.darkOverride = dark
        // Синтетическая точка под дневным солнцем оставляет активным выбранный режим темы.
        val daylightLongitude = 15.0 * (12 - ZonedDateTime.now(ZoneOffset.UTC).hour)
        val order = previewOrder().copy(
            status = "arriving", arrivingAt = "2026-12-30T14:00:00Z", waitingStartedAt = null,
            driverPhone = "", passengerPhone = "", driverName = "Тест", passengerName = "Тест",
            fromLat = 1.0, fromLng = daylightLongitude,
        )
        val reported = if (ru) "Водитель отметил прибытие" else "Йөрөтөүсе килеп етеүен билдәләне"
        val free = if (ru) "Ожидание пока бесплатно" else "Көтөү әлегә бушлай"
        val prompt = if (ru) "Проверь местоположение, чтобы начать ожидание." else "Көтөү башланһын өсөн, урыныңды тикшер."
        val check = if (ru) "Проверить местоположение" else "Урынды тикшерергә"
        val board = if (ru) "Пассажир сел" else "Пассажир ултырҙы"
        fun capture(state: String) {
            if (InstrumentationRegistry.getArguments().getString("taxiArrivalCapture") == "1") {
                val variant = "${if (ru) "ru" else "ba"}-${if (dark) "dark" else "light"}"
                captureMatrix("taxi03-arrival-$variant-$state.png")
            }
        }
        fun noTimer() {
            composeRule.onNodeWithText(if (ru) "Бесплатное ожидание" else "Бушлай көтөү", substring = true).assertDoesNotExist()
            composeRule.onNodeWithText(if (ru) "Платное ожидание" else "Түләүле көтөү", substring = true).assertDoesNotExist()
        }
        composeRule.setContent {
            val base = LocalDensity.current
            CompositionLocalProvider(
                LocalAppLanguage provides language, LocalNightRide provides dark,
                LocalDensity provides Density(base.density, base.fontScale * FontScaleOption.ExtraLarge.multiplier),
            ) {
                YuldashTheme(darkTheme = dark) {
                    if (driver.value) {
                        InstantDriverTripScreen(
                            orderId = order.id, initialOrder = order.copy(role = "driver"), observeRemote = false,
                            onBack = {}, onFinished = {}, mapContent = { Box(it) },
                        )
                    } else {
                        TaxiTripScreen(
                            order = order, onCancel = {}, enableLiveTracking = false,
                            mapContent = { Box(it) }, readShares = { _, _ -> Result.success(emptyList()) },
                        )
                    }
                }
            }
        }
        composeRule.onNodeWithText(reported).assertIsDisplayed()
        assertDriverLabelFits(reported, fullyVisible = true)
        composeRule.onNodeWithText(if (ru) "Машина на месте" else "Машина урынында").assertDoesNotExist()
        composeRule.onNodeWithText("≈ 3 мин").assertDoesNotExist()
        noTimer()
        capture("passenger")
        composeRule.onNodeWithText(free).performScrollTo().assertIsDisplayed()
        assertDriverLabelFits(free, fullyVisible = true)
        capture("passenger-free")
        composeRule.runOnIdle { driver.value = true }
        composeRule.onNodeWithText(prompt).performScrollTo().assertIsDisplayed()
        assertDriverLabelFits(prompt, fullyVisible = true)
        composeRule.onNodeWithText(check).performScrollTo().assertIsDisplayed().assertIsEnabled().assertHeightIsAtLeast(48.dp)
        assertDriverLabelFits(check, fullyVisible = true)
        composeRule.onNodeWithText(board).assertIsDisplayed().assertIsEnabled().assertHeightIsAtLeast(48.dp)
        assertDriverLabelFits(board, fullyVisible = true)
        composeRule.onNodeWithText(if (ru) "Пассажир не вышел" else "Пассажир сыҡманы").assertDoesNotExist()
        noTimer()
        capture("driver")
    }

    @Test fun driverNavigatorLargeTextRuLight() = driverNavigatorLargeText(AppLanguage.Ru, dark = false)

    @Test fun driverNavigatorLargeTextRuDark() = driverNavigatorLargeText(AppLanguage.Ru, dark = true)

    @Test fun driverNavigatorLargeTextBaLight() = driverNavigatorLargeText(AppLanguage.Ba, dark = false)

    @Test fun driverNavigatorLargeTextBaDark() = driverNavigatorLargeText(AppLanguage.Ba, dark = true)

    private fun driverNavigatorLargeText(language: AppLanguage, dark: Boolean) {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val motionScale = Settings.Global.getFloat(
            instrumentation.targetContext.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f,
        )
        val previousMotion = CanonMotion.enabled
        val ru = language == AppLanguage.Ru
        val heading = if (ru) "В пути · 23 мин" else "Юлда · 23 мин"
        val arrival = if (ru) "Приедем около" else "тирәһендә барып етәбеҙ"
        val recenter = if (ru) "Камера следует за машиной" else "Камера машина артынан бара"
        val navigator = if (ru) "Открыть голосовой навигатор" else "Тауышлы навигаторҙы асыу"
        val finish = if (ru) "Завершить поездку" else "Сәфәрҙе тамамлау"
        val screenshot = "${if (ru) "ru" else "ba"}-${if (dark) "dark" else "light"}"
        val order = previewOrder().copy(status = "onboard", role = "driver", etaMin = 23.0)
        var navigationRequests = 0
        var finishRequests = 0
        try {
            composeRule.runOnIdle { CanonMotion.enabled = motionScale > 0f }
            composeRule.setContent {
                val base = LocalDensity.current
                CompositionLocalProvider(
                    LocalAppLanguage provides language,
                    LocalNightRide provides dark,
                    LocalDensity provides Density(base.density, base.fontScale * FontScaleOption.ExtraLarge.multiplier),
                ) {
                    YuldashTheme(darkTheme = dark) {
                        TaxiDriverOnboardNavigator(
                            order = order, locationFix = null, busy = false, actionError = null,
                            onBack = {}, onChat = {}, onCall = {}, onSafety = {},
                            onOpenExternalNavigator = { navigationRequests++ }, onFinish = { finishRequests++ },
                            mapContent = { Box(it) },
                        )
                    }
                }
            }
            assertDriverLabelFits(heading)
            assertDriverHeaderClear(arrival, recenter)
            val finishButton = composeRule.onNodeWithText(finish)
            finishButton.assertIsDisplayed().assertIsEnabled().assertHeightIsAtLeast(48.dp)
            assertDriverLabelFits(finish)
            captureDriverMatrix("$screenshot-half")

            val navigationButton = composeRule.onNodeWithText(navigator)
            navigationButton.performScrollTo().assertIsDisplayed().assertIsEnabled().assertHeightIsAtLeast(48.dp)
            captureDriverMatrix("$screenshot-navigator")
            assertDriverLabelFits(navigator, fullyVisible = true)
            navigationButton.performTouchInput { click() }
            composeRule.onNodeWithTag("taxiSheetDragArea").performTouchInput { swipeUp(durationMillis = 700) }
            composeRule.onNodeWithText(order.fromText).performScrollTo().assertIsDisplayed()
            assertDriverHeaderClear(arrival, recenter)
            finishButton.assertIsDisplayed().assertIsEnabled()
            captureDriverMatrix("$screenshot-full")
            finishButton.performTouchInput { click() }
            composeRule.runOnIdle {
                assertEquals(1, navigationRequests)
                assertEquals(1, finishRequests)
            }
        } finally {
            composeRule.runOnIdle { CanonMotion.enabled = previousMotion }
        }
    }

    private fun assertDriverHeaderClear(arrival: String, recenter: String) {
        val mapButton = composeRule.onNodeWithContentDescription(recenter).assertIsDisplayed().assertIsEnabled()
        val header = composeRule.onNodeWithTag("taxiSheetDragArea").assertIsDisplayed()
        assertTrue("the map button must stay above the driver sheet",
            mapButton.fetchSemanticsNode().boundsInRoot.bottom <= header.fetchSemanticsNode().boundsInRoot.top)
        assertDriverLabelFits(arrival, substring = true)
    }

    private fun assertDriverLabelFits(label: String, substring: Boolean = false, fullyVisible: Boolean = false) {
        val layouts = mutableListOf<TextLayoutResult>()
        val node = composeRule.onNodeWithText(label, substring = substring, useUnmergedTree = true).assertIsDisplayed()
        node.performSemanticsAction(SemanticsActions.GetTextLayoutResult) { it(layouts) }
        val layout = layouts.single()
        assertFalse("$label is clipped vertically", layout.didOverflowHeight)
        assertEquals(layout.layoutInput.text.length, layout.getLineEnd(layout.lineCount - 1, visibleEnd = true))
        if (fullyVisible) {
            val height = node.fetchSemanticsNode().boundsInRoot.height
            assertTrue("$label is clipped by the sheet: visible height $height, laid out ${layout.size.height}",
                height + 1f >= layout.size.height)
        }
    }

    private fun captureDriverMatrix(state: String) {
        val prefix = InstrumentationRegistry.getArguments().getString("taxiDriverCapture") ?: return
        require(prefix.matches(Regex("(?:normal|reduced)-(?:320|640|short-320)")))
        captureMatrix("taxi09-driver-$prefix-$state.png")
    }

    private fun captureMatrix(name: String) {
        composeRule.waitForIdle()
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val screenshot = requireNotNull(instrumentation.uiAutomation.takeScreenshot())
        try {
            File(instrumentation.targetContext.filesDir, name).outputStream().use {
                assertTrue(screenshot.compress(Bitmap.CompressFormat.PNG, 100, it))
            }
        } finally {
            screenshot.recycle()
        }
    }

    @Composable
    private fun previewMap(modifier: androidx.compose.ui.Modifier) {
        InstantRouteMap(
            from = com.yandex.mapkit.geometry.Point(52.5931, 58.3186),
            to = com.yandex.mapkit.geometry.Point(52.6076, 58.3338),
            car = com.yandex.mapkit.geometry.Point(52.6028, 58.3281),
            carBearing = 222.0,
            modifier = modifier,
        )
    }

    private fun holdIfRequested() {
        val holdMs = InstrumentationRegistry.getArguments()
            .getString("holdMs")
            ?.toLongOrNull()
            ?.coerceIn(0L, 60_000L)
            ?: 0L
        Thread.sleep(holdMs)
    }

    private fun previewOrder() = InstantOrderDto(
        id = 90_001,
        status = "accepted",
        role = "passenger",
        fromLat = 52.5931,
        fromLng = 58.3186,
        toLat = 52.6076,
        toLng = 58.3338,
        fromText = "ул. Ленина, 12",
        toText = "ул. Гагарина, 8",
        category = "standard",
        paymentMethod = "cash",
        priceEstimate = 350,
        priceFinal = null,
        distanceKm = 3.8,
        etaMin = 3.0,
        driverId = 77,
        offerExpiresAt = null,
        cancelBy = "",
        cancelReason = "",
        surgeK = 1.0,
        waitingStartedAt = null,
        waitingFeeKop = 0,
        cancelFeeKop = 0,
        noShow = false,
        waitFreeMin = 5,
        waitFeeRubPerMin = 5,
        noShowAt = null,
        cancelFeeNowKop = 0,
        passengerRating = null,
        passengerTrips = 0,
        driverName = "Ильдар",
        driverCar = "Kia Rio",
        driverCarColor = "серебристый",
        driverVerified = true,
        driverRating = 4.9,
        driverPhone = "+7 927 000-00-00",
        passengerName = "Александр",
        passengerPhone = "+7 927 111-11-11",
        driverTrips = 312,
        driverFrom = "Баймак",
        driverPlate = "А123ВС 02",
    )
}
