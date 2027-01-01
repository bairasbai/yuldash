package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.COMMAND_TEST_TOKEN
import com.yuldash.app.data.JvmAndroidKeyStoreFixture
import com.yuldash.app.data.withRidePublicationDraft
import com.yuldash.app.data.toRideDto
import com.yuldash.app.ui.theme.YuldashTheme
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Реальные entry points: восстановленный draft и сохранённый OnClick не создают доставку. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w600dp-h1600dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class FeatureParcelRideGateTest {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(true)
    private lateinit var server: MockWebServer
    private lateinit var crypto: JvmAndroidKeyStoreFixture
    private fun flags(on: Boolean, rides: Boolean = true) = FeatureFlags.setForTest(FeatureSet(buildSet {
        if (on) add(Feature.Parcels)
        if (rides) add(Feature.Rides)
    }, true, 0))
    @Before fun setup() {
        ApiClient.resetForTest()
        crypto = JvmAndroidKeyStoreFixture.install()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken(COMMAND_TEST_TOKEN)
        server = MockWebServer().apply {
            dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
                override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): MockResponse {
                    val body = if (request.path == "/me") """{"id":7,"created_at":"2026-01-01T00:00:00Z"}"""
                    else """{"items":[]}"""
                    return MockResponse().setHeader("Content-Type", "application/json").setBody(body)
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 1000
        flags(false)
    }
    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
        if (::crypto.isInitialized) crypto.close()
    }
    private fun ride(category: String = "regular") = Ride("42", "Уфа", "Сибай", "завтра", driver = "Ринат", car = "Lada", price = 300, seats = 2, rating = 5.0, verified = true, boosted = false).copy(category = category)
    private fun booking(category: String, id: Int? = null, confirmed: () -> Unit = {}) {
        compose.setContent { if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
            YuldashTheme { BookingScreen(ride(category), id, emptyList(), emptyMap(), {}, {}, {}, {},
                onConfirmRide = { _, _, _, _, _, _, _, _ -> confirmed() }) }
        } }
    }
    private fun scrollToParcelOption() {
        val list = compose.onNode(SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange))
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            runCatching { list.performScrollToNode(hasText("Тип поездки")) }.isSuccess
        }
    }

    @Test fun parcelNewBookingIsSoon() { booking("parcel"); compose.onNodeWithText("Скоро в Юлдаше").assertIsDisplayed(); compose.onNodeWithText("Забронировать место").assertDoesNotExist() }
    @Test fun cargoNewBookingIsSoon() { booking("cargo"); compose.onNodeWithText("Скоро в Юлдаше").assertIsDisplayed(); compose.onNodeWithText("Забронировать место").assertDoesNotExist() }
    @Test fun existingCargoBookingCanStillOpen() { booking("cargo", 73); compose.onNodeWithText("Открыть поездку").assertIsDisplayed(); compose.onNodeWithText("Скоро в Юлдаше").assertDoesNotExist() }
    @Test fun retainedBookingClickDoesNotConfirmAfterFlagsClose() {
        flags(true); var confirms = 0; booking("parcel", confirmed = { confirms++ })
        val click = compose.onNodeWithText("Забронировать место").fetchSemanticsNode().config[SemanticsActions.OnClick].action!!
        compose.runOnIdle { flags(false); click() }
        assertEquals(0, confirms)
        compose.onNodeWithText("Скоро в Юлдаше").assertIsDisplayed()
    }
    @Test fun savedParcelDraftRemainsSoonAfterRestoration() {
        flags(true)
        val restore = StateRestorationTester(compose)
        restore.setContent { if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
            YuldashTheme { CreateRideScreen({}, { fail("closed draft published") }) }
        } }
        scrollToParcelOption()
        compose.onNodeWithText("Посылка").performClick()
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            val draft = runBlocking {
                withRidePublicationDraft(ApiClient.queueSessionGeneration()) { editor(it) }.getOrThrow()
            }
            draft != null && JSONObject(draft.form).optString("category") == "parcel"
        }
        compose.runOnIdle { flags(false) }
        compose.onNodeWithText("Скоро в Юлдаше").performScrollTo().assertIsDisplayed()
        restore.emulateSavedInstanceStateRestore()
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodesWithText("Скоро в Юлдаше").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Скоро в Юлдаше").performScrollTo().assertIsDisplayed()
    }
    @Test fun dtoCategorySurvivesMappingWithoutChangingRegularDefault() {
        for (category in listOf("parcel", "cargo", "regular", "urgent", "hospital")) {
            val dto = JSONObject("{\"id\":42,\"category\":\"$category\"}").toRideDto()
            assertEquals(category, dto.toUiRide().category)
        }
        assertEquals("regular", Ride("42", "Уфа", "Сибай", "завтра", driver = "Ринат", car = "Lada", price = 300, seats = 2, rating = 5.0, verified = true, boosted = false).category)
    }
    /** Приёмка 18.10, п.16: доставка закрыта — в форме водителя нет «Посылки» и «Груза», а не тупик «Скоро». */
    @Test fun driverFormOffersNoClosedDeliveryTypes() {
        compose.setContent { if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
            YuldashTheme { CreateRideScreen({}, { fail("nothing to publish") }) }
        } }
        scrollToParcelOption()
        compose.onNodeWithText("Тип поездки").assertIsDisplayed()
        compose.onAllNodesWithText("Посылка").assertCountEquals(0)
        compose.onAllNodesWithText("Груз").assertCountEquals(0)
        compose.runOnIdle { flags(true) }
        scrollToParcelOption()
        compose.onNodeWithText("Посылка").assertIsDisplayed()
    }
    @Test fun disablingRidesClosesNewPassengerBookingWhileParcelsRemainAvailable() {
        flags(true, rides = false)
        booking("regular")
        compose.onNodeWithText("Новые попутки пока недоступны. Свои поездки можно открыть в профиле.").assertIsDisplayed()
        compose.onNodeWithText("Забронировать место").assertDoesNotExist()
        assertFalse(rideCategoryClosed("parcel"))
    }
    @Test fun disablingRidesKeepsExistingPassengerBookingOpen() {
        flags(false, rides = false)
        booking("regular", 73)
        compose.onNodeWithText("Открыть поездку").assertIsDisplayed()
        compose.onNodeWithText("Скоро в Юлдаше").assertDoesNotExist()
    }
    @Test fun onlyExactDeliveryCategoriesAreClosed() {
        for (category in listOf("regular", "urgent", "hospital", "unknown", "")) assertFalse(rideCategoryClosed(category))
        for (category in listOf("parcel", "cargo")) { assertTrue(rideCategoryClosed(category)); flags(true); assertFalse(rideCategoryClosed(category)); flags(false) }
    }
}
