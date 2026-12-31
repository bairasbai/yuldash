package com.yuldash.app

import android.graphics.Bitmap
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.graphics.asAndroidBitmap
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertHasClickAction
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.captureToImage
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeUp
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.unit.Density
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.toInstantOrderDto
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.net.InetAddress
import java.time.ZoneOffset
import java.time.ZonedDateTime
import java.util.concurrent.TimeUnit

/** Реальные экраны и синтетическая сессия. Только локальный выход, без геолокации и MapKit. */
@RunWith(AndroidJUnit4::class)
class TaxiBoardingDisputeInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()
    private val previousTheme = ThemePrefs.darkOverride

    @After fun restoreTheme() { ThemePrefs.darkOverride = previousTheme }

    @Test fun passengerRuLight() = checkDispute("passenger", AppLanguage.Ru, dark = false)
    @Test fun passengerRuDark() = checkDispute("passenger", AppLanguage.Ru, dark = true)
    @Test fun passengerBaLight() = checkDispute("passenger", AppLanguage.Ba, dark = false)
    @Test fun passengerBaDark() = checkDispute("passenger", AppLanguage.Ba, dark = true)
    @Test fun driverRuLight() = checkDispute("driver", AppLanguage.Ru, dark = false)
    @Test fun driverRuDark() = checkDispute("driver", AppLanguage.Ru, dark = true)
    @Test fun driverBaLight() = checkDispute("driver", AppLanguage.Ba, dark = false)
    @Test fun driverBaDark() = checkDispute("driver", AppLanguage.Ba, dark = true)

    private fun checkDispute(role: String, language: AppLanguage, dark: Boolean) {
        check(!BuildConfig.YULDASH_NATIVE_QA_PINNED_API)
        ApiClient.init(compose.activity.applicationContext)
        check(!ApiClient.isLoggedIn()) { "Нужен чистый эмулятор без активной сессии" }
        val previousBase = ApiClient.testBaseUrl
        MockWebServer().use { server ->
            server.start(InetAddress.getByName("127.0.0.1"), 0)
            ApiClient.testBaseUrl = "http://127.0.0.1:${server.port}"
            try {
                ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.signature")
                renderDispute(role, language, dark, checkNotNull(ApiClient.myUserId()))
                assertEquals(0, server.requestCount)
            } finally {
                try {
                    if (ApiClient.isLoggedIn()) {
                        server.enqueue(MockResponse().setBody("{}"))
                        ApiClient.logout()
                        assertEquals("/auth/logout", server.takeRequest(5, TimeUnit.SECONDS)?.path)
                    }
                } finally {
                    ApiClient.testBaseUrl = previousBase
                }
            }
        }
    }

    private fun renderDispute(role: String, language: AppLanguage, dark: Boolean, subject: Int) {
        val ru = language == AppLanguage.Ru
        val driver = role == "driver"
        ThemePrefs.darkOverride = dark
        // Дневная точка исключает автоматическое ночное оформление у пассажира.
        val longitude = 15.0 * (12 - ZonedDateTime.now(ZoneOffset.UTC).hour)
        val pending = JSONObject()
            .put("id", 90004).put("role", role).put("status", "onboard")
            .put("boarding_revision", 1).put("boarding_dispute_id", 45)
            .put("passenger_can_close", true)
            .put("driver_id", if (driver) subject else 77).put("passenger_id", if (driver) 77 else subject)
            .put("driver_name", "Тест").put("passenger_name", "Тест")
            .put("from_lat", 1.0).put("from_lng", longitude).put("from_text", "А-04")
            .put("to_lat", 1.05).put("to_lng", longitude).put("to_text", "Б-04")
            .put("payment_method", "cash").put("category", "standard").put("price_estimate", 300)
            .put("promo_discount_kop", 5000).put("passenger_price_kop", 25000).put("waiting_fee_kop", 6300)
            .toInstantOrderDto()
        val shown = mutableStateOf(pending)
        compose.setContent {
            val base = LocalDensity.current
            CompositionLocalProvider(
                LocalAppLanguage provides language,
                LocalNightRide provides dark,
                LocalDensity provides Density(base.density, base.fontScale * FontScaleOption.ExtraLarge.multiplier),
            ) {
                YuldashTheme(darkTheme = dark) {
                    if (driver) {
                        InstantDriverTripScreen(
                            orderId = pending.id, initialOrder = shown.value, observeRemote = false,
                            onBack = {}, onFinished = {}, mapContent = { Box(it) },
                        )
                    } else {
                        TaxiTripScreen(
                            order = shown.value, onCancel = {}, enableLiveTracking = false,
                            mapContent = { Box(it) }, readShares = { _, _ -> Result.success(emptyList()) },
                        )
                    }
                }
            }
        }

        val title = if (ru) "Разбор посадки открыт · №45" else "Ултырыу буйынса бәхәс асылды · №45"
        val baseFare = if (ru) "За поездку без ожидания" else "Сәфәр өсөн (көтөүһеҙ)"
        val recordedWaiting = if (ru) "Ожидание · 63 ₽" else "Көтөү · 63 ₽"
        val payout = if (ru) "водитель получит своё полностью" else "йөрөтөүсе үҙенекен тулыһынса ала"
        captureIfRequested(role, ru, dark)
        assertReadable(title)
        assertReadable(
            if (ru) "Поддержка проверяет отметку. Пока поездку нельзя завершить."
            else "Ярҙам хеҙмәте билдәне тикшерә. Әлегә сәфәрҙе тамамлап булмай.",
        )
        compose.onNodeWithText("SOS").assertIsDisplayed().assertIsEnabled().assertHasClickAction()
        compose.onNodeWithText(if (ru) "Посадка отмечена ошибочно" else "Ултырыу яңылыш билдәләнгән").assertDoesNotExist()
        compose.onNodeWithContentDescription(if (ru) "Безопасность" else "Именлек").assertIsEnabled().assertHasClickAction()
        val chat = if (driver) "Чат" else if (ru) "Написать водителю" else "Йөрөтөүсегә яҙырға"
        compose.onNodeWithContentDescription(chat).assertIsEnabled().assertHasClickAction()

        if (driver) {
            compose.onNodeWithText(if (ru) "Завершить поездку" else "Сәфәрҙе тамамлау").assertDoesNotExist()
            compose.onNodeWithText(if (ru) "Пассажир в машине" else "Пассажир машинала").assertDoesNotExist()
            compose.onNodeWithText(if (ru) "Пассажир платит" else "Пассажир түләй").assertDoesNotExist()
            compose.onNodeWithText(baseFare).performScrollTo().assertIsDisplayed()
            compose.onNodeWithText("250 ₽").performScrollTo().assertIsDisplayed()
        } else {
            // Ручное завершение находится только в полной шторке. Проверяем, что она раскрылась.
            compose.onNodeWithTag("taxiSheetDragArea").performTouchInput { swipeUp(durationMillis = 700) }
            compose.onNodeWithText(pending.fromText, useUnmergedTree = true).performScrollTo().assertIsDisplayed()
            compose.onNodeWithText(if (ru) "Поездка закончилась" else "Сәфәр тамамланды").assertDoesNotExist()
            compose.onNodeWithText(if (ru) "Изменить адрес" else "Адресты үҙгәртеү").assertDoesNotExist()
            val saved = if (ru) "Скидка по промокоду −50 ₽" else "Промокод буйынса ташлама −50 ₽"
            compose.onNodeWithText("$baseFare: 250 ₽").performScrollTo().assertIsDisplayed()
            compose.onNodeWithText(saved).performScrollTo().assertIsDisplayed()
            compose.onNodeWithText(payout, substring = true).assertDoesNotExist()
            compose.runOnIdle { shown.value = shown.value.copy(waitingFeeKop = 0) }
            compose.onNodeWithText("$baseFare: 250 ₽").assertExists()
            compose.onNodeWithText(payout, substring = true).assertDoesNotExist()
        }
        compose.onNodeWithText(if (ru) "Отменить заказ" else "Заказды кире алыу").assertDoesNotExist()

        // Снимок после решения поддержки до движения. Нового подтверждения ожидания ещё нет.
        compose.runOnIdle {
            shown.value = pending.copy(
                status = "arriving", boardingRevision = 2, boardingDisputeId = null,
                passengerCanClose = false, arrivingAt = "2026-12-30T14:00:00Z", waitingStartedAt = null,
            )
        }
        compose.onNodeWithText(title).assertDoesNotExist()
        if (driver) {
            compose.onNodeWithText(if (ru) "Пассажир сел" else "Пассажир ултырҙы").assertIsDisplayed().assertIsEnabled()
            compose.onNodeWithText(if (ru) "Пассажир не вышел" else "Пассажир сыҡманы").assertDoesNotExist()
            compose.onNodeWithText("63 ₽", substring = true).performScrollTo().assertIsDisplayed()
        } else {
            compose.onNodeWithText(if (ru) "Водитель отметил прибытие" else "Йөрөтөүсе килеп етеүен билдәләне")
                .assertIsDisplayed()
            compose.onNodeWithText(recordedWaiting).performScrollTo().assertIsDisplayed()
            compose.onNodeWithText(payout, substring = true).performScrollTo().assertIsDisplayed()
            compose.onNodeWithText(if (ru) "Ожидание пока бесплатно" else "Көтөү әлегә бушлай")
                .assertDoesNotExist()
            compose.runOnIdle { shown.value = shown.value.copy(waitingFeeKop = 0) }
            compose.onNodeWithText(if (ru) "Ожидание пока бесплатно" else "Көтөү әлегә бушлай")
                .performScrollTo().assertIsDisplayed()
        }
        if (!driver) compose.runOnIdle { shown.value = shown.value.copy(waitingFeeKop = 6300) }
        compose.onNodeWithText("$baseFare: 250 ₽").performScrollTo().assertIsDisplayed()
        compose.runOnIdle {
            shown.value = shown.value.copy(status = "onboard", boardingRevision = 3, boardingReviewed = true)
        }
        compose.onNodeWithText(if (driver) baseFare else "$baseFare: 250 ₽").performScrollTo().assertIsDisplayed()
        if (driver) compose.onNodeWithText("250 ₽").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText(recordedWaiting).performScrollTo().assertIsDisplayed()
    }

    private fun assertReadable(label: String) {
        val node = compose.onNodeWithText(label, useUnmergedTree = true).assertIsDisplayed()
        val layouts = mutableListOf<TextLayoutResult>()
        node.performSemanticsAction(SemanticsActions.GetTextLayoutResult) { it(layouts) }
        val layout = layouts.single()
        val bounds = node.fetchSemanticsNode().boundsInRoot
        val sizes = "layout=${layout.size}, node=${bounds.width}×${bounds.height}, lines=${layout.lineCount}, " +
            "overflowWidth=${layout.didOverflowWidth}, overflowHeight=${layout.didOverflowHeight}"
        assertFalse("Текст не поместился. $sizes", layout.hasVisualOverflow)
        assertEquals(sizes, label.length, layout.getLineEnd(layout.lineCount - 1, visibleEnd = true))
        assertTrue("Шторка обрезала подпись. $sizes", bounds.height + 1f >= layout.size.height)
    }

    private fun captureIfRequested(role: String, ru: Boolean, dark: Boolean) {
        if (InstrumentationRegistry.getArguments().getString("taxiBoardingCapture") != "1") return
        val variant = "${if (ru) "ru" else "ba"}-${if (dark) "dark" else "light"}"
        val output = File(compose.activity.filesDir, "taxi04-boarding-$variant-$role.png")
        compose.waitForIdle()
        val bitmap = compose.onRoot().captureToImage().asAndroidBitmap()
        try {
            output.outputStream().use { assertTrue(bitmap.compress(Bitmap.CompressFormat.PNG, 100, it)) }
        } finally {
            bitmap.recycle()
        }
    }
}
