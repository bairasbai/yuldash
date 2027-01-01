package com.yuldash.app

import android.app.Application
import android.content.Context
import android.content.Intent
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.width
import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.dp
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.Base64

/**
 * Мелкие находки приёмки 18.10:
 *  - п.12 — водитель на своей поездке видел «Забронировать место» и «Написать»;
 *  - п.13 — проверенный водитель в профиле был «Пассажир» и без «Проверен».
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RideshareSmallFixesTest {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(true)
    private lateinit var server: MockWebServer

    /** Вход как пользователь 77: myUserId() читает `sub` из JWT. */
    private fun tokenFor(userId: Int): String {
        val enc = Base64.getUrlEncoder().withoutPadding()
        return "${enc.encodeToString("{}".toByteArray())}.${enc.encodeToString("{\"sub\":\"$userId\"}".toByteArray())}.sig"
    }

    @Before fun setup() {
        ApiClient.resetForTest(); ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        server = MockWebServer().apply {
            dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
                override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest) = MockResponse()
                    .setHeader("Content-Type", "application/json")
                    .apply {
                        if (request.method == "GET" && request.requestUrl?.encodedPath == "/bookings/42/details") {
                            setResponseCode(503)
                            setBody("""{"detail":"Synthetic booking details unavailable"}""")
                        } else {
                            setBody("""{"items":[]}""")
                        }
                    }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 1000
        ApiClient.saveToken(tokenFor(77))
    }

    @After fun cleanup() { compose.runOnIdle { mounted.value = false }; ApiClient.logout(); ApiClient.resetForTest(); ApiClient.testTimeoutMs = null; server.shutdown() }

    private fun ride(driverId: Int) = Ride("42", "Уфа", "Сибай", "завтра", driver = "Ринат", car = "Lada", price = 300,
        seats = 2, rating = 5.0, verified = true, boosted = false, driverId = driverId)

    private fun details(driverId: Int, language: AppLanguage = AppLanguage.Ru, bookingId: Int? = null) {
        compose.setContent { if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides language) {
            YuldashTheme { BookingScreen(ride(driverId), bookingId, emptyList(), emptyMap(), {}, {}, {}, {},
                onConfirmRide = { _, _, _, _, _, _, _, _ -> }) }
        } }
        compose.waitForIdle()
    }

    private fun sharedText(button: String): String? {
        val shareControl = hasContentDescription(button)
        val share = compose.onNode(shareControl)
        val list = compose.onNode(hasScrollAction())
        compose.waitUntil(timeoutMillis = 10_000) {
            if (!share.isDisplayed()) {
                try {
                    list.performScrollToNode(shareControl)
                } catch (_: AssertionError) {
                    return@waitUntil false
                }
            }
            share.isDisplayed()
        }
        share.assertIsDisplayed().performClick()
        val application = ApplicationProvider.getApplicationContext<Application>()
        val chooser = Shadows.shadowOf(application).nextStartedActivity
        assertEquals(Intent.ACTION_CHOOSER, chooser.action)
        @Suppress("DEPRECATION")
        val send = chooser.getParcelableExtra<Intent>(Intent.EXTRA_INTENT)
        assertEquals(Intent.ACTION_SEND, send?.action)
        assertEquals("text/plain", send?.type)
        return send?.getStringExtra(Intent.EXTRA_TEXT)
    }

    @Test fun publicRideDetailsShareTheExactRideWithoutDetailsFromTheCard() {
        details(driverId = 77)
        val base = BuildConfig.YULDASH_WEB_BASE_URL.trimEnd('/')
        assertEquals("Поездка в Юлдаше\n$base/r/42", sharedText("Поделиться"))
    }

    @Test fun bashkirSharePreservesLanguageOnThePublicCard() {
        details(driverId = 5, language = AppLanguage.Ba)
        val base = BuildConfig.YULDASH_WEB_BASE_URL.trimEnd('/')
        assertEquals("Юлдашта сәфәр\n$base/r/42?lang=ba", sharedText("Бүлешеү"))
    }

    @Test fun bookingWithoutAcceptedDetailsDoesNotUseItsNumberAsARideId() {
        details(driverId = 5, bookingId = 42)
        // Дождаться, пока ошибка загрузки перестанет сдвигать кнопку в ленивом списке.
        compose.waitUntil(timeoutMillis = 10_000) {
            compose.onAllNodesWithText("Не удалось обновить детали").fetchSemanticsNodes().isNotEmpty()
        }
        val base = BuildConfig.YULDASH_WEB_BASE_URL.trimEnd('/')
        assertEquals("Юлдаш\n$base", sharedText("Поделиться"))
    }

    @Test fun driverOnOwnRideSeesWhereBookingsLiveInsteadOfBookAndWrite() {
        details(driverId = 77)
        compose.onAllNodesWithText("Забронировать место").assertCountEquals(0)
        compose.onAllNodesWithText("Написать").assertCountEquals(0)
        compose.onNodeWithText("Это твоя поездка", substring = true).assertIsDisplayed()
    }

    @Test fun someoneElsesRideIsStillBookable() {
        details(driverId = 5)
        compose.onNodeWithText("Забронировать место").assertIsDisplayed()
        compose.onAllNodesWithText("Это твоя поездка", substring = true).assertCountEquals(0)
    }

    @Test fun ownRideNeedsAKnownDriverAndALoggedInUser() {
        assertFalse(isOwnRide(ride(driverId = 0), myId = 0))
        assertFalse(isOwnRide(ride(driverId = 77), myId = null))
        assertTrue(isOwnRide(ride(driverId = 77), myId = 77))
    }

    @Test fun verifiedDriverIsADriverWithAMarkInBothLanguages() {
        compose.setContent { androidx.compose.foundation.layout.Column {
            for (lang in listOf(AppLanguage.Ru, AppLanguage.Ba)) CompositionLocalProvider(LocalAppLanguage provides lang) {
                ProfileRoleLine(roleLabel("passenger", verifiedDriver = true), verified = true, rating = null)
            }
        } }
        for (text in listOf("Водитель", "Проверен", "Йөрөтөүсе", "Тикшерелгән")) compose.onNodeWithText(text).assertIsDisplayed()
    }

    /** Ревью 23.10: на 360dp «Йөрөтөүсе һәм пассажир» + «Тикшерелгән» + рейтинг не влезают в строку. */
    @Test fun narrowHeaderWrapsWholePiecesInsteadOfLosingTheRating() {
        compose.setContent { CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ba) {
            androidx.compose.foundation.layout.Box(androidx.compose.ui.Modifier.width(214.dp)) {
                ProfileRoleLine(roleLabel("passenger", verifiedDriver = true, books = true), verified = true, rating = 4.8)
            }
        } }
        val role = compose.onNodeWithText("Йөрөтөүсе һәм пассажир").assertIsDisplayed().getUnclippedBoundsInRoot()
        val mark = compose.onNodeWithText("Тикшерелгән").assertIsDisplayed().getUnclippedBoundsInRoot()
        val stars = compose.onNodeWithText("4.8").assertIsDisplayed().getUnclippedBoundsInRoot()
        assertTrue("«Проверен» не ломается по слогам: ${mark.bottom - mark.top}", mark.bottom - mark.top < 28.dp)
        assertTrue("рейтинг не сжат в ноль: ${stars.right - stars.left}", stars.right - stars.left > 12.dp)
        assertTrue("лишнее ушло строкой ниже, а не за край", maxOf(mark.right, stars.right) <= 214.dp)
        assertTrue("перенос был нужен — значит, это проверка узкого экрана", stars.top >= role.bottom || mark.top >= role.bottom)
    }

    /** Один аккаунт и возит, и ездит: подпись по делу, а не по роли на сервере (просьба Александра 23.10). */
    @Test fun roleLabelFollowsWhatThePersonDoes() {
        compose.setContent { androidx.compose.foundation.layout.Column {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                Text(roleLabel("passenger", drives = true))
                Text(roleLabel("passenger", drives = true, books = true))
                Text(roleLabel("passenger", books = true))
            }
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ba) {
                Text(roleLabel("passenger", verifiedDriver = true, books = true))
            }
        } }
        compose.onNodeWithText("Водитель").assertIsDisplayed()
        compose.onNodeWithText("Водитель и пассажир").assertIsDisplayed()
        compose.onNodeWithText("Пассажир").assertIsDisplayed()
        compose.onNodeWithText("Йөрөтөүсе һәм пассажир").assertIsDisplayed()
    }

    @Test fun roleLabelKeepsPassengersAndAdmins() {
        compose.setContent { CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
            Row { Text(roleLabel("passenger")); Text(" / "); Text(roleLabel("admin", verifiedDriver = true)) }
        } }
        compose.onNodeWithText("Пассажир").assertIsDisplayed()
        compose.onNodeWithText("Администратор").assertIsDisplayed()
    }
}
